"""Process identity used to verify owned clients and scopes."""

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys
import time


class RiskChanged(RuntimeError):
    """The verified process state changed before an operation completed."""


@dataclass(frozen=True)
class Process:
    state: str
    parent: int
    group: int
    session: int
    tty: int
    foreground: int
    start: str


def _darwin_process(pid):
    numeric = int(pid)
    if numeric < 1:
        raise ProcessLookupError(pid)
    result = subprocess.run(
        ["/bin/ps", "-p", str(numeric), "-o", "state=", "-o", "lstart="],
        capture_output=True, text=True, env=dict(os.environ, LC_ALL="C"), timeout=15,
    )
    if result.returncode == 1 and not result.stdout.strip() and not result.stderr.strip():
        raise ProcessLookupError(pid)
    result.check_returncode()
    try:
        state, start = result.stdout.strip().split(maxsplit=1)
    except ValueError as error:
        raise RuntimeError(f"Could not parse process state for {pid}") from error
    return Process(state[0], 0, 0, 0, 0, 0, start)


def _linux_process(pid):
    fields = (Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
    state, parent, group, session, tty, foreground = fields[:6]
    return Process(state, int(parent), int(group), int(session), int(tty), int(foreground), fields[19])


def process(pid):
    if sys.platform == "darwin":
        return _darwin_process(pid)
    return _linux_process(pid)


def start_epoch(identity):
    """Return the epoch start time represented by a verified process identity."""
    if sys.platform == "darwin":
        normalized = " ".join(identity.start.split())
        return time.mktime(time.strptime(normalized, "%a %b %d %H:%M:%S %Y"))
    ticks = int(identity.start)
    for line in Path("/proc/stat").read_text().splitlines():
        if line.startswith("btime "):
            return int(line.split()[1]) + ticks / os.sysconf("SC_CLK_TCK")
    raise RuntimeError("Could not read /proc/stat boot time")


def boot_id():
    """Identify the current boot session using the platform interface."""
    if sys.platform == "darwin":
        result = subprocess.run(
            ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"],
            capture_output=True, text=True, timeout=15,
        )
        result.check_returncode()
        value = result.stdout.strip()
        if not value:
            raise RuntimeError("Could not identify the current macOS boot")
        return value
    value = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if not value:
        raise RuntimeError("Could not identify the current Linux boot")
    return value
