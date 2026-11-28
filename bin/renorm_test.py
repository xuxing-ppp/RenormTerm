"""Test resource entry points shared by the CLI and host tests."""

import errno
import fcntl
import os
import pty
import select
import signal
import struct
import termios
from tempfile import TemporaryDirectory

import renorm_platform as host


def isolated_directory():
    return TemporaryDirectory(prefix="rt-session-", dir="/private/tmp" if host.DARWIN else "/tmp")


# The scope supervisor and ownership records are Linux-specific. The portable
# session test instead owns private sockets and its direct PTY children.
from renorm_test_linux import current, description, environment, reap, slice_name, supervise, worker


class Frontend:
    def __init__(self, argv, env, cwd=None):
        self.pid, self.fd = pty.fork()
        self.status = None
        if not self.pid:
            try:
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
                if cwd is not None:
                    os.chdir(cwd)
                os.execvpe(argv[0], argv, env)
            finally:
                os._exit(127)
        os.set_inheritable(self.fd, False)
        self.output = b""

    def drain(self):
        if self.fd is not None and select.select([self.fd], [], [], 0)[0]:
            try:
                self.output = (self.output + os.read(self.fd, 65536))[-8192:]
            except OSError as error:
                if error.errno != errno.EIO:
                    raise

    def exited(self):
        if self.status is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.status = os.waitstatus_to_exitcode(status)
        return self.status is not None

    def disconnect(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def cleanup(self):
        self.disconnect()
        if not self.exited():
            # This child has not been reaped, so its PID cannot be recycled.
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
