"""Feature configuration and migration shared by the CLI, installer and Manager."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import tempfile

POLICIES = ("auto", "shared", "private", "manual")
PRESETS = ("minimal", "recommended", "full", "custom")
ROLES = ("lsp", "formatter", "linter", "debugger")


def _read_json(path):
    try:
        if path.is_symlink():
            raise RuntimeError(f"Unsafe configuration file: {path}")
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def _evidence(selection, receipts, tool, detector=None):
    if tool in selection:
        return True
    if receipts and tool in receipts:
        return True
    if detector is None:
        return False
    try:
        if tool in detector.mason:
            state = detector.mason_state(tool)
            return bool(state["private"] or state["shared"])
    except (OSError, RuntimeError):
        return False
    # A tool that merely happens to exist on PATH is not evidence that this
    # deployment owned or used it.  Migration may only infer non-Mason
    # features from the recorded selection and receipts above.
    return False


class Catalog:
    """Feature, language and preset metadata that references the existing manifests."""

    def __init__(self, root):
        path = Path(root) / "deps/catalog.json"
        data = json.loads(path.read_text())
        if data.get("version") != 1:
            raise RuntimeError(f"Unsupported feature catalog: {path}")
        self.data = data
        self.groups = {item["id"]: item for item in data.get("groups", [])}
        self.core = list(data.get("core", []))
        self.features = {item["id"]: item for item in data.get("features", [])}
        self.languages = {item["id"]: item for item in data.get("languages", [])}
        self.mason = dict(data.get("mason", {}))
        self.presets = dict(data.get("presets", {}))
        for feature in self.features.values():
            unknown = set(feature.get("tools", [])) - set(self.tool_names())
            if unknown:
                raise RuntimeError(f"Feature {feature['id']} references unknown tools: "
                                   + ", ".join(sorted(unknown)))
        for language in self.languages.values():
            for role, tools in language.get("components", {}).items():
                if role not in ROLES:
                    raise RuntimeError(f"Language {language['id']} has an unknown component: {role}")
                unknown = set(tools) - set(self.tool_names()) - set(self.mason)
                if unknown:
                    raise RuntimeError(f"Language {language['id']} references unknown tools: "
                                       + ", ".join(sorted(unknown)))

    def tool_names(self):
        runtime = {tool for info in self.mason.values()
                   for tool in info.get("runtime", [])}
        components = {tool for language in self.languages.values()
                      for tools in language.get("components", {}).values()
                      for tool in tools}
        return (set(self.core) | {tool for feature in self.features.values()
                                  for tool in feature.get("tools", [])}
                | components | set(self.mason) | runtime)

    def component_meta(self, identifier, role):
        language = self.languages.get(identifier) or {}
        return dict((language.get("component_meta") or {}).get(role) or {})

    def component_backend(self, identifier, role):
        return self.component_meta(identifier, role).get("backend", "cli")

    def component_requires(self, identifier, role):
        return list(self.component_meta(identifier, role).get("requires", []))

    def component_available(self, config, identifier, role):
        values = (config.get("languages") or {}).get(identifier) or {}
        if values.get(role) is not True:
            return False
        return all(values.get(required) is True for required in self.component_requires(identifier, role))

    def feature_applies(self, feature, platform):
        return platform in feature.get("platforms", ["linux", "darwin"])

    def enabled_features(self, config):
        return {identifier for identifier in self.features
                if config.get("features", {}).get(identifier) is True}

    def enabled_components(self, config):
        result = {}
        for identifier, language in self.languages.items():
            values = config.get("languages", {}).get(identifier, {})
            result[identifier] = {role for role in language.get("components", {})
                                  if values.get(role) is True}
        return result

    def component_tools(self, config):
        tools = set()
        components = self.enabled_components(config)
        for identifier, roles in components.items():
            for role in roles:
                tools.update(self.languages[identifier].get("components", {}).get(role, []))
        return tools

    def feature_tools(self, config, platform):
        tools = set()
        for identifier in self.enabled_features(config):
            feature = self.features[identifier]
            if self.feature_applies(feature, platform) and platform not in feature.get("builtin", []):
                tools.update(feature.get("tools", []))
        return tools

    def language_runtime(self, config):
        tools = set()
        for identifier in self.component_tools(config):
            tools.update(self.mason.get(identifier, {}).get("runtime", []))
        return tools

    def retained_tools(self, config):
        """Return packages the user explicitly asked RenormTerm to keep."""
        return set((config or {}).get("retain") or ())

    def retention_runtime(self, config):
        """Runtime dependencies needed by retained packages, including transitively.

        Retention is independent of feature or language enablement. The same
        declared runtime links used by components protect these dependencies
        from automatic cleanup.
        """
        tools, pending = set(), list(self.retained_tools(config))
        while pending:
            name = pending.pop()
            for runtime in self.mason.get(name, {}).get("runtime", []):
                if runtime not in tools:
                    tools.add(runtime)
                    pending.append(runtime)
        return tools

    def required_tools(self, config, platform):
        return (set(self.core) | self.feature_tools(config, platform)
                | self.component_tools(config) | self.language_runtime(config)
                | self.retained_tools(config) | self.retention_runtime(config))

    def preset_config(self, name):
        if name not in self.presets:
            raise RuntimeError(f"Unknown installation preset: {name}")
        preset = self.presets[name]
        features = {identifier: identifier in preset.get("features", [])
                    for identifier in self.features}
        languages = {}
        for identifier, language in self.languages.items():
            wanted = preset.get("languages")
            if wanted == "all":
                roles = set(language.get("components", {}))
            else:
                roles = set((wanted or {}).get(identifier, []))
            languages[identifier] = {role: role in roles for role in language.get("components", {})}
        return {"version": 1, "preset": name, "features": features, "languages": languages,
                "dependencies": {"default": "auto", "overrides": {}},
                "retain": [], "python": {"mode": "auto", "path": None},
                "clipboard": {"allow_remote_read": False}}

    def default_config(self):
        return self.preset_config("minimal")

    def normalized(self, data, preset="custom"):
        if not isinstance(data, dict):
            raise RuntimeError("Configuration must be a JSON object")
        if data.get("version", 1) != 1:
            raise RuntimeError("Unsupported configuration version")
        features = {}
        for identifier in self.features:
            value = data.get("features", {}).get(identifier, False)
            if not isinstance(value, bool):
                raise RuntimeError(f"Feature {identifier} must be enabled or disabled")
            features[identifier] = value
        languages = {}
        for identifier, language in self.languages.items():
            values = data.get("languages", {}).get(identifier, {})
            if not isinstance(values, dict):
                raise RuntimeError(f"Language {identifier} configuration is invalid")
            languages[identifier] = {}
            for role in language.get("components", {}):
                if role in values:
                    value = values[role]
                else:
                    # Legacy defaults apply only to omitted settings.
                    inherited = self.component_meta(identifier, role).get("legacy_inherit")
                    value = bool(values.get(inherited, False)) if inherited else False
                if not isinstance(value, bool):
                    raise RuntimeError(f"Language component {identifier}.{role} is invalid")
                languages[identifier][role] = value
        dependencies = data.get("dependencies", {})
        default = dependencies.get("default", "auto")
        if default not in POLICIES:
            raise RuntimeError(f"Unknown dependency policy: {default}")
        overrides = dependencies.get("overrides", {})
        if not isinstance(overrides, dict):
            raise RuntimeError("Dependency overrides must be a JSON object")
        known = self.tool_names() | set(self.mason)
        for name, policy in overrides.items():
            if name not in known:
                raise RuntimeError(f"Unknown dependency override: {name}")
            if policy not in POLICIES:
                raise RuntimeError(f"Unknown policy for {name}: {policy}")
        selected_python = data.get("python", {})
        if not isinstance(selected_python, dict):
            raise RuntimeError("Python runtime selection must be a JSON object")
        python_mode = selected_python.get("mode", "auto")
        if python_mode not in ("auto", "explicit"):
            raise RuntimeError(f"Unknown Python runtime mode: {python_mode}")
        python_path = selected_python.get("path")
        if python_mode == "explicit":
            if not isinstance(python_path, str) or not Path(python_path).is_absolute():
                raise RuntimeError("An explicit Python runtime requires an absolute path")
        else:
            python_path = None
        retention = data.get("retain", [])
        if not isinstance(retention, list):
            raise RuntimeError("Retained packages must be a JSON list")
        retained = []
        for name in retention:
            if not isinstance(name, str) or name not in known:
                raise RuntimeError(f"Unknown retained package: {name}")
            if name not in retained:
                retained.append(name)
        chosen = data.get("preset", preset)
        if chosen not in PRESETS:
            raise RuntimeError(f"Unknown preset: {chosen}")
        clipboard = data.get("clipboard", {})
        if not isinstance(clipboard, dict):
            raise RuntimeError("Clipboard settings must be a JSON object")
        allow_remote_read = clipboard.get("allow_remote_read", False)
        if not isinstance(allow_remote_read, bool):
            raise RuntimeError("Remote clipboard read must be enabled or disabled")
        return {"version": 1, "preset": chosen, "features": features, "languages": languages,
                "dependencies": {"default": default, "overrides": dict(overrides)},
                "retain": sorted(retained),
                "python": {"mode": python_mode, "path": python_path},
                "clipboard": {"allow_remote_read": allow_remote_read}}

    CORE_USAGE = {
        "nvim": "Core editor", "zellij": "Workspace", "tmux": "Persistent terminals",
        "fzf": "File finder", "rg": "Search", "fd": "File finder",
        "zoxide": "Directory navigation", "git": "Version control",
        "tree-sitter": "Syntax highlighting", "cc": "Native builds",
        "c++": "Native builds", "make": "Native builds", "curl": "Downloads",
        "unzip": "Archives", "gio": "Linux integration", "systemctl": "Linux integration",
        "systemd-run": "Linux integration",
    }

    def tool_usage(self, config):
        usage = {}

        def add(tool, label):
            values = usage.setdefault(tool, [])
            if label not in values:
                values.append(label)

        for tool in self.core:
            if tool in self.CORE_USAGE:
                add(tool, self.CORE_USAGE[tool])
        for identifier in self.enabled_features(config):
            for tool in self.features[identifier].get("tools", []):
                add(tool, self.features[identifier]["name"])
        components = self.enabled_components(config)
        for identifier, roles in components.items():
            for role in sorted(roles):
                tools = self.languages[identifier].get("components", {}).get(role, [])
                for tool in tools:
                    add(tool, f"{self.languages[identifier]['name']} {role.upper()}")
                    for runtime in self.mason.get(tool, {}).get("runtime", []):
                        add(runtime, f"{self.languages[identifier]['name']} {role.upper()} runtime")
        for name in sorted(self.retained_tools(config)):
            add(name, "Retained package")
            label = self.mason.get(name, {}).get("label", name)
            for runtime in self.mason.get(name, {}).get("runtime", []):
                add(runtime, f"Retained package runtime ({label})")
        return usage


def config_path(app):
    return app.CONFIG / "config.json"


@contextmanager
def locked(app, *, create=False, write=False):
    directory = app.CONFIG
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not directory.is_dir():
        yield
        return
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def load(app, catalog):
    path = config_path(app)
    data = _read_json(path)
    if data is None:
        return None
    try:
        return catalog.normalized(data)
    except RuntimeError as error:
        raise RuntimeError(f"Invalid RenormTerm configuration: {path}: {error}") from error


def snapshot(app):
    path = config_path(app)
    try:
        if path.is_symlink():
            raise RuntimeError(f"Unsafe configuration file: {path}")
        return path.read_bytes()
    except FileNotFoundError:
        return None


def restore(app, previous):
    path = config_path(app)
    if previous is None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    with locked(app, create=True, write=True):
        _replace(path, previous)


def _replace(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".renorm-config-", delete=False) as staged:
        temporary = Path(staged.name)
        try:
            staged.write(data)
            os.fchmod(staged.fileno(), 0o600)
            staged.flush()
            os.fsync(staged.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def save(app, config):
    data = json.dumps(config, indent=2) + "\n"
    with locked(app, create=True, write=True):
        path = config_path(app)
        try:
            if path.is_symlink():
                raise RuntimeError(f"Unsafe configuration file: {path}")
            if path.is_file() and path.read_text() == data:
                return
        except OSError:
            pass
        _replace(path, data.encode())


def migrate(app, catalog, platform):
    """Preserve an existing deployment without applying a new preset."""
    saved = _read_json(app.RUNTIME_DATA / "dependencies.json") or {}
    selected = saved.get("selected", {})
    receipts = {path.parent.name for path in (app.RUNTIME_DATA / "mason/packages").glob("*/mason-receipt.json")}
    deployment = bool(getattr(app, "MANIFEST", None) and app.MANIFEST.is_file())
    deployment = deployment or bool(saved) or bool(getattr(app, "STATE", None)
                                                   and (app.STATE / "dependencies.json").is_file())
    if not deployment:
        return catalog.default_config(), "default"

    detector = None
    if getattr(app, "Manager", None) is not None:
        try:
            import renorm_deps
            detector = renorm_deps.Dependencies(app)
        except (ImportError, OSError, RuntimeError):
            detector = None

    features = {}
    for identifier, feature in catalog.features.items():
        applies = catalog.feature_applies(feature, platform)
        tools = feature.get("tools", [])
        builtin = platform in feature.get("builtin", [])
        features[identifier] = bool(applies and (
            builtin or (tools and all(_evidence(selected, receipts, tool, detector) for tool in tools))))
    languages = {}
    for identifier, language in catalog.languages.items():
        languages[identifier] = {}
        for role, tools in language.get("components", {}).items():
            languages[identifier][role] = bool(tools and all(
                _evidence(selected, receipts, tool, detector) for tool in tools))

    dependencies = saved.get("policy", {})
    if not isinstance(dependencies, dict):
        dependencies = {}
    default = dependencies.get("default", "auto")
    overrides = dict(dependencies.get("overrides", {}))
    if detector is not None and default in ("auto", "shared", "private"):
        for name, path in selected.items():
            if name not in detector.releases or name in overrides:
                continue
            source = "private" if not Path(path).is_absolute() else "shared"
            if source != default:
                overrides[name] = source
    config = {
        "version": 1,
        "preset": "custom",
        "features": features,
        "languages": languages,
        "dependencies": {
            "default": default,
            "overrides": overrides,
        },
        "retain": [],
    }
    try:
        return catalog.normalized(config), "migrated"
    except RuntimeError:
        # A damaged legacy policy should not block migration or trigger installs.
        config["dependencies"] = {"default": "auto", "overrides": {}}
        return catalog.normalized(config), "migrated"


def load_or_migrate(app, catalog=None, platform=None):
    catalog = catalog or Catalog(app.ROOT)
    platform = platform or ("darwin" if getattr(getattr(app, "host", None), "DARWIN", False) else "linux")
    current = load(app, catalog)
    if current is not None:
        return current, "existing"
    return migrate(app, catalog, platform)


def _set_preset(config, catalog, preset):
    fresh = catalog.preset_config(preset)
    config["preset"] = preset
    config["features"] = fresh["features"]
    config["languages"] = fresh["languages"]
    return config


def from_options(app, options):
    """Build the in-memory configuration for an install/update invocation."""
    catalog = Catalog(app.ROOT)
    config, source = load_or_migrate(app, catalog)
    config = catalog.normalized(config)
    preset = getattr(options, "preset", None)
    customized = False
    if preset:
        config = _set_preset(config, catalog, preset)
    elif source == "default":
        config = _set_preset(config, catalog, "minimal")

    for identifier, enabled in getattr(options, "feature", []) or []:
        if identifier not in catalog.features:
            raise RuntimeError(f"Unknown feature: {identifier}")
        config["features"][identifier] = enabled
        customized = True
    for identifier, enabled in getattr(options, "language", []) or []:
        if identifier not in catalog.languages:
            raise RuntimeError(f"Unknown language: {identifier}")
        for role in catalog.languages[identifier].get("components", {}):
            config["languages"][identifier][role] = enabled
        customized = True
    for identifier, role, enabled in getattr(options, "component", []) or []:
        if identifier not in catalog.languages:
            raise RuntimeError(f"Unknown language: {identifier}")
        if role not in catalog.languages[identifier].get("components", {}):
            raise RuntimeError(f"{identifier} has no {role} component")
        config["languages"][identifier][role] = enabled
        customized = True
    if customized:
        config["preset"] = "custom"

    if getattr(options, "mode", None):
        config["dependencies"]["default"] = options.mode
    for name, policy in getattr(options, "dep", []) or []:
        if name not in set(catalog.tool_names()) | set(catalog.mason):
            raise RuntimeError(f"Unknown dependency: {name}")
        if policy not in POLICIES:
            raise RuntimeError(f"Unknown dependency policy: {policy}")
        config["dependencies"]["overrides"][name] = policy
    return catalog.normalized(config)
