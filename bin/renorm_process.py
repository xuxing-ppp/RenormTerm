"""Process identity used to verify owned clients and scopes."""

from dataclasses import dataclass
from pathlib import Path


class RiskChanged(RuntimeError):
    """The verified process state changed before an operation completed."""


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
