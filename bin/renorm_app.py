#!/usr/bin/env python3
"""Launch RenormTerm and maintain its user-owned deployment."""

import argparse
import struct
from contextlib import ExitStack, suppress
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess as sp
import sys
import tempfile
import uuid

# The installed entry point runs directly from the application directory.
sys.dont_write_bytecode = True

import renorm_config
import renorm_deps
import renorm_deployment
import renorm_image
import renorm_keys
import renorm_maintenance
import renorm_managed
import renorm_manager
import renorm_private
import renorm_settings
import renorm_settings_ui
import renorm_title
import renorm_test
import renorm_validation
import renorm_platform as host
from renorm_manage import Manager, default_shell, dependency_preflight, menu_theme
from renorm_macos import DarwinManager
from renorm_platform import needs_lua_launcher_repair, repair_lua_launcher


ROOT = Path(__file__).resolve().parents[1]
if host.DARWIN and (outer_home := os.environ.pop("RENORM_OUTER_HOME", None)):
    os.environ["HOME"] = outer_home
HOME = Path.home()
ENTRY = HOME / ".local/bin/renorm"


class RollbackStack(ExitStack):
    """Track whether any rollback callback failed during unwinding.

    ExitStack keeps running later callbacks after an earlier one raises.  A
    failed rollback therefore leaves partial state even though the exception
    observed by the caller may only describe the first failure.
    """

    def __init__(self):
        super().__init__()
        self.failed = False

    def callback(self, callback, *args, **kwargs):
        def tracked(*values, **options):
            try:
                return callback(*values, **options)
            except BaseException:
                self.failed = True
                raise
        super().callback(tracked, *args, **kwargs)
        return callback
APP = "renormterm"

def manager():
    return (DarwinManager if host.DARWIN else Manager)(sys.modules[__name__])


LEGACY_BASH_HOOK = (
    b'# RenormTerm\n'
    b'if [ -r "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.bash" ]; then\n'
    b'    . "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.bash"\n'
    b'fi\n'
)
BASH_HOOK = (
    b'# RenormTerm\n'
    b'if [ -n "${BASH_VERSION:-}" ] && [ -z "${__RENORM_SHELL_HOOK_LOADED:-}" ]; then\n'
    b'    if [ -r "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.bash" ]; then\n'
    b'        __RENORM_SHELL_HOOK_LOADED=1\n'
    b'        . "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.bash"\n'
    b'    fi\n'
    b'fi\n'
)
ZSH_HOOK = (
    b'# RenormTerm\n'
    b'if [[ -n ${ZSH_VERSION:-} && -z ${__RENORM_SHELL_HOOK_LOADED:-} ]]; then\n'
    b'    if [[ -r "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.zsh" ]]; then\n'
    b'        typeset -g __RENORM_SHELL_HOOK_LOADED=1\n'
    b'        source "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.zsh"\n'
    b'    fi\n'
    b'fi\n'
)
HOOK = BASH_HOOK
SHELL_HOOK_MARKER = b'# RenormTerm\n'
SHELL_HOOK_BLOCKS = {"bash": (BASH_HOOK, LEGACY_BASH_HOOK), "zsh": (ZSH_HOOK,)}
SHELL_HOOK_NAMES = {
    "bash": (".bashrc", ".bash_profile", ".bash_login", ".profile"),
    "zsh": (".zshrc",),
}


def xdg(name, default):
    value = Path(os.environ.get("RENORM_ORIGINAL_" + name, os.environ.get(name)) or default)
    return value if value.is_absolute() else Path(default)


CONFIG = xdg("XDG_CONFIG_HOME", HOME / ".config") / APP
DATA = xdg("XDG_DATA_HOME", HOME / ".local/share") / APP
STATE = xdg("XDG_STATE_HOME", HOME / ".local/state") / APP
CACHE = xdg("XDG_CACHE_HOME", HOME / ".cache") / APP
RUNTIME = xdg("XDG_RUNTIME_DIR", host.runtime_base())
MANIFEST = STATE / "deployment.json"
RUNTIME_DATA = DATA / "runtime"
NVIM_LOG_LIMIT = 5 * 1024 * 1024
# Only values that Zellij or the workspace editor can overwrite.
SHELL_BASELINE = "RENORM_SHELL_BASELINE"
SHELL_VARIABLES = (
    "PATH", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
    "XDG_RUNTIME_DIR", "VIM", "VIMRUNTIME", "NVIM_APPNAME", "NVIM_LOG_FILE",
)


def run(*args, **kwargs):
    return sp.run(args, check=True, **kwargs)


def execute(*args, env=None):
    os.execvpe(str(args[0]), [str(arg) for arg in args], env or os.environ)


def manifest():
    return json.loads(MANIFEST.read_text()) if MANIFEST.is_file() else {}


def paths(root=None):
    root = ROOT if root is None else root
    return {CONFIG / name: root / "config" / name
            for name in ("nvim", "zellij", "lazygit", "shell")} | {ENTRY: root / "bin/renorm"}


def owned_link(path, recorded):
    return path.is_symlink() and str(path.readlink()) == recorded.get(str(path))


def editor_env(runtime=RUNTIME_DATA):
    env = os.environ.copy()
    env.update(RENORM_ROOT=str(ROOT), RENORM_ENTRY=str(ROOT / "bin/renorm"),
               RENORM_DATA=str(runtime), RENORM_STATE=str(STATE), RENORM_CACHE=str(CACHE))
    env["RENORM_PYTHON"] = sys.executable
    env["PATH"] = os.pathsep.join(map(str, dict.fromkeys((
        runtime / "commands", ROOT / "bin", ENTRY.parent,
        *((runtime / "bin",) if not (runtime / "commands").is_dir() else ()),
        *map(Path, env["PATH"].split(os.pathsep)),
    ))))
    return env


def shell_baseline():
    if SHELL_BASELINE in os.environ:
        return os.environ[SHELL_BASELINE]
    return json.dumps({key: os.environ[key] for key in SHELL_VARIABLES if key in os.environ})


def terminal_env():
    baseline = json.loads(shell_baseline())
    retained = {"RENORM_WORKSPACE_PREFIX",
                "RENORM_TEST_RUN", "RENORM_ORIGINAL_XDG_RUNTIME_DIR"}
    env = {key: value for key, value in os.environ.items()
           if key not in SHELL_VARIABLES and key not in ("NVIM", "NVIM_LISTEN_ADDRESS", "ZELLIJ")
           and not key.startswith("ZELLIJ_") and (not key.startswith("RENORM_") or key in retained)}
    env.update({key: baseline[key] for key in SHELL_VARIABLES if key in baseline})
    env["RENORM_PYTHON"] = sys.executable
    return env


def tool_command(name):
    """Return the checked execution wrapper for a managed tool."""
    app = sys.modules[__name__]
    deps = renorm_deps.Dependencies(app)
    config = renorm_config.load(app, deps.catalog)
    if config is None:
        config = deps.catalog.default_config()
    decision = deps.resolve(name, config, probe=True)
    if decision["status"] != "compatible" or decision["target"] is None:
        raise RuntimeError(
            f"{name} is not available from its configured "
            f"{decision['provider'].title()} provider: {decision['error']}")
    target = decision["target"]
    ok, _applied, error = renorm_validation.binding_state(deps, name, target)
    if not ok:
        raise RuntimeError(f"{name} execution binding needs activation: {error}")
    entry = RUNTIME_DATA / "commands" / name
    if entry.is_symlink() or not entry.is_file() or not os.access(entry, os.X_OK):
        raise RuntimeError(
            f"{name} is not activated. Open RenormTerm Manager "
            "(renorm manage --direct) and activate the configured provider")
    return str(entry)


def prepare_nvim_log(directory, names):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Serialize rotation across editor launches without waiting on another process.
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name in names:
            log = directory / name
            with suppress(FileNotFoundError):
                info = log.lstat()
                if stat.S_ISREG(info.st_mode) and info.st_size >= NVIM_LOG_LIMIT:
                    log.replace(log.with_name(name + ".1"))
    except BlockingIOError:
        pass
    except OSError as error:
        with suppress(OSError):
            print(f"renorm: Could not rotate Neovim logs: {error}", file=sys.stderr)
    finally:
        os.close(directory_fd)

    log = directory / "log"
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(log, flags, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"Not a regular log file: {log}")
    finally:
        os.close(fd)
    return str(log)


def nvim_log_file():
    # Neovim can log before loading init.lua. Give it a usable destination
    # so its own startup fallback does not create .nvimlog in the project.
    try:
        return prepare_nvim_log(STATE / "nvim", ("log", "lsp.log", "mason.log"))
    except OSError as error:
        with suppress(OSError):
            print(f"renorm: Could not open the Neovim log: {error}", file=sys.stderr)
    try:
        os.close(os.open("/dev/stderr", os.O_WRONLY | os.O_APPEND | os.O_NONBLOCK))
    except OSError:
        # Some inherited stderr descriptors, such as Unix sockets, cannot be reopened.
        for parent in (Path("/tmp"), Path("/var/tmp")):
            with suppress(OSError, RuntimeError):
                directory = parent / f"{APP}-nvim-{os.getuid()}"
                Manager.private(directory)
                return prepare_nvim_log(directory, ("log",))
    return "/dev/stderr"


