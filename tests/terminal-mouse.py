#!/usr/bin/env python3
"""PTY regression: real RenormTerm Neovim terminal mouse transitions."""

import errno
import fcntl
import json
import os
import pty
import select
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = Path(os.environ.get("RENORM_DATA", Path.home() / ".local/share/renormterm/runtime"))


def nvim_executable():
    wrapper = RUNTIME / "commands/nvim"
    if wrapper.is_file() and os.access(wrapper, os.X_OK):
        return str(wrapper)
    return shutil.which("nvim")


NVIM = nvim_executable()

PROBE_ON = """\
import os, tty
log = open(os.environ["PROBE_LOG"], "ab", buffering=0)
tty.setraw(0)
os.write(1, b"\\x1b[?1002h\\x1b[?1006h")
log.write(b"READY\\n")
while True:
    data = os.read(0, 4096)
    if not data:
        break
    log.write(b"DATA " + data.hex().encode() + b"\\n")
"""
PROBE_OFF = """\
import os, tty
log = open(os.environ["PROBE_LOG"], "ab", buffering=0)
tty.setraw(0)
log.write(b"READY\\n")
while True:
    data = os.read(0, 4096)
    if not data:
        break
    log.write(b"DATA " + data.hex().encode() + b"\\n")
"""

STATE = r"""
vim.json.encode((function()
  local mode = vim.api.nvim_get_mode().mode
  local buf = vim.api.nvim_get_current_buf()
  local wins = {}
  for _, win in ipairs(vim.api.nvim_tabpage_list_wins(0)) do
    local b = vim.api.nvim_win_get_buf(win)
    local p = vim.api.nvim_win_get_position(win)
    wins[#wins + 1] = {win=win, buf=b, bt=vim.bo[b].buftype,
      native=vim.b[b].renorm_native == true, browsing=vim.b[b].renorm_browsing == true,
      row=p[1], col=p[2], width=vim.api.nvim_win_get_width(win),
      height=vim.api.nvim_win_get_height(win)}
  end
  return {mode=mode, mode_short=vim.fn.mode(1), buf=buf, file=vim.fn.fnamemodify(
    vim.api.nvim_buf_get_name(buf), ':t'), bt=vim.bo[buf].buftype,
    browsing=vim.b[buf].renorm_browsing == true, wins=wins}
end)())
"""


