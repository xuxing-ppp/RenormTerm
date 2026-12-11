"""Host selection, runtime paths, and platform capability checks."""

import hashlib
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import tempfile

DARWIN = sys.platform == "darwin"
LINUX = sys.platform == "linux"
MANAGED = LINUX

LUA_LAUNCHER = """#!/bin/sh
directory=${0%/*}
case "$directory" in
    */mason/bin) directory="$directory/../packages/lua-language-server" ;;
esac
exec "$directory/libexec/bin/lua-language-server" "$@"
"""


def lua_launcher(runtime):
    return runtime / "mason/packages/lua-language-server/lua-language-server"


def needs_lua_launcher_repair(runtime):
    path = lua_launcher(runtime)
    return path.is_file() and (path.read_text() != LUA_LAUNCHER
                               or not os.access(path, os.X_OK))


def repair_lua_launcher(runtime):
    if not needs_lua_launcher_repair(runtime):
        return
    path = lua_launcher(runtime)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".renorm-lua-",
                                     delete=False) as staged:
        temporary = Path(staged.name)
        try:
            staged.write(LUA_LAUNCHER)
            os.fchmod(staged.fileno(), 0o755)
            staged.flush()
            os.fsync(staged.fileno())
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)


def release_target():
    return f"{platform.system().lower()}-{platform.machine()}"


def homebrew():
    return shutil.which("brew") or "/opt/homebrew/bin/brew"


def utf8proc():
    return "/opt/homebrew/opt/utf8proc/lib/libutf8proc.dylib" if DARWIN else "libutf8proc.so.3"


def runtime_base():
    if DARWIN:
        return Path("/private/tmp") / f"rt-{os.getuid()}"
    return Path("/run/user") / str(os.getuid())


def socket_root(runtime, cache, make=False, *, namespace=None):
    if DARWIN:
        # Zellij adds a version directory and the session name to this path.
        default = runtime_base()
        if len(os.fsencode(runtime / "renormterm" / "clients" / ("x" * 32) / "control")) >= 104:
            runtime = default
        private_directory(runtime, make)
        if runtime == default and namespace is not None:
            tag = hashlib.sha256(os.fsencode(namespace)).hexdigest()[:12]
            runtime = runtime / tag
            private_directory(runtime, make)
        root = runtime / "renormterm"
    else:
        root = (runtime if runtime.is_dir() else cache) / "renormterm"
    private_directory(root, make)
    return root


def private_directory(path, make):
    if make:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError(f"Unsafe runtime directory: {path}")


def copy_runtime(source, target):
    if DARWIN:
        shutil.copytree(source, target, symlinks=True, dirs_exist_ok=True)
    else:
        subprocess.run(["cp", "-a", "--reflink=auto", str(source) + "/.", target], check=True)


def preview_ended(pid):
    if LINUX:
        return not (Path("/proc") / pid).exists()
    if DARWIN and int(pid) > 0:
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return True
        except (PermissionError, OverflowError):
            pass
    return False


def require_managed():
    if not MANAGED:
        raise RuntimeError("Managed project and terminal operations are unavailable on this platform")


def diagnose_processes(env, manager, *, config=None, validation=None):
    if callable(manager):
        manager = manager()

    state = persistent_terminal_state(env, manager, config, validation)

    if not MANAGED:
        print("Managed workspaces: available (normal Close"
              + (", persistent terminals)" if state == "available" else ")"))
        if state == "disabled":
            print("Stop and Forget: clear project recovery records; detached processes can continue")
        else:
            print("Stop and Forget: close verified tmux sessions; detached processes can continue")
        print("Persistent terminals:", state)
        return set()
    systemd = shutil.which("systemctl", path=env["PATH"])
    available = bool(systemd and subprocess.run(
        [systemd, "--user", "show-environment"], capture_output=True, env=env
    ).returncode == 0 and Path("/sys/fs/cgroup/cgroup.controllers").exists())
    print("User systemd and cgroup v2:", "ok" if available else "unavailable")
    print("Persistent terminals:", state)
    if shutil.which("loginctl"):
        linger = subprocess.run(["loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value"],
                                text=True, capture_output=True)
        print("User manager after logout:", "linger enabled" if linger.stdout.strip() == "yes"
              else "verify survival after the last SSH connection closes")
    return set() if available else {"user systemd/cgroup v2"}


def persistent_terminal_state(env, manager, config=None, validation=None):
    """Report the configured persistent-terminal state without extra probes."""
    if config is not None and config.get("version") != 1:
        if (config.get("features") or {}).get("persistent_terminals") is not True:
            return "disabled"
    if validation is not None:
        features = validation.get("features")
        if isinstance(features, dict) and "persistent_terminals" in features:
            if features["persistent_terminals"] is True:
                return "available"
            tool = (validation.get("tools") or {}).get("tmux") or {}
            return "unavailable (" + (tool.get("error") or "tmux is unavailable") + ")"
    try:
        tool = manager.app.tool_command("tmux")
    except (AttributeError, RuntimeError) as error:
        return f"unavailable ({error})"
    if not shutil.which(tool, path=env.get("PATH")):
        return "unavailable (tmux is not on PATH)"
    try:
        import renorm_deps
        _version, error = renorm_deps.Dependencies(manager.app).check("tmux", Path(tool))
    except (AttributeError, ImportError, OSError, RuntimeError):
        return "unavailable (tmux could not be verified)"
    return "available" if not error else f"unavailable ({error})"
