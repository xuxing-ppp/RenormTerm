"""Linux process scopes and supervised workers used by workspace lifecycle commands."""

from contextlib import contextmanager
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess as sp
import time

import renorm_process as process_state
import renorm_test


def unit(self, kind, key=""):
    return f"renorm-{self.tag}-{kind}{'-' + key if key else ''}.scope"


def systemctl(self, *args, timeout=15):
    return sp.run([self.app.tool_command("systemctl"), "--user", *args], text=True,
                  capture_output=True, timeout=timeout)


def scope_info(self, kind, key=""):
    result = self.systemctl("show", self.unit(kind, key), "-p", "LoadState",
                            "-p", "ActiveState", "-p", "ControlGroup", "-p", "InvocationID")
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if fields.get("LoadState") == "not-found":
        return None, None
    if result.returncode or fields.get("LoadState") != "loaded":
        raise RuntimeError(f"Cannot verify process scope for {key or kind}")
    group = fields.get("ControlGroup")
    if fields.get("ActiveState") in ("inactive", "failed") and not group:
        return None, None
    if not group or not fields.get("InvocationID"):
        raise RuntimeError(f"Cannot verify process scope for {key or kind}")
    path = Path("/sys/fs/cgroup") / group.lstrip("/")
    return path, f'{fields["InvocationID"]}:{path.stat().st_ino}'


def scope_snapshot(self, kind, key="", expected=None):
    identity = expected
    for attempt in range(5):
        try:
            path, instance = self.scope_info(kind, key)
            if path is None:
                return None, None, set()
            if identity is not None and identity != instance:
                raise process_state.RiskChanged(f"Process scope changed for {key or kind}")
            identity = instance
            members = set()
            for directory, _, _ in os.walk(path, onerror=self.raise_walk_error):
                members.update(int(pid) for pid in (Path(directory) / "cgroup.procs").read_text().split())
            events = dict(line.split() for line in (path / "cgroup.events").read_text().splitlines())
            if self.scope_info(kind, key) == (path, instance):
                if members or events.get("populated") == "0":
                    return path, instance, members
        except FileNotFoundError:
            # systemd may collect the cgroup between show, stat and the walk.
            pass
        if attempt < 4:
            time.sleep(.05)
    raise RuntimeError(f"Cannot verify process ownership for {key or kind}")


def scope_processes(self, kind, key=""):
    """Return processes in one scope without asking systemctl."""
    marker = "/" + self.unit(kind, key)
    members = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            lines = (entry / "cgroup").read_text().splitlines()
        except (FileNotFoundError, ProcessLookupError, NotADirectoryError):
            # The process exited while /proc was being inspected.
            continue
        except (OSError, ValueError):
            # Relevant evidence was present but could not be read.
            return None
        if any(line.rstrip("/").endswith(marker) for line in lines):
            members.add(int(entry.name))
    return members


def activity_scopes(tag):
    """Return live workspace, terminal and backend scopes from one /proc pass.

    Descendant cgroups and scopes without an index record are included. Only an
    unreadable cgroup owned by this user makes the result unknown, so unrelated
    processes cannot block maintenance.
    """
    pattern = re.compile(
        re.escape(f"renorm-{tag}-")
        + r"(?:(workspace|terminal)(?:-([^/]+))?|(backend))\.scope(?:/|$)")
    workspaces, terminals, backend, unknown = set(), set(), False, False
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return workspaces, terminals, backend, True
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            lines = (entry / "cgroup").read_text().splitlines()
        except (FileNotFoundError, ProcessLookupError, NotADirectoryError):
            continue
        except (OSError, ValueError):
            # An unreadable cgroup from another user cannot belong to this
            # deployment; same-user evidence may be relevant and stays unknown.
            try:
                if entry.stat().st_uid == os.getuid():
                    unknown = True
            except OSError:
                pass
            continue
        for line in lines:
            for match in pattern.finditer(line):
                kind, key = match.group(1), match.group(2)
                if kind == "workspace" and key:
                    workspaces.add(key)
                elif kind == "terminal" and key:
                    terminals.add(key)
                else:
                    backend = True
    return workspaces, terminals, backend, unknown


def scope(self, kind, key=""):
    runtime = getattr(self.app, "RUNTIME_DATA", None)
    command = runtime / "commands/systemctl" if runtime is not None else None
    if command is not None and (command.is_symlink() or not command.is_file()
                                or not os.access(command, os.X_OK)):
        # A missing wrapper must never look inactive. Procfs still proves
        # membership for a backend whose socket has already gone away.
        try:
            return self.scope_processes(kind, key)
        except OSError:
            return None
    try:
        return self.scope_snapshot(kind, key)[2]
    except RuntimeError:
        # Strict execution may not be validated yet during deployment.
        try:
            return self.scope_processes(kind, key)
        except OSError:
            return None
    except (OSError, ValueError, KeyError, sp.SubprocessError):
        return None


def raise_walk_error(error):
    raise error


def scoped(self, kind, key="", stop_timeout="2s"):
    argv = [self.app.tool_command("systemd-run"), "--user", "--scope", "--quiet", "--collect"]
    if path := renorm_test.current():
        argv += ["--slice", renorm_test.slice_name(path)]
    return argv + ["-p", f"TimeoutStopSec={stop_timeout}", "--unit", self.unit(kind, key), "--"]


def stop_scope(self, kind, key="", expected=None):
    group, instance, members = self.scope_snapshot(kind, key, expected)
    if members:
        result = self.systemctl("stop", self.unit(kind, key))
        if self.scope_snapshot(kind, key, instance)[2]:
            raise RuntimeError(result.stderr.strip() or f"Could not stop {key or kind}")


@contextmanager
def process_handle(record):
    fd = os.pidfd_open(record["pid"])
    try:
        if process_state.process(record["pid"]).start != record["start"]:
            raise RuntimeError("The project client is no longer available")
        yield fd
    finally:
        os.close(fd)


def signal_client(self, record):
    with self.process_handle(record) as fd:
        signal.pidfd_send_signal(fd, signal.SIGTERM)


def process_name(pid):
    return (Path("/proc") / str(pid) / "comm").read_text().strip()


def workspace_instance(self, name, members=None):
    if members is None:
        members = self.scope("workspace", name)
    for pid in sorted(members or ()):
        process = Path("/proc") / str(pid)
        try:
            args = (process / "cmdline").read_bytes().split(b"\0")
            if args and Path(os.fsdecode(args[0])).name == "zellij" and b"--server" in args:
                start = (process / "stat").read_text().rsplit(")", 1)[1].split()[19]
                return f"{pid}:{start}"
        except (OSError, IndexError):
            continue
    return None


def worker_args(self, *options):
    argv = [self.app.tool_command("systemd-run"), "--user", "--quiet", "--collect", *options]
    if path := renorm_test.current():
        argv += ["--slice", renorm_test.slice_name(path)]
    for key in ("RENORM_TEST_RUN", "TMPDIR", "PATH", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
                "RENORM_ORIGINAL_XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
        if key in os.environ:
            argv += ["--setenv", f"{key}={os.environ[key]}"]
    return argv


def worker(self, *args, options=()):
    argv = self.worker_args("--no-block", *options)
    from renorm_manage import command
    result = command(argv + ["--", self.entry, *args])
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Could not start the management operation")
