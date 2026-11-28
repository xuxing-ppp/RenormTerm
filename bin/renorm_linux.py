"""Linux process scopes and supervised workers used by the workspace manager."""

from contextlib import contextmanager
import os
from pathlib import Path
import shlex
import signal
import subprocess as sp
import time

import renorm_reclaim as reclaim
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
                raise reclaim.TerminalRiskChanged(f"Process scope changed for {key or kind}")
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


def scope(self, kind, key=""):
    try:
        return self.scope_snapshot(kind, key)[2]
    except (OSError, ValueError, KeyError, RuntimeError, sp.SubprocessError):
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
        try:
            if reclaim.frozen(group):
                self.systemctl("thaw", self.unit(kind, key))
                if reclaim.frozen(group):
                    raise RuntimeError(f"Could not thaw {key or kind} before explicit stop")
        except FileNotFoundError:
            pass
        if not self.scope_snapshot(kind, key, instance)[2]:
            return
        result = self.systemctl("stop", self.unit(kind, key))
        if self.scope_snapshot(kind, key, instance)[2]:
            raise RuntimeError(result.stderr.strip() or f"Could not stop {key or kind}")


@contextmanager
def process_handle(record):
    fd = os.pidfd_open(record["pid"])
    try:
        if reclaim.process(record["pid"]).start != record["start"]:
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
        if any(option.startswith("--on-") for option in options):
            argv += [f"--timer-property=Description={renorm_test.description(path)}"]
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


def reap_service(self, periodic=False):
    if not reclaim.status(self)[0]:
        if not periodic:
            self.worker("_reap_terminals")
        return
    timer = self.reaper + ".timer"
    service = self.reaper + ".service"
    if self.systemctl("is-active", timer).returncode:
        post = shlex.join([self.entry.replace("%", "%%"), "_thaw_terminal"])
        options = ["--unit", self.reaper, "--property=Type=exec", "--property=RuntimeMaxSec=8s",
                   "--property=TimeoutStopSec=2s", f"--property=ExecStopPost=:{post}",
                   "--on-active=30s", "--on-unit-inactive=30s", "--timer-property=AccuracySec=1s"]
        try:
            self.worker("_reap_terminals", "automatic", options=options)
        except RuntimeError:
            if self.systemctl("is-active", timer).returncode:
                raise
    result = self.systemctl("start", "--no-block", service)
    if result.returncode and self.systemctl("is-active", service).returncode:
        raise RuntimeError(result.stderr.strip() or "Could not start reaper")