def nvim_env(runtime=RUNTIME_DATA):
    try:
        renorm_settings.ensure_migrated(sys.modules[__name__])
    except (OSError, RuntimeError, ValueError, ImportError):
        pass
    env = editor_env(runtime)
    env["NVIM_APPNAME"] = APP + "/nvim"
    # Neovim's private run directory is independent of the login's systemd bus.
    if host.LINUX:
        env.setdefault("RENORM_SYSTEMD_RUNTIME_DIR", env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    for key, path in (
        ("XDG_CONFIG_HOME", CONFIG), ("XDG_DATA_HOME", DATA),
        ("XDG_STATE_HOME", STATE), ("XDG_CACHE_HOME", CACHE),
    ):
        env[key] = str(path.parent)
    # The child isolates its own XDG tree; resolve the user's native Neovim init
    # from the launch environment before that isolation takes effect.
    env["RENORM_USER_NVIM_INIT"] = str(
        xdg("XDG_CONFIG_HOME", HOME / ".config") / "nvim/init.lua")
    if RUNTIME.is_dir():
        env["XDG_RUNTIME_DIR"] = str(RUNTIME)
    else:
        env.pop("XDG_RUNTIME_DIR", None)
    env["RENORM_SOCKETS"] = str(host.socket_root(
        RUNTIME, xdg("XDG_CACHE_HOME", HOME / ".cache"), True, namespace=STATE))
    for key in ("TMPDIR", "TMP", "TEMP"):
        if key in env and not Path(env[key]).is_absolute():
            env.pop(key)

    env["NVIM_LOG_FILE"] = nvim_log_file()
    return env


def private_directory(path, label):
    """Create a RenormTerm-owned private directory without touching its contents."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise RuntimeError(f"{label}: {path}")
    if info.st_mode & 0o077:
        os.chmod(path, 0o700)


def private_permission_file(path):
    """Return an existing private permission file or reject an untrusted one."""
    info = path.lstat() if os.path.lexists(path) else None
    if info is None:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise RuntimeError(f"Unsafe plugin permission file: {path}")
    # A file that was group/other-writable may already have been modified.
    # Tightening its mode is not enough to make its contents trustworthy.
    if info.st_mode & 0o022:
        raise RuntimeError(f"Unsafe plugin permission file: {path}")
    if info.st_mode & 0o077:
        os.chmod(path, 0o600)
    return info


def zellij_env(make_runtime=True):
    env = editor_env()
    sockets = host.socket_root(RUNTIME, xdg("XDG_CACHE_HOME", HOME / ".cache"), make_runtime, namespace=STATE)
    env["ZELLIJ_SOCKET_DIR"] = str(sockets)
    env["XDG_CACHE_HOME"] = str(CACHE / "zellij-runtime")
    env["XDG_DATA_HOME"] = str(DATA / "multiplexer")
    env["XDG_STATE_HOME"] = str(STATE / "multiplexer")
    if make_runtime:
        private_directory(CACHE, "Unsafe RenormTerm cache directory")
        private_directory(CACHE / "zellij-runtime", "Unsafe Zellij cache directory")
        if host.DARWIN:
            private_directory(CACHE / "zellij-home", "Unsafe Zellij home directory")
    if host.DARWIN:
        env["RENORM_OUTER_HOME"] = str(HOME)
        env["HOME"] = str(CACHE / "zellij-home")
    return env


def name_workspace_pane():
    """Give the editor pane a stable native Zellij title."""
    pane = os.environ.get("ZELLIJ_PANE_ID")
    if not pane:
        return
    env = dict(os.environ)
    pane_id = pane if pane.startswith("terminal_") else f"terminal_{pane}"
    with suppress(OSError, RuntimeError, sp.SubprocessError):
        executable = tool_command("zellij")
        sp.run([executable, "action", "rename-pane", "--pane-id", pane_id, "Workspace"],
               env=env, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL,
               timeout=2, check=False)


def undo_zellij_env():
    for key in ("XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        original = os.environ.pop("RENORM_ORIGINAL_" + key, None)
        if original:
            os.environ[key] = original
        elif original == "":
            os.environ.pop(key, None)


def zellij(*args, layout=None, make_runtime=True, client_token=None):
    try:
        renorm_settings.ensure_migrated(sys.modules[__name__])
    except (OSError, RuntimeError, ValueError, ImportError):
        pass
    env = zellij_env(make_runtime)
    env[SHELL_BASELINE] = shell_baseline()
    for key in ("XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        env["RENORM_ORIGINAL_" + key] = os.environ.get("RENORM_ORIGINAL_" + key, os.environ.get(key, ""))
    source = ROOT / "config/zellij"
    shortcuts = renorm_keys.registry(ROOT)
    config = source
    if make_runtime:
        # Zellij may save local preferences. Give it a private runtime copy.
        config = Path(env["ZELLIJ_SOCKET_DIR"]) / "config"
        Manager.private(config)
        target = config / "config.kdl"
        contents = (source / "config.kdl").read_text()
        # Zellij otherwise follows the host terminal's light/dark report.
        # RenormTerm already owns the palette choice, so pin the matching
        # native frame theme before the first render.
        contents += f'\nexplicit_theme_hue "{menu_theme(sys.modules[__name__])}"\n'
        contents += "\n" + renorm_keys.bindings(shortcuts, str(ROOT / "bin/renorm"),
                                                quit_graphics=layout == "graphics")
        plugin = source / "popup/renorm-popup.wasm"
        url = json.dumps(plugin.as_uri(), ensure_ascii=False)
        entry = json.dumps(str(ROOT / "bin/renorm"), ensure_ascii=False)
        home = json.dumps(str(HOME.resolve()), ensure_ascii=False)
        contents += f"\nplugins {{ renorm-project-bar location={url} {{ project_bar \"1\"; home {home}; }}; }}\n"
        hint_config = " ".join(
            f"hint_{mode.lower()} {json.dumps(label, ensure_ascii=False)};"
            for mode, label in renorm_keys.hints(shortcuts).items()
        )
        contents += f"\nload_plugins {{ {url} {{ url {url}; entry {entry}; hint_delay {json.dumps(str(shortcuts['delay']))}; {hint_config} }}; }}\n"
        # The plugin is bundled with RenormTerm. Pre-authorize only this exact
        # artifact in RenormTerm's isolated Zellij cache.
        if host.DARWIN:
            permission_dir = Path(env["HOME"]) / "Library/Caches/org.Zellij-Contributors.Zellij"
        else:
            permission_dir = Path(env["XDG_CACHE_HOME"]) / "zellij"
        private_directory(permission_dir, "Unsafe plugin permission directory")
        permissions = permission_dir / "permissions.kdl"
        grant = ("ChangeApplicationState; InterceptInput; RunCommands; OpenTerminalsOrPlugins; "
                 "ReadApplicationState; WriteToStdin; ReadPaneContents;")
        quoted_plugin = json.dumps(str(plugin), ensure_ascii=False)
        previous_grant = f"{quoted_plugin} {{ {grant} }}\n"
        new_grant = f"{quoted_plugin} {{ {grant} MessageAndLaunchOtherPlugins; }}\n"
        info = private_permission_file(permissions)
        if info is None:
            Manager.write_file(permissions, new_grant)
        else:
            grants = permissions.read_text()
            if grants == previous_grant:
                Manager.write_file(permissions, new_grant)
            elif (quoted_plugin not in grants
                  and renorm_deployment.inspect(sys.modules[__name__], {})["owner"] == "renormterm"):
                # A migrated installation keeps the existing private permission
                # cache. Grant the bundled plugin at its new versioned path.
                Manager.write_file(permissions, grants.rstrip("\n") + "\n" + new_grant)
        if target.is_symlink() or not target.is_file() or target.read_text() != contents:
            Manager.write_file(target, contents)
    command = [tool_command("zellij"), "--config-dir", config, "--data-dir", DATA / "zellij"]
    if layout:
        command += ["--layout", source / "layouts" / (layout + ".kdl")]
    if client_token:
        preset = config.parent / "clients" / client_token / "keys.kdl"
        keys = renorm_keys.bindings(shortcuts, str(ROOT / "bin/renorm"), args[1], client_token,
                                   f8=os.environ.get("RENORM_WORKSPACE_PREFIX") == "F8")
        Manager.write_file(preset, keys.replace("keybinds clear-defaults=true {", "keybinds {", 1))
        args += ("options", "--keybinds-preset", preset)
    return command + list(args), env


def launch(directory):
    if not os.isatty(0):
        raise RuntimeError("A terminal is required. Use ssh -t from a remote client.")
    return manager().open(directory)


def browse(directory="."):
    """Run the file browser outside the shell integration.

    A child process cannot change its parent's directory, so this form prints
    the selected directory. ``rb`` uses the shell integration to change it.
    """
    if not os.isatty(0):
        raise RuntimeError("A terminal is required for the file browser.")
    start = Path(directory).expanduser().resolve(strict=True)
    if not start.is_dir():
        raise RuntimeError(f"Not a directory: {start}")
    with tempfile.TemporaryDirectory(prefix="renorm-browse-") as temporary:
        selection = Path(temporary) / "selection"
        result = sp.run([sys.executable, "-B", str(ROOT / "bin/renorm"), "_browse",
                         str(selection), str(start)])
        if result.returncode:
            raise RuntimeError("The file browser did not exit cleanly")
        if not selection.is_file():
            return 0
        parts = selection.read_bytes().split(b"\0")
        if len(parts) != 3 or parts[2]:
            raise RuntimeError("The file browser returned an invalid selection")
        action, path = parts[:2]
    if action == b"cd":
        print(os.fsdecode(path))
        print("renorm: shell integration is not loaded; load it to use 'rb' for directory changes.",
              file=sys.stderr)
        return 0
    if action == b"open":
        return launch(os.fsdecode(path))
    raise RuntimeError("The file browser returned an unknown action")


def restore_systemd_runtime():
    # Workspace shells use a private XDG_RUNTIME_DIR; management needs the user bus.
    if host.LINUX and (runtime := os.environ.get("RENORM_SYSTEMD_RUNTIME_DIR")):
        os.environ["XDG_RUNTIME_DIR"] = runtime


def graphics_check():
    if not os.isatty(0) or os.environ.get("ZELLIJ"):
        raise RuntimeError("Run the graphics check from the SSH shell, outside Zellij.")
    return renorm_test.supervise(str(ROOT / "bin/renorm"), "_graphics-start", str(RUNTIME_DATA))


def graphics():
    print("RenormTerm graphics check\n")
    print("Ctrl-r l + arrows: focus | Ctrl-r l Z: fullscreen | Ctrl-r w c: exit")
    print("renorm _view pdf /usr/share/doc/shared-mime-info/shared-mime-info-spec.pdf")
    print("renorm _view image /usr/share/pixmaps/nvidia-settings.png")
    print("Use any local scanned PDF and large image to repeat the check. q closes the viewer.")
    sys.stdout.flush()
    path = renorm_test.worker()
    env = editor_env()
    env.update(HISTFILE=str(path / "history"), XDG_RUNTIME_DIR=str(path / "run"))
    execute("bash", "--rcfile", ROOT / "config/shell/rc.bash", "-i", env=env)


def restore_pdf_mark(path, state_path, reader):
    # TermPDF v0.5.0 keys marks by canonical path and PDF hash. A Typst
    # render is rebuilt in a fresh private directory, so seed its new key.
    try:
        state = json.loads(state_path.read_text())
        mark = state.get("mark") if isinstance(state, dict) else None
        if not isinstance(mark, dict) or not {
            "ref_id", "page_index", "relative_x", "relative_y", "zoom_percent",
        } <= mark.keys():
            return
        resolved = path.resolve()
        digest = renorm_deps.file_digest(resolved)
        key = hashlib.sha256(os.fsencode(resolved) + b"\0" + digest.encode()).hexdigest()
        directory = reader / "Library/Application Support" if host.DARWIN else reader
        marks = directory / "termpdf/marks.json"
        marks.parent.mkdir(parents=True, exist_ok=True)
        marks.write_text(json.dumps({"schema": "termpdf.marks.v1", "documents": {
            key: {"source_path": str(resolved), "source_sha256": digest, "marks": {"renorm-session": mark}},
        }}))
    except (OSError, ValueError):
        pass


def termpdf_control_socket(binary, value):
    """Return a safe control-socket path only for a capable TermPDF build."""
    try:
        candidate = Path(value).absolute()
        parent = candidate.parent.resolve(strict=True)
        resolved = parent / candidate.name
        if len(os.fsencode(resolved)) > 100:
            return None
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077):
            return None
        if os.path.lexists(resolved):
            return None
        requirements = json.loads((ROOT / "deps/compatibility.json").read_text())
        if not renorm_deps.tool_capability(
                requirements, "termpdf", "control_socket", binary, os.environ):
            return None
        return str(resolved)
    except (OSError, ValueError, RuntimeError):
        return None


def preview_ready(resource_dir):
    """Mark that a preview viewer completed its own initialization."""
    if not resource_dir:
        return
    try:
        (Path(resource_dir) / "ready").write_text("")
    except OSError:
        pass


def run_termpdf(args, control_socket, resource_dir=None):
    """Run TermPDF, retrying once without an unavailable control socket."""
    with tempfile.TemporaryFile() as errors:
        process = sp.Popen(args, stderr=errors)
        try:
            code = process.wait(timeout=1.0)
        except sp.TimeoutExpired:
            preview_ready(resource_dir)
            code = process.wait()
        if code == 0:
            return code
        errors.seek(0)
        detail = errors.read().decode("utf-8", "replace")
        if control_socket and "control socket" in detail.lower():
            try:
                os.unlink(control_socket)
            except OSError:
                pass
            try:
                index = args.index("--control-socket")
            except ValueError:
                index = -1
            fallback = args[:index] + args[index + 2:] if index >= 0 else args
            return run_termpdf(fallback, None, resource_dir)
        if detail:
            sys.stderr.write(detail)
        return code


def view(kind, path, resource_dir=None, control_socket=None):
    path = Path(path).absolute()
    state_path = Path(resource_dir) / "state.json" if resource_dir else None
    if not control_socket and resource_dir:
        marker = Path(resource_dir) / "control-socket"
        try:
            control_socket = marker.read_text().strip()
        except OSError:
            pass
    if kind == "markdown":
        env = nvim_env()
        if state_path:
            env["RENORM_PREVIEW_STATE"] = str(state_path)
        execute(tool_command("nvim"), "-R", "-n", "-i", "NONE", "-u", ROOT / "config/nvim/markdown-preview.lua",
                "--", path, env=env)
    if kind == "image":
        renorm_image.view(path, RUNTIME_DATA / "native/renorm-macos" if host.DARWIN else None,
                          state_path, None if host.DARWIN else tool_command("timg"))
        return
    binary = tool_command("termpdf")
    if resource_dir:
        reader = Path(resource_dir) / "reader"
        os.environ["XDG_STATE_HOME"] = str(reader)
        if host.DARWIN:
            os.environ["HOME"] = str(reader)
        if state_path.is_file():
            restore_pdf_mark(path, state_path, reader)
    else:
        os.environ["XDG_STATE_HOME"] = str(STATE)
    socket_path = termpdf_control_socket(binary, control_socket) if control_socket else None
    args = [binary, "--force-kitty"]
    if socket_path:
        args += ["--control-socket", socket_path]
    if kind in ("watch", "pdf"):
        args.append("--watch")
    args.append(str(path))
    if socket_path:
        return run_termpdf(args, socket_path, resource_dir)
    return run_termpdf(args, None, resource_dir)


def verify_macos_helper(runtime):
    helper = runtime / "native/renorm-macos"
    result = run(helper, "probe", capture_output=True, text=True)
    if result.stdout.strip() != "renorm-macos 4":
        raise RuntimeError("Invalid macOS runtime helper")
    process = run(helper, "process", str(os.getpid()), capture_output=True, text=True)
    if not process.stdout.startswith(f"{os.getpid()}:"):
        raise RuntimeError("Invalid macOS process identity query")
    with tempfile.TemporaryDirectory(prefix="rt-image-") as folder:
        source = Path(folder) / "fixture.svg"
        source.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="16">'
                          '<rect width="32" height="16" fill="red"/></svg>')
        png = run(helper, "image", source, "8", "8", stdout=sp.PIPE).stdout
        if len(png) < 24 or png[:8] != b"\x89PNG\r\n\x1a\n" or struct.unpack_from(">II", png, 16) != (8, 4):
            raise RuntimeError("The macOS runtime helper did not render a valid scaled PNG")


_NEOVIM_URI_SAFE = frozenset(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.!~*'()")


def _nvim_uri_encode(value):
    """Encode a path exactly like Neovim's ``uri_encode(value, 'rfc2396')``."""
    try:
        raw = os.fsencode(str(value))
    except UnicodeEncodeError:
        return None
    return "".join(chr(byte) if byte in _NEOVIM_URI_SAFE else f"%{byte:02x}"
                   for byte in raw)


def lua_cache_filename(cache, sample):
    """Return the file Neovim uses for a compiled Lua module, or None."""
    encoded = _nvim_uri_encode(sample)
    if encoded is None:
        return None
    # vim.loader appends 'c' to '<name>.lua' and '.luac' otherwise.
    suffix = "c" if encoded.endswith(".lua") else ".luac"
    return Path(cache) / (encoded + suffix)


def _path_limit(path, name, default):
    probe = Path(path)
    while True:
        try:
            if probe.exists():
                break
        except OSError:
            pass
        if probe == probe.parent:
            break
        probe = probe.parent
    try:
        value = os.pathconf(probe, name)
    except (OSError, ValueError):
        return default
    # POSIX permits -1 for an indeterminate limit when errno is unchanged.
    return value if isinstance(value, int) and value > 0 else default


def verify_lua_cache_path(runtime):
    """Diagnose Neovim Lua cache limits using its real filename rule.

    Neovim stores each compiled Lua module as one percent-encoded filename
    below ``stdpath('cache')/luac``.  The *filename* is limited by NAME_MAX;
    the complete path is limited by PATH_MAX.  Checking the complete path
    against NAME_MAX rejects valid long XDG cache roots.
    """
    cache = CACHE / "nvim/luac"
    name_max = _path_limit(cache, "PC_NAME_MAX", 255)
    path_max = _path_limit(cache, "PC_PATH_MAX", 4096)
    nvim_tree = "nvim-macos-arm64" if host.DARWIN else "nvim-linux-x86_64"
    samples = (
        runtime / "tools/nvim" / nvim_tree / "share/nvim/runtime/lua/vim/treesitter/languagetree.lua",
        runtime / "lazy/nvim-treesitter/lua/nvim-treesitter/install.lua",
        ROOT / "config/nvim/lua/renorm/bootstrap.lua",
    )
    for sample in samples:
        filename = lua_cache_filename(cache, sample)
        if filename is None:
            continue
        name_length = len(os.fsencode(filename.name))
        if name_length > name_max:
            raise RuntimeError(
                "Neovim cannot cache compiled Lua modules because the encoded cache "
                f"filename is too long ({name_length} bytes; NAME_MAX is {name_max}). "
                f"Use a shorter HOME or XDG_CACHE_HOME. Current cache: {cache}")
        path_length = len(os.fsencode(str(filename)))
        if path_length > path_max:
            raise RuntimeError(
                "Neovim cannot cache compiled Lua modules because the full cache path "
                f"is too long ({path_length} bytes; PATH_MAX is {path_max}). "
                f"Use a shorter HOME or XDG_CACHE_HOME. Current cache: {cache}")


def editor_check(runtime, sync=False, mason_update_only=False, mason_names=None,
                 reconcile=False, mason_selection=None):
    verify_lua_cache_path(runtime)
    env = nvim_env(runtime)
    if host.DARWIN:
        verify_macos_helper(runtime)
    if sync or mason_names:
        env["npm_config_cache"] = str(CACHE / "npm")
        env["RENORM_BOOTSTRAP"] = "1"
    if mason_names:
        env["RENORM_MASON_NAMES"] = json.dumps(sorted(mason_names))
    elif sync and mason_selection is not None:
        env["RENORM_MASON_NAMES"] = json.dumps(sorted(mason_selection))
    if sync:
        if mason_update_only:
            env["RENORM_MASON_UPDATE_ONLY"] = "1"
        lock = runtime / ".plugin-lock.json"
        shutil.copyfile(ROOT / "config/nvim/lazy-lock.json", lock)
        env["RENORM_PLUGIN_LOCK"] = str(lock)
    config = ROOT / "config/nvim/init.lua"
    bootstrap = "require('renorm.bootstrap')"
    if mason_names:
        tasks = bootstrap + ".sync_mason(vim.json.decode(vim.env.RENORM_MASON_NAMES))"
    else:
        sync_call = ".sync(true); " if reconcile else ".sync(); "
        tasks = (bootstrap + sync_call if sync else "") + bootstrap + ".check()"
    cmd = (
        "lua local ok, err = xpcall(function() assert(vim.v.errmsg == '', vim.v.errmsg); "
        + tasks + " end, debug.traceback); "
        + "if not ok then io.stderr:write(err .. '\\n'); vim.cmd('cquit') end"
    )
    run("nvim", "-i", "NONE", "--headless", "-u", config, "-c", cmd, "-c", "qa", env=env)
    if sync:
        lock.unlink()
        repair_lua_launcher(runtime)
        editor_check(runtime)
    elif (not mason_names or "lua-language-server" in mason_names) and (
            runtime / "mason/bin/lua-language-server").is_file():
        if mason_names:
            repair_lua_launcher(runtime)
        run(runtime / "mason/bin/lua-language-server", "--version", env=env,
            capture_output=True, timeout=10)


def install_lazy(runtime):
    env = editor_env(runtime)
    directory = runtime / "lazy/lazy.nvim"
    lock = json.loads((ROOT / "config/nvim/lazy-lock.json").read_text())
    commit = lock["lazy.nvim"]["commit"]
    if not (directory / ".git").exists():
        directory.mkdir(parents=True)
        run("git", "init", "-q", directory, env=env)
        run("git", "-C", directory, "remote", "add", "origin", "https://github.com/folke/lazy.nvim.git", env=env)
    found = sp.run(["git", "-C", directory, "cat-file", "-e", f"{commit}^{{commit}}"],
                   stdout=sp.DEVNULL, stderr=sp.DEVNULL, env=env)
    if found.returncode:
        run("git", "-C", directory, "fetch", "--depth=1", "origin", commit, env=env)
    run("git", "-C", directory, "checkout", "--detach", commit, "-q", env=env)


def lock_hash(mason_selection=None):
    files = ("deps/mason.txt", "config/nvim/lazy-lock.json")
    digest = hashlib.sha256()
    for file in files:
        digest.update((ROOT / file).read_bytes())
    if mason_selection is None:
        records = renorm_private.load(sys.modules[__name__])["installations"]
        mason_selection = sorted(name for name, record in records.items()
                                 if record.get("backend") == renorm_private.BACKEND_MASON)
    selected = set(mason_selection)
    optional = ROOT / "deps/mason-optional.txt"
    if optional.is_file():
        for line in optional.read_text().splitlines():
            name = line.split("@", 1)[0]
            if line and name in selected:
                digest.update((line + "\n").encode())
    digest.update(json.dumps(sorted(mason_selection), ensure_ascii=False).encode())
    return digest.hexdigest()


def relocate_links(stage):
    for path in stage.rglob("*"):
        if path.is_symlink():
            target = path.readlink()
            if target.is_absolute() and target.is_relative_to(stage):
                path.unlink()
                path.symlink_to(os.path.relpath(target, path.parent))


def dependency_plan(options, refresh=()):
    renorm_deps.require_current_schema(sys.modules[__name__])
    deps = renorm_deps.Dependencies(sys.modules[__name__])
    if options.dry_run and getattr(options, "review_observation", False):
        with deps.observation():
            return _dependency_plan(deps, options, refresh)
    if getattr(options, "manager_apply", False):
        return _dependency_plan(deps, options, refresh)
    return _dependency_plan(deps, options, refresh)


def config_dependency_scope(deps, config, saved, mason_selection, extra=()):
    """Find affected dependencies of a change to an existing deployment."""
    base = renorm_config.load(deps.app, deps.catalog)
    if base is None:
        return None
    scope = set(extra)
    old_overrides = base["dependencies"]["overrides"]
    new_overrides = config["dependencies"]["overrides"]
    scope.update(name for name in old_overrides.keys() | new_overrides.keys() if
                 (old_overrides.get(name) or deps.default_policy(name))
                 != (new_overrides.get(name) or deps.default_policy(name)))
    universe = set(getattr(deps, "names", ())) | set(getattr(deps, "mason", {}))
    backends = deps.brew if host.DARWIN else deps.packages
    runtime = {name: set(values.get("runtime", ())) for name, values in deps.mason.items()}
    while True:
        affected = set(scope)
        packages = {backends[name] for name in scope if backends.get(name)}
        affected.update(name for name in universe if backends.get(name) in packages)
        for name in universe & runtime.keys():
            if runtime[name] & scope:
                affected.add(name)
            if name in scope:
                affected.update(runtime[name])
        if affected == scope:
            return scope
        scope = affected


def dependency_auto_policy(deps, name):
    """Choose a first-installation provider from observed compatibility."""
    if deps.policy_supported(name, "shared") and deps.resolve(
            name, policy="shared", probe=True)["status"] == "compatible":
        return "shared"
    if deps.policy_supported(name, "private"):
        return "private"
    return "shared"


def interactive_dependency_mode():
    print("Dependency installation mode:")
    print("  1. Auto (Recommended)")
    print("  2. Private")
    print("  3. Advanced")
    while True:
        choice = input("Mode [1]: ").strip().lower() or "1"
        if choice in ("1", "a", "auto"):
            return "auto"
        if choice in ("2", "p", "private"):
            return "private"
        if choice in ("3", "advanced"):
            return "advanced"
        print("Enter 1, 2, or 3.")


def interactive_dependency_choices(deps, names):
    print("Advanced: press Enter to keep the Auto recommendation, or enter p/s.")
    overrides = {}
    for name in names:
        recommendation = dependency_auto_policy(deps, name)
        if name in deps.mason:
            private = True
            shared = deps.mason_provider(name, "shared")["provider"] == "shared"
        else:
            private = deps.policy_supported(name, "private")
            shared = (deps.policy_supported(name, "shared")
                      and deps.resolve(name, policy="shared", probe=True)["status"]
                      == "compatible")
        if not (private and shared):
            continue
        while True:
            answer = input(f"  {name} [auto: {recommendation}]: ").strip().lower()
            if answer in ("", "a", "auto"):
                break
            if answer in ("p", "private") and private:
                overrides[name] = "private"
                break
            if answer in ("s", "shared") and shared:
                overrides[name] = "shared"
                break
            print("  Enter p, s, or leave blank for Auto.")
    return overrides


def dependency_install_hint(deps, name, package, release):
    formula = (deps.brew or {}).get(name)
    if isinstance(formula, str) and formula.strip():
        return f"Homebrew: brew install {formula.strip()}"
    if isinstance(package, str) and package.strip():
        return f"Ubuntu package: sudo apt-get install {package.strip()}"
    if release:
        return f"verified release: {release['url']}"
    return f"install {name} outside RenormTerm or disable the component that requires it"


def _dependency_plan(deps, options, refresh):
    config = getattr(options, "config_data", None)
    if config is None:
        config = renorm_config.from_options(sys.modules[__name__], options)
        options.config_data = config
    catalog = deps.catalog
    platform = "darwin" if host.DARWIN else "linux"
    repair_names = set(getattr(options, "repair", None) or ())
    excluded_names = set(getattr(options, "excluded_packages", None) or ())
    known_tools = set(catalog.tool_names()) | set(deps.libraries)
    unknown_repairs = repair_names - known_tools
    if unknown_repairs:
        raise RuntimeError("Unknown repair targets: " + ", ".join(sorted(unknown_repairs)))
    saved = deps.saved()
    saved_selected = {name: value for name, value in
                      (saved.get("selected") or {}).items()
                      if name not in excluded_names}
    selection = deps.mason_selection() if hasattr(deps, "mason_selection") else None
    saved_mason = set(selection or ()) - excluded_names
    installation = getattr(options, "installation_to_remove", None)
    preserved = installation.get("preserve_provider") if installation else None
    base_config = getattr(options, "application_base_config", None)
    base_app = getattr(deps, "app", None)
    if base_config is None and base_app is not None:
        try:
            base_config = renorm_config.load(base_app, deps.catalog)
        except RuntimeError:
            base_config = None
    config_only = bool(
        base_config is not None
        and renorm_config.activation_only(base_config, config)
        and not any((getattr(options, "update", False),
                     getattr(options, "local", False),
                     getattr(options, "repair", None),
                     getattr(options, "preset", None),
                     getattr(options, "runtime_only", False),
                     getattr(options, "installation_to_remove", None),
                     getattr(options, "prune_unused_private", False),
                     getattr(options, "archives", None),
                     getattr(options, "application_upgrade", False)))
    )
    if config_only:
        options.config_only = True
        options.scope = None
        options.prior_mason = None
        options.mason_selection = []
        options.plan_providers = {}
        options.plan_paths = {}
        options.plan_actions = {}
        options.plan_bindings = {}
        options.plan_binding_changes = []
        options.plan_blockers = []
        options.plan_clangd = None
        if getattr(options, "dry_run", False):
            print("Feature and language component changes apply to newly opened workspaces.")
        return None, {}, {}, {"overrides": dict(
            (config.get("dependencies") or {}).get("overrides") or {})}
    initial = base_config is None and not saved_selected
    preset = getattr(options, "preset", None)
    if preset is None and initial:
        preset = config.get("preset", "minimal")
        if preset not in catalog.presets:
            preset = "minimal"
    if getattr(options, "runtime_only", False):
        required = set(catalog.runtime_tools(config, platform))
    elif preset:
        required = set(catalog.preset_tools(preset, platform))
    else:
        required = set(catalog.core)
    old_overrides = ((base_config or {}).get("dependencies") or {}).get("overrides", {})
    new_overrides = (config.get("dependencies") or {}).get("overrides", {})
    removed_dependencies = set(getattr(options, "removed_dependencies", ()) or ())
    changed_policy = {
        name for name in old_overrides.keys() | new_overrides.keys()
        if name not in removed_dependencies
        and (old_overrides.get(name) or deps.default_policy(name))
        != (new_overrides.get(name) or deps.default_policy(name))
    }
    runtime_prerequisites = set()
    pending = [name for name in repair_names if name in deps.mason]
    while pending:
        package = pending.pop()
        for name in deps.mason.get(package, {}).get("runtime", ()):
            if name in runtime_prerequisites:
                continue
            runtime_prerequisites.add(name)
            if name in deps.mason:
                pending.append(name)
    required = ((required | repair_names | changed_policy | runtime_prerequisites)
                - excluded_names) - removed_dependencies
    if getattr(options, "application_upgrade", False):
        required = renorm_deps.platform_tools(required)
        required_names = required - deps.mason.keys()
    else:
        required_names = {name for name in required if name in deps.names}
    mason_names = sorted({name for name in required if name in deps.mason})

    scope = None
    prior_mason = None
    if getattr(options, "manager_apply", False):
        prior_mason = deps.mason_selection() or []
        extra = {name for name in getattr(options, "forced_scope", ()) or ()}
        if installation:
            extra.add(installation["name"])
        scope = config_dependency_scope(deps, config, saved, prior_mason, extra=extra)
        if scope is None and getattr(options, "scoped", False):
            scope = set(getattr(options, "forced_scope", ()) or ())
            if installation:
                scope.add(installation["name"])
        if scope is not None:
            scoped = {name for name in scope
                      if (name in saved_selected or name in saved_mason
                          or name in repair_names)
                      and (name in getattr(deps, "names", ()) or name in deps.mason)}
            required_names = {name for name in required_names | scoped
                              if name in scope or name in runtime_prerequisites}
            mason_names = sorted(name for name in set(mason_names) | scoped
                                 if (name in scope or name in runtime_prerequisites)
                                 and name in deps.mason)
    options.scope = scope
    options.prior_mason = prior_mason
    policy = config.get("dependencies", {})
    configured_overrides = dict(policy.get("overrides", {}))
    cli_overrides = dict(getattr(options, "dep", []) or [])
    known = set(deps.catalog.tool_names()) | set(deps.libraries)
    unknown = (set(configured_overrides) | set(cli_overrides)) - known
    if unknown:
        raise RuntimeError("Unknown dependencies: " + ", ".join(sorted(unknown)))

    mode = getattr(options, "dependency_mode", None)
    application_upgrade = getattr(options, "application_upgrade", False)
    if application_upgrade and mode is not None:
        raise RuntimeError("--dependency-mode is not supported for application-only upgrades")
    if mode is not None and not initial:
        raise RuntimeError("Bulk dependency modes apply only to a first installation; "
                           "use --dep NAME=shared|private for an established installation")

    def auto_policy(name):
        return dependency_auto_policy(deps, name)

    def mode_policy(name):
        private = deps.policy_supported(name, "private")
        shared = deps.policy_supported(name, "shared")
        if mode in (None, "auto", "advanced"):
            return auto_policy(name)
        if mode == "private":
            if private:
                return "private"
            if shared:
                return "shared"
            raise RuntimeError(f"{name}: no supported dependency provider is available")
        raise RuntimeError(f"Unknown dependency mode: {mode}")

    interactive = (initial
                   and not getattr(options, "dry_run", False)
                   and not getattr(options, "manager_apply", False)
                   and not getattr(options, "update", False)
                   and not getattr(options, "local", False)
                   and not getattr(options, "yes", False)
                   and sys.stdin.isatty() and not cli_overrides)
    if interactive:
        names = sorted(set(required_names) | set(mason_names))
        if mode is None:
            mode = interactive_dependency_mode()
        if mode == "advanced":
            cli_overrides.update(interactive_dependency_choices(deps, names))

    saved_overrides = dict(configured_overrides)
    saved_overrides.update(cli_overrides)
    overrides = dict(saved_overrides)
    # Explicit Private maintenance targets keep their recorded backend even
    # when the user's configured Provider is Shared.  The saved configuration
    # is never changed by these operations.
    for name in getattr(options, "private_repair_targets", ()) or ():
        overrides[name] = "private"
    for name in sorted(set(required_names) | set(mason_names)):
        if name in overrides:
            continue
        if initial and mode is not None:
            overrides[name] = mode_policy(name)
        elif base_config is None:
            overrides[name] = auto_policy(name)
        else:
            overrides[name] = deps.default_policy(name)
        # First-install provisioning records only the concrete non-default
        # choices needed to keep its selected provider. Explicit user
        # overrides above are always saved, including values equal to default.
        if (base_config is None
                and overrides[name] != deps.default_policy(name)):
            saved_overrides[name] = overrides[name]
    # A newly selected Shared provider must already have a compatible leading
    # installation, including for an unused package. An unchanged Shared
    # selection is allowed to remain pending.
    for name, provider in sorted(overrides.items()):
        base_provider = (deps.configured_policy(base_config, name)
                         if base_config is not None
                         else deps.default_policy(name))
        if provider != "shared" or base_provider == "shared":
            continue
        decision = deps.resolve(name, policy="shared", probe=True)
        if decision["status"] != "compatible":
            raise RuntimeError(
                f"{name}: choose a compatible Shared installation before switching; "
                + decision["error"])
    config["dependencies"] = {"overrides": saved_overrides}
    options.config_data = config
    stable = bool(options.update or options.local)

    def tool_policy(name):
        return overrides.get(name) or deps.default_policy(name)

    providers = {}
    if mason_names:
        with deps.observation():
            for name in mason_names:
                providers[name] = deps.mason_provider(name, tool_policy(name))
    options.mason_selection = sorted(
        name for name, provider in providers.items()
        if provider["provider"] == "private"
        or (provider["install"] and not stable))
    if prior_mason is not None:
        installed_mason = set(prior_mason)
    else:
        selection = deps.mason_selection() if hasattr(deps, "mason_selection") else None
        installed_mason = set(selection or ())
    installed_mason -= excluded_names | removed_dependencies
    if scope is not None:
        installed_mason -= scope
        options.mason_selection = sorted(set(options.mason_selection) | installed_mason)
    elif stable:
        # Ordinary updates keep installed Private Mason packages selected.
        options.mason_selection = sorted(installed_mason | set(options.mason_selection))
    else:
        options.mason_selection = sorted(set(options.mason_selection) | installed_mason)
    options.mason_selection = sorted(set(options.mason_selection) - removed_dependencies)
    previous = dict(saved_selected)
    scan_policies = {name: tool_policy(name) for name in required_names}
    scan_options = {"libraries": deps.libraries.keys() & scope} if scope is not None else {}
    if installation:
        scan_options["exclude"] = lambda name, path: (
            name == installation["name"] and
            (renorm_maintenance._candidate_matches_path(installation, path) or
             (preserved and Path(preserved) != path)))
    selected = deps.scan(
        names=sorted(required_names), policies=scan_policies,
        full=not options.dry_run or bool(getattr(options, "full_scan", False)),
        **scan_options)
    for name, provider in providers.items():
        target = provider.get("target")
        if target is None and provider["install"] and not (options.update or options.local):
            target = str(RUNTIME_DATA / "mason/bin" / deps.mason[name]["executable"])
        if target is not None:
            selected[name] = Path(target)
    for name, value in saved_selected.items():
        if (name in selected or name in required_names or name in mason_names
                or name in removed_dependencies):
            continue
        if scope is not None and name in scope:
            continue
        path = Path(value)
        if not path.is_absolute():
            path = RUNTIME_DATA / path
        if path.is_file() and os.access(path, os.X_OK):
            selected[name] = path
    options.plan_bindings = {
        name: {"before": (saved_selected.get(name)),
               "after": deps.encode(path)}
        for name, path in selected.items() if path is not None}
    options.plan_binding_changes = sorted(binding_changes(deps, selected))
    options.plan_clangd = None
    if "clangd" in selected and "clangd" in providers:
        path = selected["clangd"]
        if Path(path).is_file():
            options.plan_clangd = renorm_deps.clangd_identity(path)
            print(f"clangd external: {path} | {providers['clangd']['version']}")
    if hasattr(options, "reviewed_clangd") and options.reviewed_clangd != options.plan_clangd:
        raise RuntimeError("The reviewed clangd executable changed; review dependencies again")

    if stable:
        for name in sorted(providers):
            if providers[name].get("reason"):
                print(f"Provider {name}: {providers[name]['reason']}")

    features = sorted(catalog.enabled_features(config))
    components = [f"{language}.{role}" for language, roles in sorted(
        catalog.enabled_components(config).items()) for role in sorted(roles)]
    print(f"Configuration: {config.get('preset', 'custom')}"
          + (f" | Features: {', '.join(features)}" if features else " | No optional features")
          + (f" | Components: {', '.join(components)}" if components else ""))
    reused = sorted(name for name, path in selected.items()
                    if path is not None and not path.is_relative_to(RUNTIME_DATA))
    if reused:
        print("Reuse: " + ", ".join(reused))

    actions = {}
    blockers = []
    core_missing = []
    for name in sorted(required_names - selected.keys()
                       | {n for n, path in selected.items() if path is None}):
        if application_upgrade and name not in previous and name not in catalog.core:
            print(f"Not installed: {name}. The application transition preserves the "
                  "configured provider for later activation.")
            continue
        package = deps.packages.get(name, name if name in deps.libraries else None)
        release = deps.releases.get(name)
        policy_name = tool_policy(name)
        if options.update or options.local or policy_name == "manual":
            method = "manual"
        else:
            method = dependency_backend(deps, name, package, release, policy_name)
        if options.update and method == "manual":
            # Updating never restores a tool the user removed or declined.
            if name in catalog.core:
                core_missing.append(name)
            else:
                print(f"Not installed: {name}. Update does not install optional tools; "
                      "use renorm manage install to add it")
            continue
        if method == "private":
            destination = RUNTIME_DATA / "tools" / name
            source = release["url"]
            if options.archives:
                archive = options.archives / source.rsplit("/", 1)[-1]
                if archive.is_file():
                    source = str(archive)
            print(f"Plan {name}: private release {source} -> {destination}")
        else:
            hint = dependency_install_hint(deps, name, package, release)
            print(f"Plan {name}: install a compatible version yourself; RenormTerm does not "
                  f"install Shared software"
                  + (f" ({hint})" if hint else ""))
        actions[name] = (method, package)
        if method == "manual" and not (options.update or options.local):
            if policy_name == "private" and not (release or name in deps.mason):
                blockers.append(f"{name}: private installation is not provided by RenormTerm")
            elif policy_name == "shared":
                message = (f"{name}: install a compatible Shared installation yourself; "
                           "RenormTerm does not install or replace Shared software")
                if application_upgrade and name in catalog.core:
                    detail = deps.resolve(name, policy="shared", probe=True).get("error") or message
                    hint = dependency_install_hint(deps, name, package, release)
                    blockers.append(detail + (f" ({hint})" if hint else ""))
                elif scope is None and not application_upgrade:
                    blockers.append(message)
                else:
                    print("Not installed: " + message)
            else:
                hint = dependency_install_hint(deps, name, package, release)
                used_by = ", ".join(catalog.tool_usage(
                    config, "darwin" if host.DARWIN else "linux").get(name, []) or [])
                blockers.append(f"{name}: install a compatible version yourself"
                                + (f" ({hint})" if hint else "")
                                + (f"; required by {used_by}" if used_by else ""))
    options.plan_blockers = blockers

    if application_upgrade:
        refresh = (set(refresh) | set(deps.release_refresh_names(previous))) - removed_dependencies
    for name in sorted(set(refresh)):
        if name not in deps.releases or (name not in required_names and name not in previous):
            raise RuntimeError(f"Cannot refresh unknown or disabled dependency: {name}")
        installed = selected.get(name)
        prior = previous.get(name)
        if installed is not None:
            private = deps._private_selection(name, deps.encode(installed))
        else:
            private = bool(prior and deps._private_selection(name, prior))
        if not private:
            raise RuntimeError(f"Cannot refresh {name}: it is not installed privately")
        actions[name] = ("private", None)
        print(f"Update {name}: refresh the pinned private release")

    mason_repairs = set()
    mason_receipts = None
    for name in mason_names:
        provider = providers[name]
        provider_policy = provider["policy"]
        if scope is not None and provider["provider"] == "private":
            private = provider.get("target")
            # Validate consumers with the newly planned runtime after staging.
            runtime_changes = (set(deps.mason[name].get("runtime", ())) &
                               (set(actions) | {tool for tool in required_names
                                if tool in selected and deps.encode(selected[tool]) != previous.get(tool)}))
            ready = bool(private and (runtime_changes or
                         deps._mason_probe(name, Path(private), env=editor_env(), runtime=RUNTIME_DATA)[1]))
            if not ready:
                if mason_receipts is None:
                    mason_receipts = deps.mason_receipts()
                package = RUNTIME_DATA / "mason/packages" / name
                if os.path.lexists(package):
                    if not deps.mason_owned(name, mason_receipts):
                        blockers.append(f"{name}: repair the manually installed Mason package first")
                        continue
                    mason_repairs.add(name)
                actions[name] = ("mason", None)
                print(f"Plan {name}: {'repair' if name in mason_repairs else 'install'} Mason package")
                continue
        if provider["provider"] is not None:
            continue
        if provider["install"]:
            if options.update or options.local:
                print(f"Not installed: {name}. Update does not restore optional Mason tools; "
                      "use renorm manage install to add it")
                continue
            actions[name] = ("mason", None)
            print(f"Plan {name}: private Mason package")
            continue
        if application_upgrade and name in catalog.core:
            hint = dependency_install_hint(
                deps, name, deps.packages.get(name), deps.releases.get(name))
            blockers.append((provider.get("reason") or f"{name}: no compatible provider is available")
                            + (f" ({hint})" if hint else ""))
        if (scope is None and (name == "clangd" and
                (provider_policy == "shared" or stable and saved.get("selected", {}).get(name)))):
            blockers.append(f"{name}: {provider['reason'] or 'no compatible provider is available'}")
        if options.update or options.local:
            print(f"Not updated: {name}. " + (provider.get("reason") or
                                              "no compatible provider is available"))
        else:
            print(f"Plan {name}: {provider.get('reason') or 'no compatible provider is available'}")
            actions[name] = ("manual", None)
        continue

    planned_names = sorted(set(required_names) | set(mason_names))

    def planned_selected(name):
        if name in providers:
            return providers[name]["provider"] in ("shared", "private")
        return selected.get(name) is not None

    def planned_shared(name):
        if name in providers:
            return providers[name]["provider"] == "shared"
        value = selected.get(name)
        if value is None:
            return False
        path = Path(value)
        return path.is_absolute() and not path.is_relative_to(RUNTIME_DATA)

    reused_shared = [name for name in planned_names
                     if overrides.get(name) == "shared" and planned_shared(name)]
    reused_private = [name for name in planned_names
                      if overrides.get(name) == "private" and planned_selected(name)
                      and name not in actions]
    new_private = sorted(name for name, (method, _) in actions.items()
                         if method in ("private", "mason"))
    missing_shared = [name for name in planned_names
                      if overrides.get(name) == "shared" and not planned_selected(name)]
    print("Dependency plan:", mode or "preserve")
    if reused_shared:
        print("  Reused Shared: " + ", ".join(reused_shared))
    if reused_private:
        print("  Reused Private: " + ", ".join(reused_private))
    if new_private:
        print("  New Private: " + ", ".join(new_private))
    if missing_shared:
        print("  Missing Shared (prepare manually): " + ", ".join(missing_shared))

    if core_missing and options.update:
        raise RuntimeError("Core dependencies are missing: " + ", ".join(sorted(core_missing))
                           + ". Run renorm manage install to repair the runtime")

    if application_upgrade:
        for name, (method, _package) in actions.items():
            private_root = RUNTIME_DATA / "tools" / name
            if method == "private" and os.path.lexists(private_root):
                state = renorm_private.health(deps.app, name)
                if (private_root.is_symlink() or state["status"] != renorm_private.HEALTHY
                        or state.get("backend") != renorm_private.BACKEND_RELEASE):
                    blockers.append(f"{name}: existing private release ownership is unverified")
    options.mason_repairs = mason_repairs
    prune_requested = getattr(options, "prune_unused_private", False)
    unused_private, unused_mason, manual_mason = (), (), ()
    usage = set(catalog.runtime_tools(config, platform))
    if scope is None or prune_requested:
        unused_private, unused_mason, manual_mason = renorm_maintenance.prune_plan(
            deps, usage, usage & set(deps.mason), config, selected=selected)
        unused_private = [name for name in unused_private
                          if name not in removed_dependencies]
        unused_mason = [name for name in unused_mason
                        if name not in removed_dependencies]
    removed_private = set(getattr(options, "removed_private_dependencies", ()) or ())
    removed_mason = set(getattr(options, "removed_mason_dependencies", ()) or ())
    if removed_dependencies:
        if removed_private:
            print("Remove obsolete Private dependencies: " + ", ".join(sorted(removed_private)))
        if removed_mason:
            print("Remove obsolete Private Mason dependencies: " + ", ".join(sorted(removed_mason)))
        retained = sorted(removed_dependencies - removed_private - removed_mason)
        if retained:
            print("Clean obsolete dependency references and records: " + ", ".join(retained))
        removed_overrides = sorted(set(getattr(options, "removed_overrides", ()) or ()))
        if removed_overrides:
            print("Remove obsolete provider overrides: " + ", ".join(removed_overrides))
    if getattr(options, "prune_unused_private", False) and not (options.update or options.local):
        options.prune_private = unused_private
        options.prune_mason = unused_mason
        if unused_private:
            print("Remove unrecorded private tools: " + ", ".join(unused_private))
        if unused_mason:
            print("Remove unrecorded managed Mason packages: " + ", ".join(unused_mason))
    else:
        if unused_private:
            print("Retained unrecorded private tools: " + ", ".join(unused_private)
                  + " (renorm manage install --prune-unused-private or renorm manage clean removes them)")
        if unused_mason:
            print("Retained unrecorded managed Mason packages: " + ", ".join(unused_mason)
                  + " (renorm manage clean removes them)")
    if manual_mason:
        print("Keep manually installed Mason packages: " + ", ".join(manual_mason))

    # Expose the provider decisions of this real plan so the Manager can show
    # the same target instead of predicting it with a parallel rule.
    options.plan_actions = {name: method for name, (method, _package) in actions.items()}
    options.plan_selected = {name: deps.encode(path) for name, path in selected.items()
                             if path is not None}
    options.plan_paths = dict(options.plan_selected)
    for name, (method, _package) in actions.items():
        if method == "private" and name in deps.releases:
            options.plan_paths[name] = f"tools/{name}/{deps.release_entry(name)}"
        elif method in ("shared", "shared-refresh"):
            options.plan_paths[name] = str(ENTRY.parent / name)
    for name in options.mason_selection:
        selected_path = selected.get(name)
        if selected_path is not None and Path(selected_path).is_absolute():
            continue
        if scope is None or name in scope:
            executable = deps.mason[name]["executable"]
            options.plan_paths[name] = f"mason/bin/{executable}"

    if actions:
        print("Install size: unknown for release and Mason additions"
              if any(method in ("private", "mason") for method, _ in actions.values())
              else "Install size: see the plan above")
    if getattr(options, "manager_apply", False):
        identities = {}
        for name, path in options.plan_paths.items():
            path = RUNTIME_DATA / path
            if path.is_file() and name not in actions:
                identities[name] = renorm_deps.signature(path)
        options.plan_execution = {
            "scope": sorted(scope) if scope is not None else None,
            "actions": {name: [method, package] for name, (method, package) in actions.items()},
            "identities": identities,
            "mason_previous": prior_mason, "mason_selection": options.mason_selection,
            "mason_repairs": sorted(mason_repairs),
            "prune_private": getattr(options, "prune_private", []),
            "prune_mason": getattr(options, "prune_mason", []),
            "prune_identity": prune_identities(deps, options),
            "policy": {"overrides": saved_overrides},
            "pins": review_pins(deps, actions),
            "selection": saved,
            "repair": runtime_repairs(
                scope, removed_mason_names(getattr(options, "prune_mason", ()), installation)),
            "lock": lock_hash(options.mason_selection),
            "previous_lock": (RUNTIME_DATA / ".locks").read_text()
                              if (RUNTIME_DATA / ".locks").is_file()
                              and not (RUNTIME_DATA / ".locks").is_symlink() else None,
        }
        reviewed = getattr(options, "reviewed_signature", None)
        if reviewed is not None and renorm_maintenance._install_signature(options) != reviewed:
            raise renorm_manager.PlanChanged("The install plan changed; review it again.")
    if scope is not None:
        selected.update({name: RUNTIME_DATA / value
                         for name, value in (saved.get("selected") or {}).items()
                         if name not in scope and name not in excluded_names
                         and value is not None})
    repair_names = list(getattr(options, "repair", None) or ())
    if repair_names:
        for name in repair_names:
            state = renorm_private.health(sys.modules[__name__], name)
            if state["status"] == renorm_private.PENDING:
                raise RuntimeError(
                    f"{name}: installation cannot be verified right now; recheck later")
            if state["status"] in (renorm_private.RESIDUAL,
                                   renorm_private.OWNERSHIP_UNKNOWN):
                raise RuntimeError(
                    f"{name}: unrecorded files are preserved; review or clean them explicitly")
            if state["status"] == renorm_private.HEALTHY and getattr(options, "update", False):
                raise RuntimeError(f"{name}: the package is already installed")
    if options.dry_run:
        return deps, selected, actions, {"overrides": saved_overrides}
    if blockers:
        raise RuntimeError("Dependencies need attention: " + "; ".join(blockers))
    explicit = bool(getattr(options, "yes", False) or getattr(options, "dep", None)
                    or getattr(options, "dependency_mode", None)
                    or getattr(options, "preset", None) or getattr(options, "feature", None)
                    or getattr(options, "language", None) or getattr(options, "component", None)
                    or getattr(options, "repair", None))
    if not options.update and actions and not sys.stdin.isatty() and not explicit:
        raise RuntimeError("Specify a preset or per-dependency policy for unattended installation")
    if not options.local and not options.update and sys.stdin.isatty() and not getattr(options, "yes", False):
        if input("Apply the dependency installation plan? [y/N] ").strip().lower() not in ("y", "yes"):
            raise RuntimeError("Installation cancelled")
    if getattr(options, "manager_progress", False) and actions:
        print(renorm_manager.APPLY_INSTALLING, flush=True)
    for package, library in deps.libraries.items():
        if package in actions:
            import ctypes
            ctypes.CDLL(library)
            selected.pop(package, None)
    return deps, selected, actions, {"overrides": saved_overrides}

def prune_identities(deps, options):
    result = {}
    for name in getattr(options, "prune_private", []):
        directory = RUNTIME_DATA / "tools" / name
        result[name] = {str(path): renorm_deps.identity(path)
                        for path in (directory, *renorm_deps.path_list(directory))}
    if getattr(options, "prune_mason", []):
        receipts = deps.mason_receipts()
        for name in options.prune_mason:
            item = receipts[name]
            result[name] = {"receipt": item["receipt_sha256"],
                            "identity": renorm_deps.identity(Path(item["path"]))}
    return result


def review_pins(deps, actions):
    result = {}
    mason_pins = None
    for name, (method, package) in actions.items():
        if method == "private":
            result[name] = deps.releases.get(name, {})
        elif method == "mason":
            if mason_pins is None:
                files = (ROOT / "deps/mason.txt", ROOT / "deps/mason-optional.txt")
                mason_pins = dict(line.split("@", 1) for file in files if file.is_file()
                                  for line in file.read_text().splitlines() if "@" in line)
            result[name] = mason_pins.get(name)
    return result


def dependency_backend(deps, name, package, release, mode):
    """Choose a Private installation or a manual Shared instruction.

    An existing Shared installation is selected by the resolver before this
    function is called. RenormTerm never provisions Shared software.
    """
    if mode == "manual":
        return "manual"
    if mode == "private":
        return "private" if release else "manual"
    if mode == "shared":
        return "manual"
    raise RuntimeError(f"Unknown dependency policy: {mode}")


def mason_executable_ready(path):
    """An owned Mason executable is ready only when present and executable."""
    return path.is_file() and os.access(path, os.X_OK)


def removed_mason_names(pruned, installation):
    names = set(pruned)
    if installation and installation["backend"] == "Mason":
        names.add(installation["name"])
    return names


def runtime_repairs(scope, removed_mason=()):
    lua = ((scope is None or "lua-language-server" in scope)
           and "lua-language-server" not in removed_mason
           and needs_lua_launcher_repair(RUNTIME_DATA))
    native_digest = None
    if host.DARWIN and (scope is None or "nvim" in scope):
        source = hashlib.sha256((ROOT / "bin/renorm_macos.swift").read_bytes()).hexdigest()
        stamp = RUNTIME_DATA / "native/.source"
        if (not os.access(RUNTIME_DATA / "native/renorm-macos", os.X_OK)
                or not stamp.is_file() or stamp.read_text() != source):
            native_digest = source
    return {"lua_launcher": lua, "native_source": native_digest}


def binding_changes(deps, selected, previous=None):
    """Return names whose provider target, wrapper or alias binding changed."""
    if previous is None:
        if not hasattr(deps, "saved"):
            return set()
        previous = deps.saved().get("selected") or {}
    previous = dict(previous)
    after = {name: deps.encode(path) for name, path in selected.items()
             if path is not None}
    changed = set()
    for name in sorted(set(previous) | set(after)):
        before, now = previous.get(name), after.get(name)
        if before != now:
            changed.add(name)
            continue
        if not now:
            continue
        if name in deps.mason:
            aliases = renorm_deps.mason_wrapper_aliases(
                deps, {name: now}, deps.app.RUNTIME_DATA)
            if not all(renorm_deps.command_matches(deps.app.RUNTIME_DATA, alias, target)
                       for alias, target in aliases.items()):
                changed.add(name)
        elif not renorm_deps.command_matches(deps.app.RUNTIME_DATA, name, now):
            changed.add(name)
    return changed


def setup_runtime(deps, selected, actions, local, archives=None, rollback=None,
                  mason_selection=None, mason_update_only=False, drop=(), refresh=(),
                  prune_mason=(), scope=None, prior_mason=None, mason_repairs=(),
                  removed_mason=(), prepare=False, retired=()):
    drop = set(drop)
    prune_mason = set(prune_mason)
    retired = set(retired)
    if mason_selection is None:
        mason_selection = sorted(
            name for name, record in renorm_private.load(
                sys.modules[__name__])["installations"].items()
            if record.get("backend") == renorm_private.BACKEND_MASON)
    mason_selection = [name for name in mason_selection
                       if name not in prune_mason and name not in retired]
    stamp = RUNTIME_DATA / ".locks"
    digest = lock_hash(mason_selection)
    scoped = scope is not None
    mason_work = {name for name, (method, _) in actions.items() if method == "mason"}
    if scoped:
        sync = False
        stamp_current = (not stamp.is_symlink() and stamp.is_file()
                         and stamp.read_text() == lock_hash(prior_mason))
    else:
        ready = all(mason_executable_ready(
            RUNTIME_DATA / "mason/bin" / deps.mason.get(name, {}).get("executable", ""))
            for name in mason_selection)
        sync = not local and (not stamp.is_file() or stamp.read_text() != digest
                              or (not mason_update_only and not ready))
        stamp_current = True
    choices = {name: deps.encode(path) for name, path in selected.items()
               if path is not None and name not in retired}
    clangd_command = choices.get("clangd")
    if not clangd_command and "clangd" in mason_selection:
        # Keep the private selection if its executable disappears from Mason's bin.
        clangd_command = "mason/bin/clangd"
    private = sorted({name for name, (method, _) in actions.items() if method == "private"} | set(refresh))
    saved = deps.saved()
    saved_selected = saved.get("selected", {}) if isinstance(saved.get("selected"), dict) else {}
    repairs = runtime_repairs(scope, removed_mason)
    repair, native_digest = repairs["lua_launcher"], repairs["native_source"]
    native_stale = native_digest is not None
    native_source = ROOT / "bin/renorm_macos.swift"
    wrapper_aliases = renorm_deps.mason_wrapper_aliases(
        deps, choices, RUNTIME_DATA, clangd_command)
    unchanged_candidates = saved.get("selected") == choices
    command_entries = renorm_deps.wrapper_entries(choices, wrapper_aliases)
    if scope is None:
        checked_commands = set(command_entries)
    else:
        checked_commands = (set(wrapper_aliases) | (set(choices) & set(scope))) & set(command_entries)
    commands_match = all(renorm_deps.command_matches(RUNTIME_DATA, name, command_entries[name])
                         for name in checked_commands)
    if clangd_command and (not scoped or "clangd" in scope):
        commands_match = commands_match and renorm_deps.command_matches(
            RUNTIME_DATA, "clangd", clangd_command)
    unchanged = unchanged_candidates and commands_match
    selection_unchanged = (sorted(prior_mason) == sorted(mason_selection) if scoped
                           else stamp.is_file() and stamp.read_text() == digest)
    if (selection_unchanged and not private and not drop and not prune_mason and not mason_work
            and not repair and not native_stale and unchanged and not sync):
        if not scoped or "nvim" in scope:
            editor_check(RUNTIME_DATA)
        return
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=".candidate-", dir=DATA))
    previous = temp / "previous"
    retain = False
    switched = False
    try:
        stage = temp / "runtime"
        stage.mkdir()
        if RUNTIME_DATA.is_dir():
            host.copy_runtime(RUNTIME_DATA, stage)
        repaired = False
        if not local and not mason_update_only and (not scoped or mason_repairs):
            packages = deps.mason_receipts()
            for name in sorted(mason_repairs) if scoped else mason_selection:
                info = deps.mason.get(name)
                if not info or not deps.mason_owned(name, packages):
                    continue
                package = stage / "mason/packages" / name
                executable = stage / "mason/bin" / info["executable"]
                if (package.is_dir() and not package.is_symlink()
                        and (scoped or not mason_executable_ready(executable))):
                    bin_dir = stage / "mason/bin"
                    if scoped:
                        for link in deps._mason_bin_links(bin_dir, package,
                                RUNTIME_DATA / "mason/packages" / name):
                            link.unlink()
                    shutil.rmtree(package)
                    if not scoped and bin_dir.is_dir():
                        for link in bin_dir.iterdir():
                            if link.is_symlink() and not link.exists():
                                link.unlink()
                    repaired = True
        for name in sorted(drop):
            path = stage / "tools" / name
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
        if prune_mason:
            deps.remove_mason_from_stage(stage, sorted(prune_mason))
        for name in private:
            path = stage / "tools" / name
            path.parent.mkdir(exist_ok=True)
            if path.exists():
                shutil.rmtree(path)
            archive = archives / deps.releases[name]["url"].rsplit("/", 1)[-1] if archives else None
            entry = deps.unpack(name, path, archive if archive and archive.is_file() else None)
            choices[name] = str(entry.relative_to(stage))
        aliases = renorm_deps.mason_wrapper_aliases(
            deps, choices, stage, clangd_command)
        affected_commands = None
        if scoped:
            affected_commands = scope | drop
            for name in scope & deps.mason.keys():
                info = deps.mason[name]
                affected_commands.update(info[key] for key in ("executable", "version_executable")
                                         if info.get(key))
        renorm_deps.write_selection(stage, choices, aliases=aliases,
                                    affected=affected_commands)
        if repaired and not scoped:
            sync = True
        if native_stale:
            native = stage / "native"
            native.mkdir(exist_ok=True)
            env = dict(os.environ, CLANG_MODULE_CACHE_PATH=str(temp / "clang-cache"))
            run("/usr/bin/swiftc", "-O", "-module-cache-path", temp / "swift-cache",
                native_source, "-o", native / "renorm-macos", env=env)
            (native / ".source").write_text(native_digest)
        if sync:
            install_lazy(stage)
        elif repair:
            repair_lua_launcher(stage)
        if scoped and mason_work:
            editor_check(stage, mason_names=mason_work)
        if not scoped or "nvim" in scope:
            if prepare and sync:
                editor_check(stage, sync=True, mason_update_only=mason_update_only,
                             reconcile=True, mason_selection=mason_selection)
            else:
                editor_check(stage, sync=sync, mason_update_only=mason_update_only,
                             mason_selection=mason_selection)
        if scoped:
            stage_env = editor_env(stage)
            for name in sorted(scope & set(mason_selection)):
                executable = stage / "mason/bin" / deps.mason[name]["executable"]
                if (not mason_executable_ready(executable)
                        or not deps._mason_probe(name, executable, env=stage_env, runtime=stage)[1]):
                    raise RuntimeError(f"Mason executable is not ready after Apply: {name}")
        # Mason installation may create the version companion after the first
        # selection write. Rewrite derived aliases and validate every staged
        # target against the completed runtime before the transaction commits.
        aliases = renorm_deps.mason_wrapper_aliases(
            deps, choices, stage, clangd_command)
        renorm_deps.write_selection(stage, choices, aliases=aliases,
                                    affected=affected_commands)
        command_entries = {name: target for name, target in choices.items()}
        command_entries.update(aliases)
        validate_names = set(choices) | set(aliases)
        if affected_commands is not None:
            validate_names &= set(affected_commands)
        for name in validate_names:
            target = command_entries[name]
            path = Path(target) if Path(target).is_absolute() else stage / target
            if not path.is_file() or not os.access(path, os.X_OK):
                raise RuntimeError(f"{name}: staged execution target is unavailable: {path}")
            if not renorm_deps.command_matches(stage, name, target):
                raise RuntimeError(f"{name}: staged command wrapper does not match its execution target")
        relocate_links(stage)
        if not scoped or stamp_current and not local and not selection_unchanged:
            (stage / ".locks").write_text(digest)
        if prepare:
            retain = True
            return temp
        switch_runtime(temp)
        switched = True
        if rollback is not None:
            rollback.callback(restore_runtime, temp)
            retain = True
            return temp
    finally:
        if not retain:
            if not previous.is_dir() or switched:
                shutil.rmtree(temp)
            else:
                print(f"Previous RenormTerm runtime retained for recovery: {previous}", file=sys.stderr)


