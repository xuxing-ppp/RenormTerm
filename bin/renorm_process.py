"""Process identity used to verify owned clients and scopes."""

from dataclasses import dataclass
import os
from pathlib import Path
import re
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


def valid_start(value):
    """Return whether a stored process start identity has the platform format."""
    if not isinstance(value, str) or not value.strip():
        return False
    if sys.platform == "darwin":
        try:
            time.strptime(" ".join(value.split()), "%a %b %d %H:%M:%S %Y")
        except ValueError:
            return False
        return True
    return re.fullmatch(r"[0-9]+", value) is not None


_BOOT_UUID = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def valid_boot_id(value):
    """Return whether a boot ID has the canonical UUID format."""
    return isinstance(value, str) and _BOOT_UUID.fullmatch(value) is not None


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
        if not valid_boot_id(value):
            raise RuntimeError(f"Invalid macOS boot UUID: {value}")
        return value
    value = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if not value:
        raise RuntimeError("Could not identify the current Linux boot")
    if not valid_boot_id(value):
        raise RuntimeError(f"Invalid Linux boot UUID: {value}")
    return value
