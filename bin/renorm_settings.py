"""RenormTerm preference store shared by the CLI, Settings and Neovim.

Only this module writes ``settings.json``. Neovim reads the file directly and
delegates writes to the small command line interface at the bottom.
"""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

APP = "renormterm"
VERSION = 1
LOCK_TIMEOUT = 1.0
THEMES = ("dark", "light")

SHORTCUTS = json.loads((Path(__file__).resolve().parents[1] / "config/shortcuts.json").read_text())

REGISTRY = (
    {"key": "menu_theme", "section": "appearance",
     "type": "enum", "values": THEMES, "default": "dark"},
    {"key": "tab_icons", "section": "editor", "type": "bool", "default": True},
    {"key": "temporary_file_tabs", "section": "editor", "type": "bool", "default": True},
    {"key": "tree_follow", "section": "editor", "type": "bool", "default": False},
    {"key": "tree_hidden", "section": "editor", "type": "bool", "default": False},
    {"key": "tree_ignored", "section": "editor", "type": "bool", "default": True},
    {"key": "workspace_prefix", "section": "workspace", "type": "enum",
     "values": tuple(SHORTCUTS["prefixes"]), "default": SHORTCUTS["prefix"]},
    {"key": "hint_delay", "section": "workspace", "type": "int",
     "values": tuple(SHORTCUTS["delays"]), "default": SHORTCUTS["delay"]},
    {"key": "typst_save_only", "section": "preview", "type": "bool", "default": False},
)
BY_KEY = {item["key"]: item for item in REGISTRY}
PREVIEW_KEY = "preview_defaults"


class SettingsError(RuntimeError):
    """A setting could not be read, validated or written."""


def store_path(config):
    return Path(config) / "settings.json"


def lock_path(config):
    return Path(config) / "settings.lock"


def legacy_paths(config, state):
    """Return the one-time migration inputs.

    Preview settings were stored under Neovim's state directory. With the
    RenormTerm application name that directory is ``STATE/nvim``.
    """
    return (
        Path(config) / "menu-theme",
        Path(config) / "tab-icons",
        Path(config) / "file-tabs",
        Path(state) / "nvim/preview-settings.json",
    )


def load_catalog(root=None):
    root = Path(root or Path(__file__).resolve().parents[1])
    path = root / "config/nvim/preview-formats.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise SettingsError(f"Preview format catalog is unavailable: {path}: {error}") from error
    if not isinstance(data, dict) or data.get("version") != 1:
        raise SettingsError(f"Unsupported preview format catalog: {path}")
    formats = data.get("formats")
    if not isinstance(formats, dict):
        raise SettingsError(f"Invalid preview format catalog: {path}")
    result = {}
    for ext, entry in formats.items():
        if not isinstance(ext, str) or not isinstance(entry, dict):
            raise SettingsError(f"Invalid preview format catalog entry: {ext}")
        name = entry.get("name")
        default = entry.get("default")
        modes = entry.get("modes")
        if (not isinstance(name, str) or not name or not isinstance(default, str)
                or not isinstance(modes, list) or not modes
                or any(not isinstance(mode, str) for mode in modes)
                or default not in modes):
            raise SettingsError(f"Invalid preview format catalog entry: {ext}")
        result[ext] = {"ext": ext, "name": name, "default": default,
                       "modes": tuple(dict.fromkeys(modes))}
    return result


def validate(data, catalog=None):
    """Return a sparse version-1 store or raise SettingsError."""
    if not isinstance(data, dict):
        raise SettingsError("Settings must be a JSON object")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise SettingsError("Settings are missing a valid version")
    if version != VERSION:
        raise SettingsError(f"Unsupported settings version: {version}")
    result = dict(data)
    result["version"] = VERSION
    for item in REGISTRY:
        key = item["key"]
        if key not in data:
            result.pop(key, None)
            continue
        value = data[key]
        if item["type"] == "bool":
            if not isinstance(value, bool):
                raise SettingsError(f"{key} must be true or false")
        elif value not in item["values"] or (item["type"] == "int" and type(value) is not int):
            raise SettingsError(f"Unknown {key}: {value!r}")
        if value == item["default"]:
            result.pop(key, None)
        else:
            result[key] = value
    previews = data.get(PREVIEW_KEY)
    if previews is not None:
        if not isinstance(previews, dict):
            raise SettingsError("Preview defaults must be a JSON object")
        if catalog is None:
            raise SettingsError("Preview defaults require the format catalog")
        selected = {}
        for ext, mode in previews.items():
            entry = catalog.get(ext) if isinstance(ext, str) else None
            if entry is None:
                # Unknown entries are preserved as unknown keys would be.
                selected[ext] = mode
                continue
            if not isinstance(mode, str) or (mode != "disabled" and mode not in entry["modes"]):
                raise SettingsError(f"Unknown preview method for .{ext}: {mode!r}")
            if mode != entry["default"]:
                selected[ext] = mode
        if selected:
            result[PREVIEW_KEY] = selected
        else:
            result.pop(PREVIEW_KEY, None)
    return result