def switch_runtime(temp):
    previous = temp / "previous"
    if RUNTIME_DATA.exists():
        RUNTIME_DATA.rename(previous)
    try:
        (temp / "runtime").rename(RUNTIME_DATA)
    except OSError:
        if previous.exists():
            previous.rename(RUNTIME_DATA)
        raise


def restore_runtime(temp):
    previous = temp / "previous"
    RUNTIME_DATA.rename(temp / "runtime")
    if previous.is_dir():
        try:
            previous.rename(RUNTIME_DATA)
        except OSError:
            print(f"Previous RenormTerm runtime retained for recovery: {previous}", file=sys.stderr)
            raise
    shutil.rmtree(temp)


def replace_file(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".renorm-file-", delete=False) as staged:
        temporary = Path(staged.name)
        try:
            staged.write(data)
            os.fchmod(staged.fileno(), mode)
            staged.flush()
            os.fsync(staged.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def restore_file(path, data, mode=0o600):
    if data is None:
        path.unlink(missing_ok=True)
    else:
        replace_file(path, data, mode)


def install_token_write(path, data):
    replace_file(path, (json.dumps(data, indent=2) + "\n").encode(), 0o600)


def shell_hook_records(current):
    """Normalize unified hook ownership, including legacy Bash hook records."""
    records, seen = [], set()
    raw = (current or {}).get("shell_hooks")
    if isinstance(raw, list):
        for item in raw:
            if (not isinstance(item, dict) or not isinstance(item.get("path"), str)
                    or not os.path.isabs(item["path"])
                    or item.get("shell") not in SHELL_HOOK_NAMES):
                continue
            path = item["path"]
            if path in seen:
                continue
            seen.add(path)
            records.append({
                "path": path, "shell": item["shell"],
                "separator": bool(item.get("separator")),
                "created": bool(item.get("created")),
            })
    legacy = (current or {}).get("bash_hook")
    if (isinstance(legacy, dict) and isinstance(legacy.get("path"), str)
            and os.path.isabs(legacy["path"]) and legacy["path"] not in seen):
        records.append({
            "path": legacy["path"], "shell": "bash",
            "separator": bool(legacy.get("separator")),
            "created": bool(legacy.get("created")),
        })
    return sorted(records, key=lambda item: (item["path"], item["shell"]))


def _valid_shell_hook_path(path, shell, home):
    path = Path(path)
    if not path.is_absolute():
        return False
    home = Path(home)
    if shell == "bash":
        expected = {(home / name).resolve() for name in SHELL_HOOK_NAMES["bash"]}
        return path in expected
    if shell == "zsh":
        zdotdir = os.environ.get("ZDOTDIR")
        base = Path(zdotdir) if zdotdir and Path(zdotdir).is_absolute() else home
        expected = {(base / ".zshrc").resolve(), (home / ".zshrc").resolve()}
        return path in expected or path.name == ".zshrc"
    return False


def _shell_hook_key(path, home=None):
    names = {
        ".bashrc": "shell_bashrc", ".bash_profile": "shell_bash_profile",
        ".bash_login": "shell_bash_login", ".profile": "shell_profile",
        ".zshrc": "shell_zshrc",
    }
    key = names.get(Path(path).name)
    if key or home is None:
        return key
    for name, candidate in names.items():
        if (Path(home) / name).resolve() == Path(path).resolve():
            return candidate
    return None


def _shell_hook_targets(home):
    home = Path(home)
    default = Path(default_shell()).name
    bash_raw = home / ".bashrc"
    zdotdir = os.environ.get("ZDOTDIR")
    zsh_home = Path(zdotdir) if zdotdir and Path(zdotdir).is_absolute() else home
    zsh_raw = zsh_home / ".zshrc"
    bash_active = bash_raw.exists() or default == "bash"
    zsh_active = zsh_raw.exists() or default == "zsh"
    targets = []
    if bash_active:
        targets.append(("bash", bash_raw.resolve(), _shell_hook_key(bash_raw), True))
        login = None
        for name in (".bash_profile", ".bash_login", ".profile"):
            raw = home / name
            if raw.exists():
                login = (raw.resolve(), _shell_hook_key(raw))
                break
        if login is None:
            login = ((home / ".profile").resolve(), "shell_profile")
        if login is not None:
            targets.append(("bash", login[0], login[1], True))
    if zsh_active:
        targets.append(("zsh", zsh_raw.resolve(), _shell_hook_key(zsh_raw), True))
    return targets


def _inspect_shell_hook(data, shell):
    blocks = SHELL_HOOK_BLOCKS[shell]
    for block in blocks:
        if data.count(block) > 1:
            return "conflict", None
    if data.count(SHELL_HOOK_MARKER) > 1:
        return "conflict", None
    matches = [block for block in blocks if data.count(block) == 1]
    if matches:
        return ("exact", matches[0]) if data.count(SHELL_HOOK_MARKER) == 1 else ("conflict", None)
    if SHELL_HOOK_MARKER in data:
        return "modified", None
    return "absent", None


def shell_hook_plan(app=None, current=None):
    """Return file changes and the unified ownership records for all target hooks."""
    home = Path(getattr(app, "HOME", HOME))
    existing = shell_hook_records(current or {})
    owned = {(item["shell"], item["path"]): item for item in existing}
    targets = _shell_hook_targets(home)
    seen = {(shell, str(path)) for shell, path, _key, _active in targets}
    for item in existing:
        path = Path(item["path"])
        if not _valid_shell_hook_path(path, item["shell"], home):
            continue
        key = (item["shell"], str(path))
        if key not in seen:
            targets.append((item["shell"], path, _shell_hook_key(path, home), False))
            seen.add(key)
    plans, records = [], []
    for shell, path, key, active in targets:
        if key is None:
            continue
        existed = path.exists()
        if existed:
            if not path.is_file() or path.is_symlink():
                raise RuntimeError(f"Unsafe shell startup file: {path}")
            data = path.read_bytes()
            mode = path.stat().st_mode & 0o777
        else:
            data, mode = b"", 0o600
        state, block = _inspect_shell_hook(data, shell)
        record = owned.get((shell, str(path)))
        desired = SHELL_HOOK_BLOCKS[shell][0]
        if state == "exact":
            if record is None:
                # A hook not recorded as installer-owned is protected as user content.
                continue
            after = data
            if block != desired:
                after = data.replace(block, desired, 1)
            records.append({
                "path": str(path), "shell": shell,
                "separator": record["separator"], "created": record["created"],
            })
            if after != data:
                plans.append({
                    "path": path, "key": key, "shell": shell,
                    "before": data, "after": after, "mode": mode,
                })
            continue
        if state in ("conflict", "modified"):
            continue
        if not active:
            continue
        separator = bool(data and not data.endswith(b"\n"))
        after = data + (b"\n" if separator else b"") + desired
        new_record = {
            "path": str(path), "shell": shell,
            "separator": separator, "created": not existed,
        }
        records.append(new_record)
        plans.append({
            "path": path, "key": key, "shell": shell,
            "before": data if existed else None, "after": after,
            "mode": mode, "record": new_record,
        })
    records.sort(key=lambda item: (item["path"], item["shell"]))
    return plans, records


def install_shell_hooks(rollback, current=None):
    plans, records = shell_hook_plan(sys.modules[__name__], current)
    for entry in plans:
        path, before, after, mode = entry["path"], entry["before"], entry["after"], entry["mode"]
        replace_file(path, after, mode)
        if before is None:
            rollback.callback(path.unlink)
        else:
            rollback.callback(replace_file, path, before, mode)
    return records


def _shell_hook_removal(record, home):
    if not isinstance(record, dict):
        return None, None
    shell = record.get("shell") or "bash"
    raw_path = record.get("path")
    if shell not in SHELL_HOOK_BLOCKS or not isinstance(raw_path, str):
        return None, None
    path = Path(raw_path)
    action = {"path": raw_path, "shell": shell, "action": "keep", "reason": ""}
    if not path.is_absolute():
        action["reason"] = "unsafe or unrecognized startup path"
        return action, None
    if path.is_symlink():
        action["reason"] = "startup file was replaced with a symlink"
        return action, None
    if not _valid_shell_hook_path(path, shell, home):
        action["reason"] = "unsafe or unrecognized startup path"
        return action, None
    if not path.is_file():
        action["reason"] = "startup file is missing"
        return action, None
    try:
        data = path.read_bytes()
    except OSError:
        action["reason"] = "startup file is not readable"
        return action, None
    state, block = _inspect_shell_hook(data, shell)
    if state != "exact" or block is None:
        action["reason"] = ("hook was modified or duplicated"
                            if state in ("modified", "conflict") else "hook is no longer present")
        return action, None
    start = data.find(block)
    if start < 0 or (start and data[start - 1:start] != b"\n"):
        action["reason"] = "hook is not a standalone block"
        return action, None
    end = start + len(block)
    if (record.get("separator") and end == len(data) and start
            and not data[:start - 1].endswith(b"\n")):
        start -= 1
    action.update(path=str(path), action="remove", reason="unchanged installer hook")
    return action, (path, record, data, start, end)


def shell_hook_removal_plan(records):
    home = Path(HOME)
    actions = []
    for record in records or ():
        action, _details = _shell_hook_removal(record, home)
        if action is not None:
            actions.append(action)
    return actions


def remove_shell_hooks(records, dry_run=False):
    home = Path(HOME)
    for record in records or ():
        action, details = _shell_hook_removal(record, home)
        if action is None or action["action"] != "remove":
            continue
        path, record, data, start, end = details
        print(f"Remove RenormTerm {action['shell'].title()} hook from {path}")
        if not dry_run:
            remaining = data[:start] + data[end:]
            if not remaining and record.get("created"):
                path.unlink()
            else:
                replace_file(path, remaining, path.stat().st_mode & 0o777)


def replace_deployment_link(path, target):
    if target is None:
        path.unlink()
    elif path.is_symlink():
        with tempfile.TemporaryDirectory(prefix=".renorm-link-", dir=path.parent) as tmp:
            replacement = Path(tmp) / path.name
            replacement.symlink_to(target)
            os.replace(replacement, path)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)


