"""Process evidence and bounded reclamation for idle project terminals."""

from array import array
from contextlib import contextmanager
from dataclasses import dataclass, field
import fcntl
import hashlib
import json
import inspect
import os
from pathlib import Path
import signal
import subprocess
import sys
import termios
import time


def process(pid):
    fields = (Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
    state, parent, group, session, tty, foreground = fields[:6]
    return Process(state, int(parent), int(group), int(session), int(tty), int(foreground), fields[19])


@dataclass(frozen=True)
class Process:
    state: str
    parent: int
    group: int
    session: int
    tty: int
    foreground: int
    start: str


@dataclass(frozen=True)
class Checkpoint:
    pid: int
    phase: str
    generation: str
    cwd: str
    environment: str
    jobs: tuple[int, ...]


@dataclass(frozen=True)
class ReadlineState:
    pid: int
    start: str
    length: int
    point: int
    dirty: bool
    stamp: float = field(default=0.0, compare=False)


def readline_state(manager, identifier):
    """Return Bash Readline's editing state, or None when it is unobservable."""
    path = manager.terminal_input_path(identifier)
    try:
        if path.is_symlink():
            return None
        version, pid, start, length, point, dirty = path.read_text().split()
        if version != "3":
            return None
        pid, length, point, dirty = (int(pid), int(length), int(point), int(dirty))
        if (pid <= 0 or not start or length < 0 or point < 0 or point > length
                or dirty not in (0, 1)):
            return None
        return ReadlineState(pid, start, length, point, bool(dirty),
                             path.stat().st_mtime)
    except (OSError, ValueError, IndexError):
        return None


def input_retention(manager, identifier, identity=None):
    """Return the reason Readline input makes reclamation unsafe, if any."""
    state = readline_state(manager, identifier)
    if state is None:
        return "the Bash Readline input state is unavailable"
    try:
        if identity is None:
            mark = checkpoint(manager.terminal_marker(identifier))
            start = process(mark.pid).start
        else:
            mark, start, _ = identity
    except (OSError, ValueError, IndexError, AttributeError):
        return "the Bash Readline runtime identity is unavailable"
    if state.pid != mark.pid or state.start != start:
        return "the Bash Readline state belongs to another runtime"
    try:
        marker_time = manager.terminal_marker(identifier).stat().st_mtime
    except OSError:
        return "the Bash Readline checkpoint is unavailable"
    if state.stamp + 0.05 < marker_time:
        return "the Bash Readline state is older than the current prompt"
    if state.length or state.dirty:
        return "the Bash Readline editing buffer is not empty"
    return None


def checkpoint(path):
    version, pid, phase, generation, cwd, environment, jobs = path.read_bytes().split(b"\0")
    if version != b"2":
        raise ValueError("Unsupported shell checkpoint")
    return Checkpoint(int(pid), phase.decode("ascii"), generation.decode("ascii"),
                      os.fsdecode(cwd), os.fsdecode(environment), tuple(map(int, jobs.split())))


def diagnose(manager, identifier, row, frozen=False):
    """Return state, identity, and the concrete reason for the decision."""
    try:
        members = manager.scope("terminal", identifier)
        if members is None:
            return "UNKNOWN", None, "scope_unavailable"
        if not row:
            return ("BUSY", None, "scope_extra_members") if members else (
                "UNKNOWN", None, "pane_missing")
        if row[1]:
            return ("BUSY", None, "pane_dead_with_processes") if members else (
                "UNKNOWN", None, "pane_dead")
        try:
            mark = checkpoint(manager.terminal_marker(identifier))
        except (OSError, ValueError, IndexError):
            return "UNKNOWN", None, "checkpoint_unreadable"
        if mark.pid not in members:
            return "UNKNOWN", None, "checkpoint_pid_not_in_scope"
        try:
            shell = process(mark.pid)
        except (OSError, IndexError):
            return "UNKNOWN", None, "shell_unreadable"
        wrappers = set()
        if shell.parent == row[2] and mark.pid != row[2]:
            wrapper = Path("/proc") / str(row[2]) / "exe"
            try:
                if wrapper.resolve(strict=True).name == "systemd-run":
                    wrappers.add(row[2])
            except (OSError, RuntimeError):
                return "UNKNOWN", None, "wrapper_unreadable"
        if members - {mark.pid} - wrappers:
            return "BUSY", None, "scope_extra_members"
        if mark.phase == "busy":
            return "BUSY", None, "checkpoint_busy"
        # At a quiet prompt the checkpoint can still list a completed job.
        # A recorded PID that still exists outside the scope is ambiguous.
        if any((Path("/proc") / str(pid)).exists() for pid in mark.jobs):
            return "UNKNOWN", None, "recorded_job_alive"
        if shell.state in ("T", "t") and not frozen:
            return "BUSY", None, "shell_stopped"
        if shell.foreground != shell.group:
            return (("BUSY", None, "foreground_external") if shell.foreground > 0
                    else ("UNKNOWN", None, "foreground_unknown"))
        if mark.phase != "idle":
            return "UNKNOWN", None, "checkpoint_not_idle"
        if row[2] != mark.pid and not wrappers:
            return "UNKNOWN", None, "pane_pid_mismatch"
        if not shell.tty:
            return "UNKNOWN", None, "tty_missing"
        try:
            if os.stat(row[3]).st_rdev != shell.tty:
                return "UNKNOWN", None, "tty_mismatch"
        except OSError:
            return "UNKNOWN", None, "tty_unavailable"
        try:
            executable = (Path("/proc") / str(mark.pid) / "exe").resolve(strict=True).name
        except (OSError, RuntimeError):
            return "UNKNOWN", None, "shell_unreadable"
        if executable != "bash":
            return "UNKNOWN", None, "shell_not_bash"
        if not frozen and shell.state != "S":
            return "UNKNOWN", None, "shell_not_sleeping"
        return "IDLE", (mark, shell.start, frozenset(members)), "idle"
    except (OSError, ValueError, IndexError, RuntimeError, subprocess.SubprocessError) as error:
        return "UNKNOWN", None, f"error:{type(error).__name__}"


def evidence(manager, identifier, row, frozen=False):
    """Return task state and the exact identity of a positively idle shell."""
    state, identity, _ = diagnose(manager, identifier, row, frozen=frozen)
    return state, identity


def escaped_processes(identity, wrapper):
    mark, _, members = identity
    tty = process(mark.pid).tty
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        pid = int(entry.name)
        if pid in members or pid == wrapper:
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            other = process(pid)
        except (FileNotFoundError, ProcessLookupError):
            continue
        if other.parent in members or other.tty == tty:
            return True
    return False


def fingerprint(manager):
    """A receipt is invalidated by changes to the safety path or its runtime."""
    import renorm_maintenance as maintenance
    import renorm_managed as managed

    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        raise RuntimeError("pidfd signaling is unavailable")
    digest = hashlib.sha256(Path(__file__).read_bytes())
    for name in ("renorm_linux.py", "renorm_reclaim_verify.py", "renorm_test_linux.py"):
        digest.update(Path(__file__).with_name(name).read_bytes())
    for filename in ("config/shell/terminal.bash", "config/shell/rc.bash",
                     "config/shell/readline_state.c"):
        try:
            digest.update((manager.app.ROOT / filename).read_bytes())
        except OSError:
            pass
    for line in (manager.app.ROOT / "config/tmux.conf").read_text().splitlines():
        if any(key in line for key in ("history-limit", "remain-on-exit", "exit-empty", "exit-unattached")):
            digest.update(line.encode())
    for name in ("locked", "scope", "scope_info", "live", "reap", "capture", "remove_pane",
                 "worker", "reap_service", "client", "new_terminal", "write_file", "save_history",
                 "terminal_marker", "terminal_input_path", "readline_state_helper", "history",
                 "same_history_runtime", "terminals", "tidy_backend", "internal"):
        digest.update(inspect.getsource(getattr(type(manager), name)).encode())
    # Keep the deployment safety paths bound to the receipt without hashing
    # unrelated Maintenance commands and dependency management.
    for module, names in (
        (maintenance, ("installed_reclaim_status", "deployment_terminal_rows", "deployment_eligible_rows",
                       "deployment_eligible", "deployment_reclaim_reason", "deployment_reclaim",
                       "_exec_matches", "_installed_reaper_unit", "_unit_active", "_wait_service_inactive",
                       "_reaper_timer_snapshot", "_restore_reaper_timer", "_old_deployment_links_match",
                       "reaper_quiescence", "_uninstall_blockers", "activity", "locked")),
        (managed, ("check_inactive", "deploy_locked", "change_version", "artifact_lifecycle",
                   "manifest_bytes", "link_value", "replace_link", "pending", "recover", "activate")),
    ):
        for name in names:
            digest.update(inspect.getsource(getattr(module, name)).encode())
    digest.update(Path("/etc/machine-id").read_bytes())
    digest.update(os.uname().release.encode())
    digest.update(str(sys.version_info[:2]).encode())
    for argv in (("systemctl", "--version"), ("tmux", "-V"), ("bash", "--version")):
        result = subprocess.run(argv, capture_output=True, timeout=2, check=True,
                                env=manager.app.editor_env())
        digest.update(result.stdout)
    return digest.hexdigest()


def status(manager):
    try:
        if not Path("/sys/fs/cgroup/cgroup.controllers").is_file():
            return False, "cgroup v2 unavailable"
        result = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, timeout=2)
        if result.returncode:
            return False, "user systemd unavailable"
        receipt = manager.store / "reclaim-verified"
        present = receipt.is_file() and not receipt.is_symlink()
        failure = manager.store / "reclaim-verification-error.json"
        digest = fingerprint(manager) if present or failure.is_file() else None
        if present and receipt.read_text().strip() == digest:
            return True, "target host safety tests verified"
        if failure.is_file() and not failure.is_symlink():
            try:
                error = json.loads(failure.read_text())
                if error.get("fingerprint") in (None, digest) and isinstance(error.get("reason"), str):
                    return False, "last verification failed: " + error["reason"]
            except (OSError, ValueError, AttributeError):
                pass
        if present:
            return False, "safety implementation or runtime has changed"
        return False, "target host safety tests have not been recorded"
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        return False, str(error)