class Nvim:
    def __init__(self, mouse_on):
        self.dir = Path(tempfile.mkdtemp(prefix="rt-terminal-mouse-", dir="/private/tmp" if host_darwin() else "/tmp"))
        self.sock = str(Path("/private/tmp" if host_darwin() else "/tmp") / f"rt-tm-{os.getpid()}-{uuid.uuid4().hex[:6]}.sock")
        self.log = self.dir / "probe.log"
        probe = self.dir / "probe.py"
        probe.write_text(PROBE_ON if mouse_on else PROBE_OFF)
        wrapper = self.dir / "probe_shell"
        wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {probe}\n")
        wrapper.chmod(stat.S_IRWXU)
        (self.dir / "ws").mkdir()
        # The standalone probe has no execution plan. Never use the caller's.
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("TMUX", "ZELLIJ_", "NVIM_LISTEN_"))
               and key not in ("NVIM", "ZELLIJ", "RENORM_ENTRY", "RENORM_STATE", "RENORM_PLAN")}
        env.update({
            # This PTY records output but cannot answer terminal color queries.
            "NVIM_NOTTYFAST": "1",
            "TERM": "xterm-256color", "NVIM_APPNAME": "renormterm/nvim",
            "RENORM_ROOT": str(ROOT), "RENORM_CONFIG": str(ROOT / "config/nvim"),
            "RENORM_DATA": str(RUNTIME),
            "RENORM_CACHE": str(self.dir / "cache"), "RENORM_WORKSPACE": "renormterm-mouse-test",
            "RENORM_WORKSPACE_STATE": str(self.dir / "ws"), "RENORM_PROJECT_ROOT": str(self.dir),
            "RENORM_PYTHON": sys.executable, "SHELL": str(wrapper),
            "NVIM_LOG_FILE": str(self.dir / "nvim.log"), "XDG_CONFIG_HOME": str(self.dir / "config"),
            "XDG_DATA_HOME": str(self.dir / "data"), "XDG_STATE_HOME": str(self.dir / "xdg-state"),
            "XDG_CACHE_HOME": str(self.dir / "xdg-cache"), "PROBE_LOG": str(self.log),
        })
        self.output = bytearray()
        self.closed = False
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 36, 120, 0, 0))
                os.chdir(self.dir)
                os.execvpe(NVIM, [NVIM, "--cmd", "set background=dark", "-u",
                                  str(ROOT / "config/nvim/init.lua"), "--listen", self.sock], env)
            finally:
                os._exit(127)
        os.set_inheritable(self.fd, False)
        threading.Thread(target=self._read, daemon=True).start()
        try:
            self.wait(lambda: self.ready(), "Neovim RPC started", timeout=10)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if self.rpc("1+1") == "2":
                    break
                time.sleep(.1)
            else:
                raise AssertionError("Neovim did not start")
            time.sleep(.6)
            alpha = self.dir / "alpha.txt"
            alpha.write_text("\n".join(f"alpha line {i:02d}" for i in range(1, 100)) + "\n")
            self.cmd("edit " + str(alpha))
            self.cmd("lua require('renorm.terminals').action('terminal_right')")
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if self.log.exists() and b"READY" in self.log.read_bytes() and self.state()["mode"] == "t":
                    break
                time.sleep(.05)
            else:
                raise AssertionError("RenormTerm terminal probe did not start in Terminal mode")
            time.sleep(.3)
        except BaseException:
            self.close()
            raise

    def ready(self):
        return self.sock and os.path.exists(self.sock)

    def _read(self):
        while True:
            try:
                if not select.select([self.fd], [], [], .2)[0]:
                    if self.closed:
                        return
                    continue
                chunk = os.read(self.fd, 65536)
                if not chunk:
                    return
                self.output.extend(chunk)
            except OSError as error:
                if error.errno in (errno.EIO, errno.EBADF):
                    return
                raise

    def rpc(self, expr, timeout=3):
        proc = subprocess.Popen([NVIM, "--server", self.sock, "--remote-expr", expr],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        if proc.returncode:
            raise RuntimeError(err.strip() or expr)
        return out.rstrip("\n")

    def lua(self, code):
        return self.rpc("luaeval(" + json.dumps(code) + ")")

    def cmd(self, command):
        return self.lua("(function() vim.cmd(" + json.dumps(command) + "); return 1 end)()")

    def state(self):
        return json.loads(self.lua(STATE))

    def wait(self, probe, message, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if probe():
                return
            time.sleep(.05)
        raise AssertionError(message)

    def send(self, data, delay=.25):
        os.write(self.fd, data.encode() if isinstance(data, str) else data)
        time.sleep(delay)

    def click(self, row, col, press=True, release=True, delay=.3):
        if press:
            self.send(f"\x1b[<0;{col + 1};{row + 1}M", delay)
        if release:
            self.send(f"\x1b[<0;{col + 1};{row + 1}m", delay)

    def events(self):
        return [line[5:].decode() for line in self.log.read_bytes().splitlines() if line.startswith(b"DATA ")]

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            os.kill(self.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            os.waitpid(self.pid, 0)
        except ChildProcessError:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass
        try:
            os.unlink(self.sock)
        except FileNotFoundError:
            pass
        time.sleep(.15)
        shutil.rmtree(self.dir, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def host_darwin():
    return sys.platform == "darwin"


def points(n):
    state = n.state()
    terminal = next(w for w in state["wins"] if w["native"])
    editor = next(w for w in state["wins"] if w["bt"] == "")
    return terminal, editor, (terminal["row"] + 7, terminal["col"] + 10), (
        editor["row"] + 6, editor["col"] + 7)


def mouse_disabled():
    with Nvim(False) as n:
        _, _, tp, ep = points(n)
        n.click(*tp, release=False)
        assert n.state()["mode"] == "nt"
        assert n.state()["browsing"] is False, "a plain press must not start browsing"
        n.click(*tp, press=False)
        state = n.state()
        assert state["mode"] == "t" and state["browsing"] is False, state
        n.send("x")
        n.wait(lambda: n.events()[-1:] == ["78"], "typed command input did not reach the terminal program")

        n.send(b"\x1c\x0e", .4)
        state = n.state()
        assert state["mode"] == "nt" and state["browsing"] is True, state
        n.send("i", .3)
        state = n.state()
        assert state["mode"] == "t" and state["browsing"] is False, "keyboard resume regressed"

        # A click on an already focused Terminal-Normal terminal restores input,
        # including when browsing was entered deliberately from the keyboard.
        n.send(b"\x1c\x0e", .4)
        state = n.state()
        assert state["mode"] == "nt" and state["browsing"] is True, state
        n.click(*tp)
        state = n.state()
        assert state["mode"] == "t" and state["browsing"] is False, state
        n.send("d")
        n.wait(lambda: n.events()[-1:] == ["64"], "clicking a focused Terminal-Normal terminal did not restore input")

        # Leave a browsing terminal for another editor split, then click back.
        # Its old browsing flag must not block input recovery on the click.
        n.send(b"\x1c\x0e", .4)
        state = n.state()
        assert state["mode"] == "nt" and state["browsing"] is True, state
        n.click(*ep)
        state = n.state()
        assert state["file"] == "alpha.txt" and state["mode"] == "n", state
        terminal_win = next(w for w in state["wins"] if w["native"])
        assert terminal_win["browsing"] is True, "fixture should retain a stale inactive browsing flag"
        n.click(*tp, release=False)
        state = n.state()
        assert state["mode"] == "nt", state
        n.click(*tp, press=False)
        state = n.state()
        assert state["mode"] == "t" and state["browsing"] is False, state
        n.send("y")
        n.wait(lambda: n.events()[-1:] == ["79"], "input did not resume after clicking an inactive terminal")

        n.send(f"\x1b[<64;{tp[1] + 1};{tp[0] + 1}M", .45)
        state = n.state()
        assert state["mode"] == "nt" and state["browsing"] is True, "wheel browsing regressed"
        n.send("i", .3)
        assert n.state()["mode"] == "t"

        n.send(f"\x1b[<0;{tp[1] + 1};{tp[0] + 1}M", .25)
        n.send(f"\x1b[<32;{tp[1] + 5};{tp[0] + 1}M", .25)
        n.send(f"\x1b[<0;{tp[1] + 5};{tp[0] + 1}m", .3)
        state = n.state()
        assert state["mode"] in ("v", "s", "V", "S", "\x16", "\x13"), state
        assert state["browsing"] is True, state
        n.send(b"\x1b", .3)
        n.send("i", .3)
        assert n.state()["mode"] == "t"

        click = f"\x1b[<0;{tp[1] + 1};{tp[0] + 1}M\x1b[<0;{tp[1] + 1};{tp[0] + 1}m"
        n.send(click * 2, .5)
        state = n.state()
        assert state["mode"] in ("v", "s", "V", "S", "\x16", "\x13"), state
        assert state["browsing"] is True, state
        n.send(b"\x1b", .3)
        n.send("i", .3)
        assert n.state()["mode"] == "t"

        # Normal-mode keyboard split navigation keeps its existing behavior.
        n.send(b"\x1c\x0e", .4)
        assert n.state()["mode"] == "nt"
        n.send(b"\x17h", .4)
        state = n.state()
        assert state["file"] == "alpha.txt" and state["mode"] == "n", state
        n.send(b"\x17l", .6)
        state = n.state()
        assert state["mode"] == "t" and state["browsing"] is False, "keyboard return to terminal regressed"
        n.send("k")
        n.wait(lambda: n.events()[-1:] == ["6b"], "keyboard focus return did not restore input")


def mouse_enabled():
    with Nvim(True) as n:
        _, _, tp, ep = points(n)
        n.click(*tp)
        state = n.state()
        assert state["mode"] == "t" and len(n.events()) == 2, state
        n.send(b"\x1c\x0e", .4)
        state = n.state()
        assert state["mode"] == "nt" and state["browsing"] is True, state
        before = len(n.events())
        n.click(*tp)
        state = n.state()
        assert state["mode"] == "t" and state["browsing"] is False, state
        assert len(n.events()) == before, "restoring input must not forward the consumed click to the TUI"
        n.send("z")
        assert n.events()[-1] == "7a", "mouse-reporting TUI did not continue receiving keyboard input"
        n.send(f"\x1b[<64;{tp[1] + 1};{tp[0] + 1}M", .3)
        state = n.state()
        assert state["mode"] == "t" and n.events()[-1].startswith("1b5b3c3634"), "mouse-reporting TUI lost wheel"
        before = len(n.events())
        n.click(*ep)
        state = n.state()
        assert state["file"] == "alpha.txt" and state["mode"] == "n", state
        n.click(*tp, release=False)
        state = n.state()
        assert state["mode"] == "nt" and state["browsing"] is False, state
        n.click(*tp, press=False)
        state = n.state()
        assert state["mode"] == "t" and len(n.events()) == before, "first click into inactive TUI should only restore input"
        n.send("z")
        assert n.events()[-1] == "7a"


def main():
    if not NVIM:
        raise SystemExit("nvim is required")
    if not (RUNTIME / "lazy").is_dir():
        raise SystemExit(f"RenormTerm runtime is unavailable: {RUNTIME}")
    mouse_disabled()
    mouse_enabled()
    print("Native terminal mouse transitions passed.")


if __name__ == "__main__":
    main()