def feature_message(identifier):
    catalog = renorm_config.Catalog(ROOT)
    config = renorm_config.load(sys.modules[__name__], catalog) or catalog.default_config()
    if config.get("features", {}).get(identifier) is not True:
        return f"{identifier} is off. Enable it in RenormTerm Manager."
    status = renorm_validation.load_status(
        sys.modules[__name__], context=os.environ.get("RENORM_VALIDATION_CONTEXT"))
    if status is None:
        return (f"{identifier} dependencies have not been checked; reopen a workspace "
                "or recheck in Manager.")
    feature = catalog.features.get(identifier) or {}
    for tool in feature.get("tools", []):
        result = (status.get("tools") or {}).get(tool) or {}
        reason = (status.get("reasons") or {}).get(tool)
        if not reason and result.get("ok") is not True:
            reason = result.get("error") or "unavailable"
        if reason:
            alternative = result.get("alternative") or {}
            if (alternative.get("ok") and not alternative.get("unverified")
                    and alternative.get("source") != result.get("provider")):
                reason += (f"; {str(alternative['source']).title()} is compatible "
                           "— switch it in Manager")
            return (f"{identifier} is unavailable: {reason}. "
                    "Install or activate it in Packages.")
    return f"{identifier} is unavailable. Install or activate it in Packages."