def supervised(manager):
    try:
        properties = ("MainPID", "InvocationID", "Type", "RuntimeMaxUSec", "TimeoutStopUSec", "ExecStopPost")
        result = manager.systemctl("show", manager.reaper + ".service",
                                   *("--property=" + key for key in properties), timeout=2)
        fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        return (result.returncode == 0 and fields.get("MainPID") == str(os.getpid())
                and bool(fields.get("InvocationID")) and fields["InvocationID"] == os.environ.get("INVOCATION_ID")
                and fields.get("Type") == "exec" and fields.get("RuntimeMaxUSec") == "8s"
                and fields.get("TimeoutStopUSec") == "2s"
                and "_thaw_terminal" in fields.get("ExecStopPost", ""))
    except (OSError, subprocess.SubprocessError):
        return False


def frozen(group):
    return dict(line.split() for line in (group / "cgroup.events").read_text().splitlines())["frozen"] == "1"


def pending_input(device):
    fd = os.open(device, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        queued = array("i", [0])
        fcntl.ioctl(fd, termios.FIONREAD, queued, True)
        return bool(queued[0])
    finally:
        os.close(fd)


def thaw(manager, invocation=None):
    """Release only the recorded scope, even when called outside the project lock."""
    intent = manager.store / "frozen-terminal.json"
    record = manager.read_json(intent)
    if record is None or invocation is not None and record.get("worker") != invocation:
        return
    identifier = record["id"]
    if not manager.valid_identifier(identifier):
        raise RuntimeError("Invalid freeze record")
    group, instance = manager.scope_info("terminal", identifier)
    if group is not None and instance != record["instance"]:
        intent.unlink(missing_ok=True)
        return
    for _ in range(3):
        if group is not None:
            try:
                if frozen(group) or (group / "cgroup.freeze").read_text().strip() != "0":
                    manager.systemctl("thaw", manager.unit("terminal", identifier), timeout=1)
                    if frozen(group) or (group / "cgroup.freeze").read_text().strip() != "0":
                        time.sleep(.05)
                        continue
            except FileNotFoundError:
                current, _ = manager.scope_info("terminal", identifier)
                if current is not None:
                    raise
        if record.get("pane"):
            panes = manager.live()
            if panes is None:
                raise RuntimeError("Could not verify the terminal input gate")
            pane = panes.get(identifier)
            if pane and not pane[1] and list(pane[2:4]) == record["pane"]:
                result = manager.tmux("select-pane", "-e", "-t", "=" + identifier + ":")
                if result.returncode:
                    raise RuntimeError("Could not reopen terminal input")
        intent.unlink(missing_ok=True)
        return
    raise RuntimeError("Could not verify terminal thaw")


def collect(manager, identifier, record, row, deadline):
    """Terminate only the shell that was rechecked inside the frozen cgroup."""
    if not row or row[0] or row[1] or row[4] or (manager.store / "frozen-terminal.json").exists():
        return False
    state, identity = evidence(manager, identifier, row)
    if (state != "IDLE" or input_retention(manager, identifier, identity)
            or pending_input(row[3]) or escaped_processes(identity, row[2])):
        return False
    mark, _, _ = identity
    group, instance = manager.scope_info("terminal", identifier)
    if group is None or not instance or frozen(group):
        return False
    pidfd = os.pidfd_open(mark.pid)
    try:
        manager.write_json(manager.store / "frozen-terminal.json",
                           {"id": identifier, "instance": instance, "pane": list(row[2:4]),
                            "worker": os.environ["INVOCATION_ID"]})
        result = manager.tmux("select-pane", "-d", "-t", "=" + identifier + ":")
        if result.returncode:
            return False
        result = manager.systemctl("freeze", manager.unit("terminal", identifier), timeout=2)
        if result.returncode or not frozen(group):
            return False
        live = manager.live()
        if (live is None or live.get(identifier) != (*row[:4], True) or pending_input(row[3])
                or input_retention(manager, identifier, identity)
                or escaped_processes(identity, row[2])
                or evidence(manager, identifier, row, frozen=True) != ("IDLE", identity)
                or manager.scope_info("terminal", identifier) != (group, instance)):
            return False
        manager.save_history(identifier)
        if (not frozen(group) or time.monotonic() >= deadline or pending_input(row[3])
                or input_retention(manager, identifier, identity)
                or escaped_processes(identity, row[2])
                or evidence(manager, identifier, row, frozen=True) != ("IDLE", identity)):
            return False
        signal.pidfd_send_signal(pidfd, signal.SIGKILL)
    finally:
        os.close(pidfd)
        thaw(manager)
    record.update(cwd=mark.cwd, environment=mark.environment, saved=True,
                  exit="released", history_final=True)
    return True


def thaw_explicit(manager, invocation=None):
    path = manager.store / "explicit-terminal-guard.json"
    state = manager.read_json(path)
    if state is None or invocation is not None and state["worker"] != invocation:
        return
    for identifier, record in state["terminals"].items():
        group, instance = manager.scope_info("terminal", identifier)
        if group is not None and instance == record["instance"]:
            if (group / "cgroup.freeze").read_text().strip() != "0":
                if manager.systemctl("thaw", manager.unit("terminal", identifier)).returncode or frozen(group):
                    raise RuntimeError(f"Could not release terminal {identifier}")
        live = manager.live()
        if live is None:
            if group is None or manager.scope("backend") == set():
                continue
            raise RuntimeError("Could not verify the terminal input gate")
        row = live.get(identifier)
        if row and not row[1] and list(row[2:4]) == record["pane"] and row[4]:
            result = manager.tmux("select-pane", "-e", "-t", "=" + identifier + ":")
            if result.returncode:
                raise RuntimeError(f"Could not release input for terminal {identifier}")
    path.unlink()


def idle_shell(manager, identifier, row, *, is_frozen=False):
    task, identity = evidence(manager, identifier, row, frozen=is_frozen)
    if task != "IDLE":
        return task, None
    try:
        if pending_input(row[3]) or escaped_processes(identity, row[2]):
            return "UNKNOWN", None
    except OSError:
        return "UNKNOWN", None
    return task, identity


class TerminalRiskChanged(RuntimeError):
    """The stop cannot continue using the previous idle evidence."""


@contextmanager
def guard_idle(manager, live, identifiers):
    """Keep positively idle shells frozen from validation until they are signalled."""
    guarded = {}
    saved = {}
    path = manager.store / "explicit-terminal-guard.json"
    invocation = os.environ.get("INVOCATION_ID")
    if identifiers and not invocation:
        raise RuntimeError("Idle terminal stop requires a supervised worker")
    thaw_explicit(manager)

    def verify():
        current = manager.live()
        for identifier, (row, identity, group, instance, _) in guarded.items():
            latest = current.get(identifier) if current is not None else None
            if (not latest or latest[1:] != (*row[1:4], True)
                    or manager.scope_info("terminal", identifier) != (group, instance)
                    or not frozen(group)
                    or idle_shell(manager, identifier, row, is_frozen=True) != ("IDLE", identity)):
                raise TerminalRiskChanged(f"Terminal risk changed: {identifier}")

    def terminate():
        verify()
        for _, _, _, _, fd in guarded.values():
            signal.pidfd_send_signal(fd, signal.SIGKILL)

    try:
        for identifier in identifiers:
            row = live.get(identifier)
            task, identity = idle_shell(manager, identifier, row)
            group, instance = manager.scope_info("terminal", identifier)
            if task != "IDLE" or not row or row[4] or group is None or frozen(group):
                raise TerminalRiskChanged(f"Terminal risk changed: {identifier}")
            fd = os.pidfd_open(identity[0].pid)
            guarded[identifier] = (row, identity, group, instance, fd)
            saved[identifier] = {"instance": instance, "pane": list(row[2:4])}
            manager.write_json(path, {"worker": invocation, "terminals": saved})
            if (manager.tmux("select-pane", "-d", "-t", "=" + identifier + ":").returncode
                    or manager.systemctl("freeze", manager.unit("terminal", identifier), timeout=2).returncode):
                raise TerminalRiskChanged(f"Could not guard idle terminal: {identifier}")
        verify()
        yield terminate
    finally:
        for _, _, _, _, fd in guarded.values():
            os.close(fd)
        if saved:
            thaw_explicit(manager, invocation)
