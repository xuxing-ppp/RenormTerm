"""Bind project actions to the foreground client that received the key."""

from contextlib import contextmanager
import errno
import fcntl
import os
import pty
import re
import select
import signal
import socket
import termios
import time
import tty

_TITLE = re.compile(rb"\x1b\](?:0|2);([^\x07\x1b]*)(\x07|\x1b\\)")

# Dedicated internal keys. The generated Zellij bindings make them no-ops in
# every mode except the Layout submenu, so a delayed response is harmless.
RESIZE_APPROVE = b"\x1b[24;5~"   # Ctrl-F12
RESIZE_CANCEL = b"\x1b[24;7~"    # Ctrl-Alt-F12
# Zellij normally restores these on exit. A failed or killed client cannot, so
# reset the modes we may have enabled before returning the terminal to the shell.
TERMINAL_RESET = (b"\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1015l"
                  b"\x1b[?1004l\x1b[?2004l\x1b[?1049l\x1b[?25h")


def resize_handoff(request, pending):
    if not pending:
        return None
    return {b"presize": RESIZE_APPROVE, b"pcancel": RESIZE_CANCEL}.get(request)


class TitleFilter:
    """Replace the Zellij session title with the project's display title."""

    MARKERS = (b"\x1b]0;", b"\x1b]2;")

    def __init__(self, session=None, title=None):
        self.prefix = os.fsencode(session) if session else None
        self.title = os.fsencode(title) if title else None
        self.pending = b""

    def feed(self, data):
        if not self.prefix or not self.title:
            return data
        data = self.pending + data
        self.pending = b""
        hold = None
        for marker in self.MARKERS:
            start = 0
            while True:
                index = data.find(marker, start)
                if index < 0:
                    break
                rest = data[index + len(marker):]
                complete = rest.find(b"\x07") >= 0 or rest.find(b"\x1b\\") >= 0
                if not complete:
                    hold = index
                    break
                start = index + 1
        if hold is None:
            for marker in self.MARKERS:
                for size in range(1, len(marker)):
                    if data.endswith(marker[:size]):
                        hold = len(data) - size
                        break
                if hold is not None:
                    break
        if hold is not None:
            data, self.pending = data[:hold], data[hold:]
        return _TITLE.sub(self._replace, data)

    def _replace(self, match):
        payload = match.group(1)
        if payload == self.prefix or payload.startswith(self.prefix + b" | "):
            return b"\x1b]2;" + self.title + b"\x07"
        return match.group(0)


# Kept beside the control protocol so its keys stay in sync with the shared
# registry; tests/project-unit.py checks both.
PROJECT_KEYS = {
    b"folder": b"wb", b"recent": b"wp", b"close": b"wc",
}


def write_all(fd, value):
    while value:
        value = value[os.write(fd, value):]


class Client:
    def __init__(self, argv, env, cwd, session=None, title=None):
        self.input = 0
        self.output = 1
        self.title_filter = TitleFilter(session, title)
        self.settings = termios.tcgetattr(self.input)
        self.winsize = fcntl.ioctl(self.input, termios.TIOCGWINSZ, b"\0" * 8)
        self.pid, self.master = pty.fork()
        if not self.pid:
            try:
                fcntl.ioctl(0, termios.TIOCSWINSZ, self.winsize)
                os.chdir(cwd)
                os.execvpe(str(argv[0]), list(map(str, argv)), env)
            except OSError as error:
                print(f"renorm: {error}", flush=True)
                os._exit(1)
        self.status = None
        self.startup_input = False
        # Zellij only emits the session title when the session is created, so
        # present it again for every attach (detach/reconnect and SSH clients).
        if self.title_filter.title:
            write_all(self.output, b"\x1b]2;" + self.title_filter.title + b"\x07")

    @contextmanager
    def terminal_mode(self):
        previous = signal.signal(signal.SIGWINCH, self.resize)
        try:
            tty.setraw(self.input)
            yield
        finally:
            signal.signal(signal.SIGWINCH, previous)
            termios.tcsetattr(self.input, termios.TCSADRAIN, self.settings)

    def drain_startup(self):
        while select.select([self.master], [], [], 0)[0]:
            try:
                output = os.read(self.master, 65536)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                output = b""
            if not output:
                raise RuntimeError("The workspace client exited during startup")
            write_all(self.output, self.title_filter.feed(output))
        if select.select([self.input], [], [], 0)[0]:
            payload = os.read(self.input, 65536)
            if not payload:
                raise RuntimeError("The project client terminal disconnected")
            self.startup_input = True
            write_all(self.master, payload)

    def wait(self, control, prefix):
        resize_pending = False
        with self.terminal_mode():
            while self.status is None:
                ready, _, _ = select.select([self.master, self.input, control], [], [])
                if self.master in ready:
                    try:
                        output = os.read(self.master, 65536)
                    except OSError as error:
                        if error.errno != errno.EIO:
                            raise
                        output = b""
                    if not output:
                        break
                    write_all(self.output, self.title_filter.feed(output))
                if self.input in ready:
                    payload = os.read(self.input, 65536)
                    if not payload:
                        raise RuntimeError("The project client terminal disconnected")
                    # Any user input supersedes an in-flight pane-resize check.
                    if resize_pending:
                        resize_pending = False
                    write_all(self.master, payload)
                if control in ready:
                    request = control.recv(8)
                    if request == b"detach":
                        # This is our unreaped direct child, so its PID cannot be reused.
                        os.kill(self.pid, signal.SIGTERM)
                        continue
                    if request == b"rzmark":
                        resize_pending = True
                        continue
                    if request in (b"presize", b"pcancel"):
                        key = resize_handoff(request, resize_pending)
                        if key is not None:
                            write_all(self.master, key)
                        resize_pending = False
                        continue
                    key = {
                        b"popup": b"\x1b[20~", b"left": b"\x1b[15~",
                        b"down": b"\x1b[17~", b"up": b"\x1b[18~",
                        b"right": b"\x1b[21~", b"zoom": b"\x1b[23~",
                        b"rzpane": b"lS",
                        **PROJECT_KEYS,
                    }.get(request)
                    if key is not None:
                        if request == b"rzpane":
                            resize_pending = True
                        write_all(self.master, prefix + key)
            _, self.status = os.waitpid(self.pid, 0)
            return os.waitstatus_to_exitcode(self.status)


    def resize(self, *_):
        size = fcntl.ioctl(self.input, termios.TIOCGWINSZ, b"\0" * 8)
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, size)

    def close(self):
        interrupted = self.status is None
        os.close(self.master)
        if self.status is None:
            # Closing the only master delivers SIGHUP to our foreground child.
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                pid, status = os.waitpid(self.pid, os.WNOHANG)
                if pid:
                    self.status = status
                    break
                time.sleep(.02)
            else:
                os.kill(self.pid, signal.SIGKILL)
                _, self.status = os.waitpid(self.pid, 0)
        if interrupted or os.waitstatus_to_exitcode(self.status) != 0:
            try:
                write_all(self.output, TERMINAL_RESET)
            except OSError:
                pass