def feature_enabled(identifier):
    catalog = renorm_config.Catalog(ROOT)
    config = renorm_config.load(sys.modules[__name__], catalog)
    if config is None:
        return True
    if config.get("features", {}).get(identifier) is not True:
        return False
    status = renorm_validation.load_status(
        sys.modules[__name__], context=os.environ.get("RENORM_VALIDATION_CONTEXT"))
    if (config.get("version") or 0) >= 2 and status is None:
        return False
    if status is None:
        return True
    activation = status.get("activation") or {}
    if (activation.get("overrides") or {}) != (
            (config.get("dependencies") or {}).get("overrides") or {}):
        return False
    applied = (activation.get("features") or {}).get(identifier)
    configured = (config.get("features") or {}).get(identifier, True)
    if applied is None or bool(applied) != bool(configured):
        return False
    return status.get("features", {}).get(identifier) is True


def startup_validation(command=None, recheck=False):
    """Validate the configured providers and applied execution bindings."""
    return renorm_validation.validate_startup(
        sys.modules[__name__], command=command, recheck=recheck)


def pruned_selection(selected, drop):
    """Keep external selections when their unused private installation is removed."""
    result = dict(selected)
    for name in drop:
        value = result.get(name)
        if value is None or Path(value).is_absolute():
            continue
        result.pop(name, None)
    return result


