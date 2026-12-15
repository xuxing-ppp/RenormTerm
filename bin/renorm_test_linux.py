"""Own the disposable state and systemd resources of RenormTerm tests."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import uuid


def systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True,
                          text=True, timeout=20)


def root():
    # Integration workers copy the installed runtime; keep large test state on
    # disk rather than a possibly memory-backed /tmp. Keep the path short for
    # Zellij's IPC socket limit.
    return Path("/var/tmp") / f"rt-{os.getuid()}"


def private(path):
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def slice_name(path):
    return f"renormtest{path.name}.slice"


def description(path):
    return f"RenormTerm test {path.name}"


def start_time(pid):
    try:
        return (Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[19]
    except FileNotFoundError:
        return None


def current():
    value = os.environ.get("RENORM_TEST_RUN")
    if value:
        path = Path(value)
        if path.parent == root() and re.fullmatch("[0-9a-f]{16}", path.name) and private(path):
            return path
    return None


def ownership(path):
    marker = path / "owner.json"
    if marker.is_symlink():
        raise RuntimeError("unsafe test ownership record")
    owner = json.loads(marker.read_text())
    if (owner.get("run") != path.name or not isinstance(owner.get("pid"), int)
            or owner["pid"] < 1 or not isinstance(owner.get("start"), str)):
        raise RuntimeError("invalid test ownership record")
    return owner


def cleanup(path, dry=False):
    # The private marker is published before systemd is contacted. The worker
    # verifies that the supervisor is still alive before starting the test.
    ownership(path)
    slice_unit = slice_name(path)
    units = systemctl("list-units", "--all", "--plain", "--no-legend", "--no-pager",
                      "--type=timer,scope,service")
    if units.returncode:
        raise RuntimeError(units.stderr.strip())
    timers = []
    scoped = []
    for line in units.stdout.splitlines():
        unit = line.split()[0]
        if unit.endswith(".timer"):
            info = systemctl("show", unit, "-p", "Description", "--value")
            if info.returncode == 0 and info.stdout.strip() == description(path):
                timers.append(unit)
        elif unit.startswith("renorm"):
            info = systemctl("show", unit, "-p", "Slice", "-p", "InvocationID", "--value")
            fields = info.stdout.splitlines()
            if info.returncode == 0 and slice_unit in fields:
                scoped.append(unit)
    print(f"{'Would remove' if dry else 'Removing'} test run {path}", flush=True)
    if dry:
        return
    for unit in timers:
        result = systemctl("stop", unit)
        if result.returncode:
            raise RuntimeError(result.stderr.strip())
    # A host test can be interrupted while exercising the cgroup freezer.
    for unit in scoped:
        group = systemctl("show", unit, "-p", "ControlGroup", "--value").stdout.strip()
        if group and slice_unit in Path(group).parts:
            events = Path("/sys/fs/cgroup") / group.lstrip("/") / "cgroup.events"
            if events.exists() and "frozen 1" in events.read_text().splitlines():
                result = systemctl("thaw", unit)
                if result.returncode:
                    raise RuntimeError(result.stderr.strip())
    result = systemctl("stop", slice_unit)
    if result.returncode and not result.stderr.strip().endswith("not loaded."):
        raise RuntimeError(result.stderr.strip())
    info = systemctl("show", slice_unit, "-p", "ActiveState", "-p", "ControlGroup")
    if info.returncode or "ActiveState=inactive" not in info.stdout.splitlines():
        raise RuntimeError(f"could not verify that {slice_unit} stopped")
    if any(line.startswith("ControlGroup=/") for line in info.stdout.splitlines()):
        raise RuntimeError(f"control group still present for {slice_unit}")
    shutil.rmtree(path)


@contextmanager
def lease(path):
    if not private(path):
        raise RuntimeError("unsafe test directory")
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def reap(dry=False):
    base = root()
    if not base.exists():
        return 0
    if not private(base):
        raise RuntimeError("unsafe test root")
    failed = False
    for path in sorted(base.iterdir()):
        if not re.fullmatch("[0-9a-f]{16}", path.name):
            continue
        try:
            with lease(path):
                owner = ownership(path)
                if start_time(owner["pid"]) == owner["start"]:
                    print(f"Active test run: {path}")
                    continue
                cleanup(path, dry)
        except BlockingIOError:
            print(f"Active test run: {path}")
        except FileNotFoundError:
            if path.exists():
                print(f"Cannot verify test run: {path}")
                failed = True
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
            print(f"Cannot reap {path}: {error}")
            failed = True
    return int(failed)


def supervise(*args):
    base = root()
    base.mkdir(mode=0o700, exist_ok=True)
    if not private(base):
        raise RuntimeError("unsafe test root")
    path = base / uuid.uuid4().hex[:16]
    path.mkdir(mode=0o700)

    interrupted = 0

    def interrupt(number, _frame):
        nonlocal interrupted
        interrupted = number

    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    handlers = {number: signal.signal(number, interrupt) for number in signals}
    try:
        with lease(path):
            (path / "owner.json").write_text(json.dumps({
                "run": path.name, "pid": os.getpid(), "start": start_time(os.getpid()),
            }))
            env = dict(os.environ, RENORM_TEST_RUN=str(path), TMPDIR=str(path))
            child = None
            try:
                if not interrupted:
                    child = subprocess.Popen([
                        "systemd-run", "--user", "--scope", "--quiet", "--collect",
                        "--slice", slice_name(path), "--description", description(path),
                        "-p", "TimeoutStopSec=2s", "--unit", f"renormtest{path.name}.scope",
                        "--", *args,
                    ], env=env)
                    while not interrupted:
                        try:
                            status = child.wait(timeout=0.2)
                            return status if status >= 0 else 128 - status
                        except subprocess.TimeoutExpired:
                            pass
            finally:
                cleanup(path)
                if child is not None:
                    child.wait(timeout=5)
            return 128 + interrupted
    finally:
        for number, handler in handlers.items():
            signal.signal(number, handler)


def worker():
    path = current()
    if path is None:
        raise RuntimeError("test worker requires an isolated run")
    data = ownership(path)
    if data.get("run") != path.name or start_time(data["pid"]) != data["start"]:
        raise RuntimeError("test supervisor exited before startup")
    group = Path("/proc/self/cgroup").read_text().strip().split(":", 2)[-1]
    if slice_name(path) not in Path(group).parts:
        raise RuntimeError("test worker is outside its systemd slice")
    return path


def copy_runtime(source, destination):
    supplied = Path(source).absolute()
    source = Path(source).resolve(strict=True)
    destination = Path(destination)
    resolved_destination = destination.resolve()
    if resolved_destination.is_relative_to(source) or resolved_destination.is_relative_to(supplied):
        raise RuntimeError("Test runtime destination must be outside the installed runtime")

    links = {}
    dangling = set()
    for path in source.rglob("*"):
        if path.is_symlink():
            try:
                target = path.resolve(strict=True)
            except FileNotFoundError:
                dangling.add(path.relative_to(source))
                continue
            if not target.is_relative_to(source):
                raise RuntimeError(f"Runtime symlink escapes the installed runtime: {path} -> {target}")
            links[path.relative_to(source)] = target.relative_to(source)
    shutil.copytree(source, destination, symlinks=True)
    copied_links = {path.relative_to(destination) for path in destination.rglob("*") if path.is_symlink()}
    if copied_links != links.keys() | dangling:
        raise RuntimeError("Runtime symlinks changed during copy; retry when deployment is idle")
    for relative, target in links.items():
        copy = destination / relative
        copy.unlink()
        copy.symlink_to(os.path.relpath(destination / target, copy.parent))
    for relative in dangling:
        copy = destination / relative
        copy.unlink()
        copy.write_text("{}\n")
    for relative in links:
        if not (destination / relative).resolve(strict=True).is_relative_to(resolved_destination):
            raise RuntimeError(f"Copied symlink escapes the test runtime: {relative}")

    # RenormTerm command wrappers use relative paths for private tools. Refuse
    # an older or custom wrapper that would still execute from the deployment.
    source_paths = {os.fsencode(source), os.fsencode(supplied)}
    for script in (destination / "commands").glob("*"):
        if script.is_file() and any(prefix + b"/" in script.read_bytes() for prefix in source_paths):
            raise RuntimeError(f"Command wrapper refers to the installed runtime: {script.name}")


def environment(path, runtime):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("RENORM_", "ZELLIJ", "TMUX", "NVIM"))}
    env["RENORM_TEST_RUN"] = str(path)
    for key, subdir in (("CONFIG", "config"), ("DATA", "data"), ("STATE", "state"), ("CACHE", "cache")):
        folder = path / subdir
        folder.mkdir(mode=0o700)
        env[f"XDG_{key}_HOME"] = str(folder)
    (path / "run").mkdir(mode=0o700)
    env["RENORM_ORIGINAL_XDG_RUNTIME_DIR"] = str(path / "run")
    data = path / "data/renormterm"
    data.mkdir()
    copy_runtime(runtime, data / "runtime")
    return env
