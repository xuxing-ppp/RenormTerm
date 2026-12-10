"""Host selection, runtime paths, and platform capability checks."""

import hashlib
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys

DARWIN = sys.platform == "darwin"
LINUX = sys.platform == "linux"
MANAGED = LINUX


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


def diagnose_processes(env, manager):
    if callable(manager):
        manager = manager()

    def tmux_available():
        try:
            tool = manager.app.tool_command("tmux")
        except RuntimeError:
            return False
        return bool(shutil.which(tool, path=env.get("PATH")))

    if not MANAGED:
        print("Managed workspaces: available (normal Close and persistent terminals)")
        print("Stop and Forget: close verified tmux sessions; detached processes can continue")
        print("Persistent terminals:", "available" if tmux_available() else "unavailable (tmux not installed)")
        return set()
    systemd = shutil.which("systemctl", path=env["PATH"])
    available = bool(systemd and subprocess.run(
        [systemd, "--user", "show-environment"], capture_output=True, env=env
    ).returncode == 0 and Path("/sys/fs/cgroup/cgroup.controllers").exists())
    print("User systemd and cgroup v2:", "ok" if available else "unavailable")
    print("Persistent terminals:", "available" if tmux_available() else "unavailable (tmux not installed)")
    if shutil.which("loginctl"):
        linger = subprocess.run(["loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value"],
                                text=True, capture_output=True)
        print("User manager after logout:", "linger enabled" if linger.stdout.strip() == "yes"
              else "verify survival after the last SSH connection closes")
    return set() if available else {"user systemd/cgroup v2"}