def _private_install_changes(deps, runtime_root, actions):
    installs = {}
    for name, (method, _package) in (actions or {}).items():
        if method == "private" and name in deps.releases:
            root = Path(runtime_root) / "tools" / name
            candidate = root / deps.release_entry(name)
            try:
                version, _error = deps.check(name, candidate if candidate.exists() else root)
                version = str(version) if version and version != "unavailable" else "unknown"
            except (OSError, RuntimeError, sp.SubprocessError):
                version = "unknown"
            installs[name] = (renorm_private.BACKEND_RELEASE, version)
        elif method == "mason":
            root = Path(runtime_root) / "mason/packages" / name
            version = "unknown"
            try:
                data = json.loads((root / "mason-receipt.json").read_text())
                source = data.get("source")
                identifier = source.get("id") if isinstance(source, dict) else None
                if isinstance(identifier, str) and "@" in identifier:
                    version = identifier.rsplit("@", 1)[1]
            except (OSError, ValueError, TypeError):
                pass
            installs[name] = (renorm_private.BACKEND_MASON, version)
    return installs


def install(options, refresh=(), drop=(), prune_mason=None):
    app = sys.modules[__name__]
    if renorm_config.legacy_evidence(app):
        raise RuntimeError(renorm_config.legacy_error())
    renorm_deps.require_current_schema(app)
    if any(path.is_symlink() for path in (CONFIG, DATA, CACHE, STATE, RUNTIME_DATA)):
        raise RuntimeError("An XDG RenormTerm directory is itself a symlink")
    if MANIFEST.is_symlink():
        raise RuntimeError(f"Unsafe manifest path: {MANIFEST}")
    current = manifest()
    deployment = renorm_deployment.inspect(sys.modules[__name__], current)
    renorm_deployment.check_install(sys.modules[__name__], current, deployment)
    source = renorm_deployment.revision_info(
        sys.modules[__name__], deployment, strict=not options.dry_run, display=False)
    if deployment["artifact"] and not options.dry_run:
        renorm_deployment.verify_tree(ROOT, deployment["artifact"])
    targets = getattr(options, "managed_targets", None) or paths()
    known = current.get("links", {})
    review = getattr(options, "manager_apply", False)
    if review:
        for filename in ("dependencies.json", ".locks"):
            if (RUNTIME_DATA / filename).is_symlink():
                raise RuntimeError(f"Unsafe runtime state file: {RUNTIME_DATA / filename}")
    if review:
        options.plan_deployment = {
            "manifest": current, "links": {}, "root": deployment["root"],
            "artifact_id": deployment["artifact_id"], "revision": source["revision"],
        }
    for path, target in targets.items():
        if (path.exists() or path.is_symlink()) and not owned_link(path, known):
            raise RuntimeError(f"Conflicting unowned path: {path}")
        previous = str(path.readlink()) if path.is_symlink() else None
        if review:
            options.plan_deployment["links"][str(path)] = [previous, str(target)]
        if not review or previous != str(target):
            print(f"{path} -> {target}")
    application = sys.modules[__name__]
    managed = deployment["owner"] == "renormterm"
    before_config = renorm_config.snapshot(application) if managed else None
    if managed and not options.dry_run and os.path.lexists(renorm_maintenance._clean_journal(application)):
        raise RuntimeError("Recover the interrupted cleanup before installing")
    plan = dependency_plan(options, refresh)
    if options.dry_run:
        return
    deps, selected, actions, policy = plan
    changed_bindings = binding_changes(deps, selected) if deps is not None else set()
    if deps is not None and hasattr(deps, "saved"):
        if ((current or RUNTIME_DATA.exists())
                and (actions or changed_bindings or refresh)):
            running = renorm_maintenance.activity(sys.modules[__name__])
            if renorm_maintenance._active(running):
                raise RuntimeError("Close running RenormTerm work before changing dependency "
                                   "execution targets: "
                                   + renorm_maintenance._activity_message(running))
    info = {
        "root": deployment["root"], "revision": source["revision"],
        "application_owner": deployment["owner"],
        "index_version": renorm_managed.INDEX_VERSION,
        "links": {str(path): str(target) for path, target in targets.items()},
    }
    if deployment["artifact"]:
        info["artifact_id"] = deployment["artifact_id"]
    if managed:
        # A runtime-only reinstallation can otherwise leave identical manifest bytes.
        info["activation"] = uuid.uuid4().hex
    deps, selected, actions, policy = plan
    scope = getattr(options, "scope", None)
    changed_bindings = binding_changes(deps, selected)
    mason_work = {name for name, (method, _) in actions.items() if method == "mason"}
    drop = set(drop) | set(getattr(options, "prune_private", []) or [])
    prune_mason = set(prune_mason or ()) | set(getattr(options, "prune_mason", []) or [])
    removed_mason = (removed_mason_names(
        prune_mason, getattr(options, "installation_to_remove", None))
        | set(getattr(options, "removed_mason", ()) or ()))
    selected = pruned_selection(selected, drop)
    with ExitStack() as locks, RollbackStack() as rollback:
        token = getattr(options, "install_token", None)
        token_path = token_data = None
        if token:
            token_path = Path(token["path"])
            if token_path.parent.is_symlink() or token_path.is_symlink():
                raise RuntimeError(f"Unsafe package transaction token: {token_path}")
            token_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            previous_token = (token_path.read_bytes()
                              if token_path.exists() else None)
            if previous_token != token.get("previous"):
                raise RuntimeError("Package transaction token changed; reload before applying")
            token_data = {"version": 1, "state": "installing",
                          "base": token.get("base"), "target": token.get("target"),
                          "txid": token.get("txid"), "manifest": None}
            install_token_write(token_path, token_data)
            # The token is rollback evidence, not disposable state.  On a
            # fully successful rollback it is removed; if any earlier
            # rollback step failed it is marked and preserved so the
            # maintenance layer stops instead of deleting the journal.
            def settle_token(path=token_path, previous=previous_token):
                if rollback.failed:
                    token_data["state"] = "rollback-failed"
                    install_token_write(path, token_data)
                else:
                    restore_file(path, previous)
            rollback.callback(settle_token)
        runtime_scope = ({"scope": scope, "prior_mason": options.prior_mason,
                          "mason_repairs": options.mason_repairs,
                          "removed_mason": removed_mason} if scope is not None else {})
        if getattr(options, "manager_progress", False):
            print(renorm_manager.APPLY_STAGING, flush=True)
        temp = (None if getattr(options, "config_only", False) else setup_runtime(
            deps, selected, actions, options.local, options.archives, rollback,
            mason_selection=getattr(options, "mason_selection", None),
            mason_update_only=bool(getattr(options, "update", False)),
            drop=drop, refresh=refresh, prune_mason=prune_mason,
            **({"prepare": True} if managed else {}), **runtime_scope))
        records_before = None
        records_changed = False
        records_bytes = None
        if deps is not None and not getattr(options, "config_only", False):
            records_before = renorm_private.snapshot(application)
            current_records = renorm_private.load(application)
            stage_root = ((temp / "runtime") if temp is not None and (temp / "runtime").is_dir()
                          else RUNTIME_DATA)
            installation_removed = getattr(options, "installation_to_remove", None)
            record_removed = (set(drop)
                              | set(getattr(options, "removed_private_names", ()) or ())
                              | set(getattr(options, "removed_private_dependencies", ()) or ())
                              | set(getattr(options, "removed_mason_dependencies", ()) or ())
                              | set(getattr(options, "removed_mason", ()) or ())
                              | set(removed_mason))
            if installation_removed:
                record_removed.add(installation_removed["name"])
            installs = _private_install_changes(deps, stage_root, actions)
            updated_records = renorm_private.records_with_changes(
                application, current_records, stage_root,
                installs=installs, removed=record_removed)
            records_changed = updated_records != current_records
            if records_changed:
                records_bytes = renorm_private.serialize(updated_records).encode()
        config_data = getattr(options, "config_data", None)
        files, runtime = {}, None
        if managed:
            if temp is not None:
                def discard_candidate():
                    if not renorm_managed.pending(application) and temp.exists():
                        shutil.rmtree(temp)
                rollback.callback(discard_candidate)
            locks.enter_context(renorm_config.locked(application, create=config_data is not None, write=True))
            if (renorm_config.snapshot(application) != before_config
                    or getattr(options, "expected_config", before_config) != before_config):
                raise RuntimeError("Configuration changed in another session; reload before applying")
        if config_data is not None:
            if not managed and hasattr(options, "expected_config"):
                if renorm_config.snapshot(application) != options.expected_config:
                    raise RuntimeError("Configuration changed in another session; reload before applying")
            previous_config = before_config if managed else renorm_config.snapshot(application)
            try:
                previous_data = json.loads(previous_config) if previous_config else None
            except ValueError:
                previous_data = None
            if managed:
                contents = (json.dumps(config_data, indent=2) + "\n").encode()
                if contents != previous_config:
                    files["config"] = renorm_managed.activation_file(application, "config", contents)
            else:
                renorm_config.save(application, config_data)
                rollback.callback(renorm_config.restore, application, previous_config)
            if (previous_data is None
                    or previous_data.get("features") != config_data.get("features")
                    or previous_data.get("languages") != config_data.get("languages")):
                print("Feature and language component changes apply to newly opened workspaces.")
        if managed:
            old_receipt = renorm_managed.dependency_receipt(application)
            if records_changed:
                files["private"] = renorm_managed.activation_file(
                    application, "private", records_bytes)
            if temp is not None:
                runtime = renorm_managed.runtime_evidence(
                    application, temp, (old_receipt, old_receipt))
        elif records_changed:
            rollback.callback(renorm_private.restore, application, records_before)
            renorm_private.save(application, json.loads(records_bytes.decode()))
        hook_records = shell_hook_records(current)
        if (not getattr(options, "config_only", False)
                and scope is None and not options.pilot):
            if managed:
                planned, hook_records = shell_hook_plan(application, current)
                for entry in planned:
                    files[entry["key"]] = renorm_managed.activation_file(
                        application, entry["key"], entry["after"], entry["mode"],
                        expected_path=entry["path"], expected_data=entry["before"])
            else:
                hook_records = install_shell_hooks(rollback, current)
        if hook_records:
            info["shell_hooks"] = hook_records
        manifest_data = (json.dumps(info, indent=2) + "\n").encode()
        if token_data:
            token_data["manifest"] = hashlib.sha256(manifest_data).hexdigest()
            install_token_write(token_path, token_data)
        renorm_managed.activate(application, current, targets, manifest_data, rollback,
                                managed=managed, runtime=runtime, files=files)
        if token_data:
            token_data["state"] = "committed"
            install_token_write(token_path, token_data)
        rollback.pop_all()
    if managed:
        renorm_managed.recover(application)
    elif temp is not None:
        try:
            shutil.rmtree(temp)
        except OSError as error:
            print(f"Deployment completed. Could not remove {temp}: {error}", file=sys.stderr)