def read(config, root=None):
    """Read the store without creating, migrating or writing anything.

    Returns ``(sparse_data, status)`` where status is ``ok``, ``missing``,
    ``malformed`` or ``newer``.
    """
    path = store_path(config)
    try:
        if path.is_symlink():
            return {"version": VERSION}, "malformed"
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {"version": VERSION}, "missing"
    except (OSError, ValueError, UnicodeError):
        return {"version": VERSION}, "malformed"
    if isinstance(data, dict) and isinstance(data.get("version"), int) and data["version"] > VERSION:
        return {"version": VERSION}, "newer"
    try:
        catalog = load_catalog(root) if isinstance(data, dict) and PREVIEW_KEY in data else None
        return validate(data, catalog), "ok"
    except SettingsError:
        return {"version": VERSION}, "malformed"


def defaults():
    return {item["key"]: item["default"] for item in REGISTRY}


@contextmanager
def locked(config, timeout=LOCK_TIMEOUT):
    """Serialize Settings writers only; never lock the configuration directory."""
    config = Path(config)
    config.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = lock_path(config)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise SettingsError("Settings are busy. Try again.")
                time.sleep(0.01)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _replace(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".renorm-settings-")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as staged:
            staged.write(data)
            staged.flush()
            os.fsync(staged.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _write(config, catalog, data):
    normalized = validate(data, catalog)
    path = store_path(config)
    if path.is_symlink():
        raise SettingsError("Unsafe settings file")
    _replace(path, json.dumps(normalized, indent=2) + "\n")


def _update(config, root, mutate):
    catalog = load_catalog(root)
    with locked(config):
        data, status = read(config, root)
        if status == "newer":
            raise SettingsError("Settings were written by a newer RenormTerm version")
        if status == "malformed":
            raise SettingsError("Settings are damaged. Reset all settings first.")
        mutate(data)
        _write(config, catalog, data)
    return data


def set_value(config, root, key, value):
    item = BY_KEY.get(key)
    if item is None:
        raise SettingsError(f"Unknown setting: {key}")
    parsed = value
    if item["type"] == "bool":
        if isinstance(value, str):
            if value.lower() in ("on", "true", "1"):
                parsed = True
            elif value.lower() in ("off", "false", "0"):
                parsed = False
            else:
                raise SettingsError(f"{key} must be on or off")
        elif not isinstance(value, bool):
            raise SettingsError(f"{key} must be true or false")
    elif item["type"] == "int":
        if isinstance(value, str) and value in map(str, item["values"]):
            parsed = int(value)
        if type(parsed) is not int or parsed not in item["values"]:
            raise SettingsError(f"Unknown {key}: {value!r}")
    elif parsed not in item["values"]:
        raise SettingsError(f"Unknown {key}: {value!r}")

    def mutate(data):
        if parsed == item["default"]:
            data.pop(key, None)
        else:
            data[key] = parsed

    _update(config, root, mutate)
    return parsed


def set_preview(config, root, ext, mode):
    catalog = load_catalog(root)
    ext = ext.lower()
    entry = catalog.get(ext)
    if entry is None:
        raise SettingsError(f"Unknown preview format: .{ext}")
    if mode == "default":
        mode = entry["default"]
    if mode != "disabled" and mode not in entry["modes"]:
        raise SettingsError(f"Unknown preview method for .{ext}: {mode!r}")

    def mutate(data):
        selected = data.setdefault(PREVIEW_KEY, {})
        if mode == entry["default"]:
            selected.pop(ext, None)
        else:
            selected[ext] = mode
        if not selected:
            data.pop(PREVIEW_KEY, None)

    _update(config, root, mutate)
    return mode


def reset_key(config, root, key):
    if key not in BY_KEY and key != PREVIEW_KEY:
        raise SettingsError(f"Unknown setting: {key}")

    def mutate(data):
        data.pop(key, None)

    _update(config, root, mutate)


def reset_section(config, root, section):
    keys = {item["key"] for item in REGISTRY if item["section"] == section}
    if section == "preview":
        keys.add(PREVIEW_KEY)
    if not keys:
        raise SettingsError(f"Unknown settings section: {section}")

    def mutate(data):
        for key in keys:
            data.pop(key, None)

    _update(config, root, mutate)


def reset_preview(config, root):
    def mutate(data):
        data.pop(PREVIEW_KEY, None)

    _update(config, root, mutate)


def reset_all(config, root, *, force=False):
    catalog = load_catalog(root)
    with locked(config):
        data, status = read(config, root)
        if status == "newer":
            raise SettingsError("Settings were written by a newer RenormTerm version")
        if status == "malformed" and not force:
            raise SettingsError("Settings are damaged. Reset all settings first.")
        _write(config, catalog, {"version": VERSION})
    return {"version": VERSION}


def _legacy_text(path):
    try:
        if path.is_symlink():
            return None
        return path.read_text().strip()
    except (OSError, UnicodeError):
        return None


def _legacy_preview(path, catalog):
    try:
        if path.is_symlink():
            return {}
        data = json.loads(path.read_text())
    except (OSError, ValueError, UnicodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    result = {}
    for ext, mode in data.items():
        ext = ext.lower() if isinstance(ext, str) else ext
        entry = catalog.get(ext) if isinstance(ext, str) else None
        if entry is None or not isinstance(mode, str):
            continue
        if mode == "edit" or mode == entry["default"]:
            continue
        if mode == "disabled" or mode in entry["modes"]:
            result[ext] = mode
    return result


def _legacy_values(config, state, catalog):
    values = {}
    theme = _legacy_text(Path(config) / "menu-theme")
    if theme in THEMES and theme != "dark":
        values["menu_theme"] = theme
    icons = (_legacy_text(Path(config) / "tab-icons") or "").lower()
    if icons in ("off", "false", "0"):
        values["tab_icons"] = False
    tabs = (_legacy_text(Path(config) / "file-tabs") or "").lower()
    if tabs == "persistent":
        values["temporary_file_tabs"] = False
    previews = _legacy_preview(Path(state) / "nvim/preview-settings.json", catalog)
    if previews:
        values[PREVIEW_KEY] = previews
    return values


def ensure_migrated(app):
    """Perform the one-time legacy transformation.

    Safe to call before every editor start: an existing store is left alone
    after a single stat. Returns existing, missing, migrated or failed.
    """
    config, state = Path(app.CONFIG), Path(app.STATE)
    path = store_path(config)
    try:
        if path.exists():
            return "existing"
    except OSError:
        return "malformed"
    sources = list(legacy_paths(config, state))
    try:
        present = [path for path in sources if path.is_file() and not path.is_symlink()]
    except OSError:
        return "missing"
    if not present:
        return "missing"
    try:
        catalog = load_catalog(getattr(app, "ROOT", None))
        values = _legacy_values(config, state, catalog)
        with locked(config):
            if store_path(config).exists():
                return "existing"
            _write(config, catalog, {"version": VERSION, **values})
            status = read(config, getattr(app, "ROOT", None))[1]
            if status != "ok":
                raise SettingsError("Migrated settings could not be verified")
        for source in present:
            target = source.with_name(source.name + ".migrated")
            try:
                if target.exists():
                    continue
                source.rename(target)
            except OSError:
                pass
        return "migrated"
    except (OSError, SettingsError):
        return "failed"


def _env_path(name, default):
    value = os.environ.get("RENORM_ORIGINAL_" + name, os.environ.get(name)) or default
    return Path(value) if Path(value).is_absolute() else Path(default)


def main(argv=None):
    import argparse

    home = Path.home()
    config = _env_path("XDG_CONFIG_HOME", home / ".config") / APP
    state = _env_path("XDG_STATE_HOME", home / ".local/state") / APP
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(prog="renorm-settings")
    parser.add_argument("--config", type=Path, default=config)
    parser.add_argument("--state", type=Path, default=state)
    parser.add_argument("--root", type=Path, default=root)
    commands = parser.add_subparsers(dest="command", required=True)
    set_parser = commands.add_parser("set")
    set_parser.add_argument("key")
    set_parser.add_argument("value")
    preview = commands.add_parser("preview")
    preview.add_argument("ext")
    preview.add_argument("mode")
    commands.add_parser("preview-reset")
    commands.add_parser("reset-all")
    options = parser.parse_args(argv)
    try:
        migrated = ensure_migrated(SimpleNamespace(CONFIG=options.config, STATE=options.state,
                                                   ROOT=options.root))
        if migrated == "failed":
            raise SettingsError("Legacy settings could not be migrated")
        if options.command == "set":
            set_value(options.config, options.root, options.key, options.value)
        elif options.command == "preview":
            set_preview(options.config, options.root, options.ext, options.mode)
        elif options.command == "preview-reset":
            reset_preview(options.config, options.root)
        elif options.command == "reset-all":
            reset_all(options.config, options.root, force=True)
    except (OSError, SettingsError) as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
