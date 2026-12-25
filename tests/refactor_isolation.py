"""Disposable environment and owned-process helpers for refactor step 1.

Nothing here reads or writes the caller's real HOME/XDG state. Tests either
pass the isolated environment to a child process or use its paths with a fake
application object. Process groups are always reaped by ``owned_process``.
"""

import hashlib
import os
import signal
import stat
import subprocess
import sys
import tarfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
MINIMUM_PYTHON = (3, 11)


def require_supported_python():
    """Fail as an environment error instead of silently running on Python 3.9."""
    if sys.version_info < MINIMUM_PYTHON or not hasattr(tarfile, "data_filter"):
        raise RuntimeError(
            f"Refactor tests require Python {MINIMUM_PYTHON[0]}.{MINIMUM_PYTHON[1]}+ "
            f"with tarfile extraction filters; got {sys.executable} "
            f"({sys.version.split()[0]}). Select a supported interpreter explicitly."
        )


def _scratch_parent():
    path = Path("/private/tmp" if sys.platform == "darwin" else "/var/tmp")
    if not path.is_dir():
        path = Path(os.environ.get("TMPDIR") or "/tmp")
    return path


def _clean_path():
    """Keep host tools but drop the real user's private binaries from PATH."""
    home = Path.home().resolve()
    entries = []
    for raw in os.environ.get("PATH", "").split(os.pathsep):
        if not raw or not Path(raw).is_absolute():
            continue
        try:
            resolved = Path(raw).resolve()
        except OSError:
            continue
        if resolved.is_relative_to(home):
            continue
        if raw not in entries:
            entries.append(raw)
    for fallback in (
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ):
        if Path(fallback).is_dir() and fallback not in entries:
            entries.append(fallback)
    return os.pathsep.join(entries)


@dataclass(frozen=True)
class IsolatedLayout:
    root: Path
    home: Path
    config: Path
    data: Path
    state: Path
    cache: Path
    run: Path
    tmp: Path
    bin: Path
    env: dict


@contextmanager
def isolated_environment(prefix="rt-refactor-"):
    """Yield a fresh HOME/XDG/TMPDIR tree and a child-only environment."""
    require_supported_python()
    with TemporaryDirectory(prefix=prefix, dir=_scratch_parent()) as temporary:
        root = Path(temporary).resolve()
        layout = {
            "home": root / "home",
            "config": root / "config",
            "data": root / "data",
            "state": root / "state",
            "cache": root / "cache",
            "run": root / "run",
            "tmp": root / "tmp",
            "bin": root / "bin",
        }
        for path in layout.values():
            path.mkdir(mode=0o700)
        python = layout["bin"] / "python3"
        python.symlink_to(Path(sys.executable).resolve())
        env = {
            "HOME": str(layout["home"]),
            "USER": os.environ.get("USER", "renormtest"),
            "LOGNAME": os.environ.get("LOGNAME", os.environ.get("USER", "renormtest")),
            "XDG_CONFIG_HOME": str(layout["config"]),
            "XDG_DATA_HOME": str(layout["data"]),
            "XDG_STATE_HOME": str(layout["state"]),
            "XDG_CACHE_HOME": str(layout["cache"]),
            "XDG_RUNTIME_DIR": str(layout["run"]),
            "TMPDIR": str(layout["tmp"]),
            "RENORM_ORIGINAL_XDG_RUNTIME_DIR": str(layout["run"]),
            "PATH": str(layout["bin"]) + os.pathsep + _clean_path(),
            "TERM": "xterm-256color",
            "LC_ALL": "C",
            "LANG": "C",
            "TZ": "UTC",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
        }
        yield IsolatedLayout(root=root, env=env, **layout)


@contextmanager
def owned_process(
    argv, env, *, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
):
    """Start a child in its own process group and kill/reap that group on exit."""
    process = subprocess.Popen(
        list(map(str, argv)),
        env=env,
        cwd=str(cwd),
        stdout=stdout,
        stderr=stderr,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        yield process
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def wait_until(predicate, *, timeout=5.0, interval=0.02):
    """Poll a test-owned condition with a bounded deadline."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return predicate()


def tree_snapshot(root):
    """Return a metadata/content fingerprint without following symlinks."""
    root = Path(root)
    rows = {}
    for directory, names, files in os.walk(root, followlinks=False):
        names.sort()
        files.sort()
        for name in (*names, *files):
            path = Path(directory) / name
            relative = str(path.relative_to(root))
            info = path.lstat()
            row = [stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode)]
            if stat.S_ISLNK(info.st_mode):
                row.append(os.readlink(path))
            elif stat.S_ISREG(info.st_mode):
                row.append(hashlib.sha256(path.read_bytes()).hexdigest())
            rows[relative] = row
    return rows