def validation_failed(validation):
    return bool(validation and (validation.get("status") == "error"
                                or validation.get("core_errors")))


def doctor(full=False, recheck=False):
    app = sys.modules[__name__]
    try:
        validation = renorm_validation.validate_startup(app, recheck=recheck)
    except RuntimeError as error:
        validation = {"status": "error", "core_errors": [str(error)],
                      "unavailable": [], "tools": {}}
    deps = renorm_deps.Dependencies(app)
    with deps.observation():
        return _doctor(renorm_maintenance.Context(app, deps=deps), full, validation)


def _doctor(context, full, validation=None):
    env = editor_env()
    deployment = renorm_deployment.inspect(context.app)
    source = renorm_deployment.revision_info(context.app, deployment)
    print("Application:", deployment["root"])
    print("Application ownership:", deployment["owner"])
    print("Deployment:", "registered" if deployment["registered"] else "unregistered")
    print("Version:", source["version"])
    print("Source revision:", source["revision"] or "unrecorded")
    if deployment["artifact"]:
        print("Artifact:", deployment["artifact_id"], "|", source["provenance"],
              "|", "dirty" if source["dirty"] else "clean")
        if full:
            renorm_deployment.verify_tree(ROOT, deployment["artifact"])
            print("Artifact integrity: verified")
    deps = context.deps
    config, source = context.config, context.config_source
    required_names = context.required_names
    mason_names = sorted(context.required_mason)
    configured = {name: path for name, path in context.choices.items()
                  if name in required_names or name in deps.libraries}
    if not configured and manifest():
        configured = {name: deps.encode(Path(path)) for name in required_names
                      if (path := shutil.which(name, path=env["PATH"]))}
    selected = deps.scan(full=full, names=required_names,
                            policies={name: deps.configured_policy(config, name)
                                      for name in required_names})
    missing = set(required_names) - selected.keys() | {name for name, path in selected.items() if path is None}
    for name, path in configured.items():
        if name in selected and selected[name] is not None and deps.encode(selected[name]) != path:
            print(f"{name}: configured entry is invalid ({path}); reinstall to use the alternative")
            missing.add(name)
    print("Configuration:", renorm_config.config_path(sys.modules[__name__]),
          f"| preset {config.get('preset', 'custom')} | {source}")
    runtime = renorm_maintenance.python_status(context.app, config)
    if runtime.get("effective"):
        effective = runtime["effective"]
        print("Python runtime:", effective["path"], f"| {effective['version']}",
              f"| {effective['source']}", f"| backend {effective['backend']}")
    else:
        print("Python runtime: unavailable" + (f" | {runtime.get('error')}" if runtime.get("error") else ""))
        missing.add("Python runtime")
    if runtime.get("configured_error"):
        print("Maintenance Python fallback:", runtime["configured_error"])
    if runtime.get("environment"):
        print("RENORM_PYTHON override:", runtime["environment"])
    enabled = sorted(deps.catalog.enabled_features(config))
    print("Enabled features:", ", ".join(enabled) or "none")
    if validation is not None:
        print("Dependency validation:", validation.get("status", "unknown")
              + (" (cached probes reused)" if any(
                  item.get("cached") for item in validation.get("tools", {}).values()) else ""))
        for error in validation.get("core_errors") or ():
            print("Dependency validation error:", error)
        if validation.get("unavailable"):
            print("Unavailable features/components: " + ", ".join(validation["unavailable"]))
    for name in mason_names:
        decision = deps.resolve(name, config, recheck=full)
        if decision["target"] is None:
            print(f"{name}: {decision['error']}")
            missing.add(name)
            continue
        aliases = renorm_deps.mason_wrapper_aliases(
            deps, {name: deps.encode(decision["target"])}, RUNTIME_DATA)
        ok, applied, error = renorm_validation.binding_state(
            deps, name, decision["target"], aliases=aliases, primary=False)
        if not ok:
            print(f"{name}: {error}")
            missing.add(name)
            continue
        version = (decision.get("result") or {}).get("version", "unavailable")
        print(f"{name}: {applied} | {version} | {decision['provider']}")
    print("Dependency installation policy:", config.get("dependencies", {}))
    for transaction in deps.records["transactions"]:
        if transaction["result"] == "pending":
            print("Package transaction interrupted; ownership is unverified for: " + ", ".join(transaction["packages"]))
    for path, target in paths().items():
        print(f"{path}: {'ok' if path.is_symlink() and path.readlink() == target and path.exists() else 'not linked'}")
    if deps.records.get("brew"):
        print("Recorded Homebrew additions:", ", ".join(sorted(deps.records["brew"])))
    missing.update(host.diagnose_processes(env, manager, config=config, validation=validation))
    if host.DARWIN:
        print("Python:", sys.executable)
    print(f"TERM: {os.environ.get('TERM', 'unset')}")
    selection = deps.mason_selection()
    stamp = RUNTIME_DATA / ".locks"
    print("Runtime lock:", "matches application"
          if stamp.is_file() and stamp.read_text() == lock_hash(selection)
          else "differs from application")
    expected_private = {name for name in mason_names
                        if deps.resolve(name, config)["provider"] == "private"}
    mason_expected = bool(selection) if selection is not None else bool(mason_names)
    if selection is not None:
        stale = sorted(set(selection) - set(mason_names))
        absent = sorted(expected_private - set(selection))
        if stale:
            print("Mason selection includes disabled tools: " + ", ".join(stale))
        if absent:
            print("Mason selection is missing required private tools: " + ", ".join(absent))
            missing.update(absent)
    print("Registered source revision:",
          (manifest().get("revision") or "unrecorded") if deployment["registered"] else "unrecorded")
    for name in ("lazy", "site") + (("mason",) if mason_expected else ()):
        path = RUNTIME_DATA / name
        print(f"{name}: {path} | private | {'present' if path.is_dir() else 'missing'}")
        if not path.is_dir():
            missing.add(name)
    if not mason_expected:
        print("mason: not selected")
    popup = ROOT / "config/zellij/popup/renorm-popup.wasm"
    print(f"Zellij popup: {popup} | bundled | {'present' if popup.is_file() else 'missing'}")
    if not popup.is_file():
        missing.add("popup")
    if host.DARWIN and not os.access(RUNTIME_DATA / "native/renorm-macos", os.X_OK):
        print("macOS preview and Trash helper: missing")
        missing.add("macOS helper")
    try:
        report = renorm_maintenance._status_with_duplicates(context, include_python=False)
    except (OSError, RuntimeError) as error:
        print("Dependency inventory: unavailable: " + str(error))
    else:
        for duplicate in report["duplicates"]:
            sources = ", ".join(f"{entry['source']} {entry['path']}"
                                for entry in duplicate["candidates"])
            print(f"Dependency coexistence: {duplicate['name']} has multiple copies ({sources})")
        if report["unused_private"]:
            print("Unused private tools: " + ", ".join(
                item["name"] for item in report["unused_private"])
                + " (renorm manage clean)")
        if report["mason"]["managed_unused"]:
            print("Unused managed Mason packages: " + ", ".join(
                item["name"] for item in report["mason"]["managed_unused"]) + " (renorm manage clean)")
        if report["mason"]["manual"]:
            print("Manual Mason packages retained: " + ", ".join(
                item["name"] for item in report["mason"]["manual"]))
    refresh_private = sorted(
        name for name in context.deps.release_refresh_names(context.choices)
        if name in context.required_names)
    if refresh_private:
        print("Private releases needing refresh: " + ", ".join(refresh_private))
    if full:
        editor_check(RUNTIME_DATA)
    tools = set(deps.catalog.tool_names())
    strict = set(deps.catalog.core) | set(deps.libraries)
    failing = {name for name in missing if name not in tools or name in strict}
    return int(bool(failing) or validation_failed(validation))


def clean(dry_run, select=()):
    app = sys.modules[__name__]
    if not renorm_deployment.inspect(app)["registered"]:
        if not manifest() and not select and os.path.lexists(renorm_maintenance._clean_journal(app)):
            pending = renorm_maintenance._recover_clean(app, dry=dry_run)
            if dry_run:
                for path, _mode in pending:
                    print(f"Interrupted cleanup: {path}")
            return
        raise RuntimeError("No deployment for this application is registered")
    return renorm_maintenance.clean(app, dry_run, select)


def uninstall(dry_run, keep_config=False, yes=False):
    return renorm_maintenance.uninstall(
        sys.modules[__name__], dry_run, keep_config=keep_config, yes=yes)

def dependency_override(value):
    name, separator, mode = value.partition("=")
    if not name or not separator or mode not in ("shared", "private"):
        raise argparse.ArgumentTypeError("expected NAME=shared|private")
    return name, mode


def state_toggle(value):
    name, separator, state = value.partition("=")
    if not name or not separator or state not in ("on", "off"):
        raise argparse.ArgumentTypeError("expected NAME=on|off")
    return name, state == "on"


def component_toggle(value):
    identifier, separator, rest = value.partition(":")
    role, equals, state = rest.partition("=")
    if not identifier or not separator or not role or not equals or state not in ("on", "off"):
        raise argparse.ArgumentTypeError("expected LANGUAGE:ROLE=on|off")
    return identifier, role, state == "on"


MAIN_HELP = """RenormTerm — Terminal IDE

Usage: renorm [path | command]

Workspace:
  [path]          Open a project (default: current directory)
  projects        Open the project picker
  browse [path]   Open the standalone file browser
  ls [-a]         List workspaces and persistent terminals
  close [path]    Close the project UI when no other clients remain, keeping persistent terminals
  stop [path]     Terminate persistent terminals and remove their records
  forget [path]   Terminate persistent terminals and remove project records

Management:
  manage          Open the interactive Manager
  settings        Open RenormTerm Settings
  manage --help   Show management commands
  --version       Show application version and revision

Shell shortcuts:
  rp              Equivalent to renorm projects
  rb [path]       Equivalent to renorm browse [path]

Run renorm <command> --help for details."""

MANAGE_HELP = """Usage: renorm manage [command] [options]

Without a command, open the interactive Manager.

Installation:
  install          Install or configure RenormTerm
  deploy           Activate an unpacked release in managed storage
  upgrade          Upgrade the managed application
  uninstall        Uninstall RenormTerm

Dependencies:
  deps             Inspect and manage dependencies
  python           Configure the Python runtime

Maintenance:
  doctor           Diagnose installation issues
  clean            Clean unused resources

Advanced diagnostics:
  graphics-check   Check terminal graphics support
  test-reap        Test session cleanup

Run renorm manage <command> --help for details."""

MANAGE_COMMANDS = ("install", "deploy", "upgrade", "uninstall", "deps", "python", "doctor",
                   "clean", "graphics-check", "test-reap")
# Transitional forwarding only: keep for one release cycle so the previous
# installer entry points can reach the new namespace. Remove once upgrades
# from deployments before this change are no longer supported.
LEGACY_MANAGE = set(MANAGE_COMMANDS) - {"deploy", "upgrade"}


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "."
    args = sys.argv[2:]
    upgrade_source = None
    if action == "_apply-upgrade":
        raise RuntimeError(
            "Application upgrade is temporarily unavailable while dependency records "
            "are migrated to the authoritative Private record format")
    if action in ("-h", "--help", "help"):
        print(MAIN_HELP)
        return 0
    if action == "--version":
        app = sys.modules[__name__]
        deployment = renorm_deployment.inspect(app)
        source = renorm_deployment.revision_info(app, deployment)
        suffix = f' | {source["provenance"]} {deployment["artifact_id"]}' if deployment["artifact_id"] else ""
        if deployment["artifact_id"] and source["dirty"]:
            suffix += " | dirty"
        print(f'RenormTerm {source["version"]} ({source["summary"]}){suffix}')
        return 0
    if action in LEGACY_MANAGE and "--json" not in args:
        print(f"renorm: '{action}' is transitional; use 'renorm manage {action}'.",
              file=sys.stderr)
    if action == "manage":
        if not args:
            return renorm_manager.run_manage(sys.modules[__name__])
        if args[0] in ("-h", "--help", "help"):
            print(MANAGE_HELP)
            return 0
        if args[0] == "--direct":
            parser = argparse.ArgumentParser(prog="renorm manage")
            parser.add_argument("--direct", action="store_true",
                                help="run the Manager in this terminal instead of a floating pane")
            return renorm_manager.run_manage(sys.modules[__name__],
                                             parser.parse_args(args).direct)
        if args[0] not in MANAGE_COMMANDS:
            raise RuntimeError(f"Unknown management command: {args[0]}. See renorm manage --help.")
        action, args = args[0], args[1:]
    if action == "projects":
        parser = argparse.ArgumentParser(prog="renorm projects",
                                         description="Search and open a project.")
        parser.parse_args(args)
        restore_systemd_runtime()
        return manager().projects()
    if action == "browse":
        parser = argparse.ArgumentParser(prog="renorm browse",
                                         description="Browse directories and print the selection.")
        parser.add_argument("path", nargs="?", default=".", help="directory to start in (default: .)")
        return browse(parser.parse_args(args).path)
    if action == "deps":
        parser = argparse.ArgumentParser(prog="renorm manage deps",
                                         description="Inspect shared/private dependency sources.")
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--duplicates", action="store_true")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--yes", action="store_true")
        settings = parser.parse_args(args)
        app_module = sys.modules[__name__]
        report = renorm_maintenance.status(app_module)
        if settings.json:
            print(json.dumps(report, indent=2))
        elif settings.duplicates:
            for item in report["duplicates"]:
                sources = ", ".join(f"{entry['source']} {entry['path']}" for entry in item["candidates"])
                print(f"Dependency coexistence: {item['name']} has multiple copies ({sources})")
        else:
            renorm_maintenance.print_status(report)
        return 0
    if action == "python":
        parser = argparse.ArgumentParser(prog="renorm manage python",
                                         description="Configure the Python runtime.")
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--set", metavar="auto|PATH",
                            help="validate and save Auto or an explicit interpreter")
        parser.add_argument("--dry-run", action="store_true")
        settings = parser.parse_args(args)
        app_module = sys.modules[__name__]
        if settings.set is not None:
            if settings.dry_run:
                result = renorm_maintenance.set_python(app_module, settings.set, dry_run=True)
            else:
                with renorm_maintenance.locked(app_module):
                    result = renorm_maintenance.set_python(app_module, settings.set)
            if settings.json:
                print(json.dumps(result, indent=2))
            else:
                interpreter = result["interpreter"]
                print(f"Python selection: {result['choice']['mode']}"
                      + (f" -> {result['choice']['path']}" if result['choice'].get("path") else "")
                      + f" | verified {interpreter['path']} {interpreter['version_text']}"
                      + (" (dry run)" if result["dry_run"] else ""))
            if settings.json or settings.dry_run:
                return 0
        report = renorm_maintenance.python_status(app_module)
        if settings.json:
            print(json.dumps(report, indent=2))
        else:
            renorm_maintenance.print_python(report)
        return int(bool(report.get("error")))
    if action == "settings":
        return renorm_settings_ui.run(sys.modules[__name__])
    if action == "_settings":
        return renorm_settings_ui.run_ui(sys.modules[__name__])
    if action == "_settings-open":
        return renorm_settings_ui.open_settings(sys.modules[__name__])
    if action == "_manager":
        return renorm_manager.run_ui(sys.modules[__name__])
    if action == "_manager-open":
        return renorm_manager.open_workspace(sys.modules[__name__])
    if action == "_manager-run":
        if len(args) != 1:
            raise RuntimeError("Usage: renorm _manager-run PLAN")
        app_module = sys.modules[__name__]
        plan = renorm_manager.load_plan(app_module, args[0])
        try:
            if plan.get("kind") == "config":
                return renorm_manager.apply_config_plan(app_module, plan, progress=True)
            return renorm_manager.apply_request(app_module, plan)
        except renorm_manager.ConfigChanged as error:
            print(str(error), file=sys.stderr)
            return renorm_manager.CONFIG_CHANGED
        except renorm_manager.PlanChanged as error:
            print(str(error), file=sys.stderr)
            return renorm_manager.PLAN_CHANGED
    if action == "upgrade":
        raise RuntimeError(
            "Application upgrade is temporarily unavailable while dependency records "
            "are migrated to the authoritative Private record format")
    if action == "upgrade-legacy-parser":
        parser = argparse.ArgumentParser(
            prog="renorm manage upgrade",
            description="Switch the managed application to another compatible artifact.")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--yes", action="store_true")
        parser.add_argument("--archives", type=Path, metavar="DIR",
                            help="use checksum-verified private dependency archives from DIR")
        source = parser.add_mutually_exclusive_group()
        source.add_argument("--archive", type=Path, help="use a local verified application archive")
        source.add_argument("--version", help="download a specific release (default: latest stable)")
        parser.add_argument("--interactive", action="store_true")
        options = parser.parse_args(args)
        app = sys.modules[__name__]
        active = renorm_managed.upgrade_root(app)
        env = os.environ.copy()
        env["RENORM_BOOTSTRAP_PYTHON"] = sys.executable
        execute("/bin/sh", active / "install.sh", "--upgrade", *args, env=env)
    if action in ("install", "deploy", "clean", "uninstall"):
        descriptions = {
            "deploy": "Deploy a verified unpacked application into managed storage.",
            "install": "Install or configure RenormTerm for this application.",
            "clean": "Remove disposable RenormTerm resources.",
            "uninstall": "Remove the RenormTerm installation and its managed data.",
        }
        epilogs = {
            "uninstall": (
                "By default removes the application, private runtime, cache, state,\n"
                "recovery data, RenormTerm-managed configuration, deployment links and\n"
                "installer-managed shell hooks. Unknown user files are retained.\n"
                "--keep-config preserves user configuration. Save work and stop projects\n"
                "before uninstalling."),
        }
        parser = argparse.ArgumentParser(prog=f"renorm manage {action}",
                                         description=descriptions[action],
                                         epilog=epilogs.get(action),
                                         formatter_class=argparse.RawDescriptionHelpFormatter)
        parser.add_argument("--dry-run", action="store_true",
                            help="review the plan without changing the deployment")
        if action == "clean":
            parser.add_argument("--remove-mason", action="append", default=[], metavar="NAME",
                                help="remove a named RenormTerm-owned Mason package")
            parser.add_argument("--select", action="append", default=[], metavar="PATH",
                                help="remove only the reviewed clean-plan paths")
            parser.add_argument("--yes", action="store_true",
                                help="confirm explicit Mason removal from a script")
        if action == "uninstall":
            parser.add_argument("--keep-config", action="store_true",
                                help="preserve user configuration; unknown user files are always retained")
            parser.add_argument("--yes", action="store_true",
                                help="confirm uninstall without prompting")
        if action == "deploy":
            parser.add_argument("--yes", action="store_true", help="approve deployment without prompting")
        if action in ("install", "deploy"):
            parser.add_argument("--preset", choices=("minimal", "recommended", "full"),
                                help="initial package-provisioning preset (default: minimal)")
            parser.add_argument("--feature", action="append", default=[], type=state_toggle,
                                metavar="NAME=on|off", help="override an optional feature")
            parser.add_argument("--language", action="append", default=[], type=state_toggle,
                                metavar="NAME=on|off", help="enable or disable a language support group")
            parser.add_argument("--component", action="append", default=[], type=component_toggle,
                                metavar="LANGUAGE:ROLE=on|off",
                                help="enable or disable a language component such as python:lsp=on")
            parser.add_argument("--dep", action="append", default=[], type=dependency_override,
                                metavar="NAME=shared|private")
            parser.add_argument("--dependency-mode",
                                choices=("auto", "private", "advanced"),
                                help="dependency planning mode for installation "
                                     "(auto: reuse compatible Shared, else Private; "
                                     "private: prefer Private; advanced: Auto with --dep adjustments)")
            parser.add_argument("--local", action="store_true", help="Use already prepared dependencies")
            parser.add_argument("--archives", type=Path, metavar="DIR", help="Use matching, checksum-verified private release archives from DIR")
            parser.add_argument("--pilot", action="store_true",
                                help="Leave external shell startup files unchanged and provide rp/rb in RenormTerm shells")
            if action == "install":
                parser.add_argument("--package", action="append", default=[],
                                    metavar="NAME",
                                    help="install or repair one package without changing feature preferences")
                parser.add_argument("--prune-unused-private", action="store_true",
                                    help="remove RenormTerm-owned packages no longer recorded as installed")
        settings = parser.parse_args(args)
        if action == "clean":
            raise RuntimeError(
                "Clean is temporarily unavailable until Private record maintenance is migrated")
        if action == "install":
            settings.repair = sorted(set(settings.package))
        settings.update = False
        if action == "clean" and settings.remove_mason and settings.select:
            parser.error("Use either --remove-mason or --select for a single clean operation")
        app_module = sys.modules[__name__]
        if action == "deploy":
            if upgrade_source is not None:
                return renorm_managed.upgrade_artifact(app_module, upgrade_source, settings)
            return renorm_managed.deploy(app_module, settings)
        if action == "install" and renorm_config.legacy_evidence(app_module):
            raise RuntimeError(renorm_config.legacy_error())
        if settings.dry_run and action == "install":
            renorm_maintenance.install(app_module, settings)
            return 0
        if settings.dry_run:
            if action == "clean":
                if settings.remove_mason:
                    result = renorm_maintenance.clean_mason(app_module, settings.remove_mason, True)
                    if result["errors"]:
                        raise RuntimeError("; ".join(result["errors"]))
                else:
                    clean(True, settings.select)
            else:
                uninstall(True, settings.keep_config)
            return 0
        with renorm_maintenance.locked(app_module):
            if action == "install":
                renorm_maintenance.install(app_module, settings)
            elif action == "clean":
                if settings.remove_mason:
                    result = renorm_maintenance.clean_mason(app_module, settings.remove_mason, False,
                                                            settings.yes)
                    if result["errors"]:
                        raise RuntimeError("; ".join(result["errors"]))
                else:
                    clean(settings.dry_run, settings.select)
            else:
                uninstall(False, settings.keep_config, settings.yes)
        return 0
    if host.DARWIN and action.startswith("_graphics"):
        raise RuntimeError("The standalone graphics check is unavailable on macOS. Open a preview inside the workspace.")
    if action == "_workspace_bootstrap" and host.DARWIN:
        execute("/bin/sleep", "300")
    if action == "_zellij":
        command, env = zellij(*args)
        execute(*command, env=env)
    undo_zellij_env()
    if action == "_github":
        if not feature_enabled("github"):
            raise RuntimeError("GitHub Integration: " + feature_message("github"))
        env = editor_env()
        env["RENORM_GH"] = tool_command("gh")
        env["RENORM_GIT"] = tool_command("git")
        execute(sys.executable, "-B", ROOT / "bin/renorm_github.py", *args, env=env)
    if action == "_apply-ignore-rules":
        from renorm_ignore import main as apply_ignore_rules
        return apply_ignore_rules(*args)
    management = action in ("ls", "close", "stop", "forget")
    internal = action.startswith("_terminal_") or action in ("_commit", "_manage")
    if management or internal or (action == "doctor" and host.LINUX):
        restore_systemd_runtime()
        if management:
            return manager().cli(action, args)
        if internal:
            return manager().internal(action, args)
    if action == "doctor":
        parser = argparse.ArgumentParser(prog="renorm manage doctor",
                                         description="Diagnose installation issues.")
        parser.add_argument("--full", action="store_true", help="run isolated functional checks")
        parser.add_argument("--recheck", action="store_true",
                            help="ignore cached dependency probes and revalidate")
        settings = parser.parse_args(args)
        return doctor(settings.full, settings.recheck)
    if action == "graphics-check":
        parser = argparse.ArgumentParser(prog="renorm manage graphics-check",
                                         description="Check terminal graphics support.")
        parser.parse_args(args)
        if host.DARWIN:
            raise RuntimeError("The standalone graphics check is unavailable on macOS. "
                               "Open a preview inside the workspace.")
        return graphics_check()
    if action == "test-reap":
        parser = argparse.ArgumentParser(prog="renorm manage test-reap",
                                         description="Test session cleanup.")
        parser.add_argument("--dry-run", action="store_true")
        settings = parser.parse_args(args)
        host.require_managed()
        return renorm_test.reap(settings.dry_run)
    if action == "_graphics-start":
        path = renorm_test.worker()
        execute(str(ROOT / "bin/renorm"), "_graphics-isolated",
                env=renorm_test.environment(path, Path(args[0])))
    if action == "_graphics-isolated":
        renorm_test.worker()
        argv, env = zellij("attach", "--create", f"{APP}-graphics", layout="graphics")
        execute(*argv, env=env)
    if action == "_graphics":
        graphics()
    if action == "_view":
        os.environ.update(editor_env())
        return view(*args)
    if action in ("_edit", "_browse"):
        dependency_preflight(sys.modules[__name__],
                            "editor" if action == "_edit" else "browse")
        env = nvim_env()
        if action == "_edit":
            name_workspace_pane()
        else:
            if not os.environ.get("ZELLIJ"):
                renorm_title.set_title("RenormTerm | Browse")
        if action == "_browse":
            env["RENORM_BROWSE_RESULT"], env["RENORM_BROWSE_START"] = args[:2]
            env["RENORM_BROWSE_MODE"] = args[2] if len(args) > 2 else "shell"
        command = [tool_command("nvim"), "-u", ROOT / "config/nvim/init.lua"]
        workspace = os.environ.get("ZELLIJ_SESSION_NAME")
        if action == "_browse" and not workspace:
            workspace = os.environ.get("RENORM_WORKSPACE")
        control = manager() if workspace else None
        record = None
        if control:
            with control.locked() as index:
                record = index["workspaces"].get(workspace)
        if record:
            env["RENORM_PROJECT_ROOT"] = record["path"]
        if action == "_edit" and record:
            control.private(control.path(workspace))
            env.update(RENORM_WORKSPACE=workspace, RENORM_WORKSPACE_STATE=str(control.path(workspace)))
            socket = control.editor_socket(workspace)
            if not control.editor(workspace, "1") and socket.is_socket():
                socket.unlink()
            if socket.exists():
                raise RuntimeError("A workspace editor is already running")
            command += ["--listen", socket]
        execute(*command, env=env)
    if action == "--" and len(args) == 1:
        return launch(args[0])
    if action.startswith("-") or args:
        raise RuntimeError("Expected one project folder. See renorm --help.")
    path = Path(action).expanduser()
    if not path.exists() and not action.startswith((".", "/", "~")) and "/" not in action:
        raise RuntimeError(f"Unknown command or project folder: {action}. "
                           f"Use 'renorm ./{action}' to open a directory with that name, "
                           "or see renorm --help.")
    return launch(action)


def cli():
    try:
        if host.DARWIN:
            if STATE.is_symlink() or MANIFEST.is_symlink():
                raise RuntimeError("Unsafe Python deployment record")
            if MANIFEST.exists():
                info = MANIFEST.stat()
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_mode & 0o022):
                    raise RuntimeError("Unsafe Python deployment record")
        deploying = sys.argv[1:3] == ["manage", "deploy"]
        current = manifest()
        if deploying and current:
            renorm_managed.manifest_bytes(sys.modules[__name__])
        return main()
    except (OSError, RuntimeError, sp.SubprocessError) as error:
        print(f"renorm: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(cli())
