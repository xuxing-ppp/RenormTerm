#!/usr/bin/env python3
"""Real-UI regression checks for the standalone rb browser."""

import fcntl
import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
NVIM = shutil.which("nvim")
assert NVIM, "nvim is required"
ENTER = b"\r"
ESCAPE = b"\x1b"
BACKSPACE = b"\x7f"
DOWN = b"\x1b[B"
UP = b"\x1b[A"
TRUE_VALUES = {"1", "true", "v:true", "True"}


class Harness:
    def __init__(self, mode="shell"):
        self.base = Path(tempfile.mkdtemp(prefix="rb-ui-", dir="/tmp"))
        self.base = Path(os.path.realpath(self.base))
        self.project = self.base / "project"
        (self.project / "sub").mkdir(parents=True)
        for name, content in {
            "alpha.txt": "alpha\n",
            "beta.q.txt": "beta\n",
            "sub/gamma.txt": "gamma\n",
            "trash-key.txt": "trash key\n",
            "trash-mouse.txt": "trash mouse\n",
        }.items():
            (self.project / name).write_text(content)
        home = self.base / "home"
        home.mkdir()
        for name in ("config", "data", "state", "cache", "run"):
            (self.base / name).mkdir(mode=0o700)
        self.result = self.base / "result"
        self.socket = self.base / "nvim.sock"
        self.log = self.base / "nvim.log"
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("XDG_", "RENORM_TEST_", "RENORM_BROWSE_", "RENORM_WORKSPACE"))
        }
        self.env.update({
            "HOME": str(home),
            "TERM": "xterm-256color",
            "XDG_CONFIG_HOME": str(self.base / "config"),
            "XDG_DATA_HOME": str(self.base / "data"),
            "XDG_STATE_HOME": str(self.base / "state"),
            "XDG_CACHE_HOME": str(self.base / "cache"),
            "XDG_RUNTIME_DIR": str(self.base / "run"),
            "RENORM_BROWSE_START": str(self.project),
            "RENORM_BROWSE_MODE": mode,
            "RENORM_BROWSE_RESULT": str(self.result),
            "NVIM_LOG_FILE": str(self.log),
        })
        self.env.pop("RENORM_ROOT", None)
        self.env.setdefault("RENORM_DATA", str(Path.home() / ".local/share/renormterm/runtime"))
        self.pid = None
        self.master = None
        self.output = bytearray()
        self.exit_code = None
        self.lock = threading.Lock()

    def start(self):
        pid, master = pty.fork()
        if pid == 0:
            try:
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
                os.chdir(self.project)
                argv = [
                    NVIM, "--listen", str(self.socket), "-i", "NONE", "-n",
                    "-u", str(ROOT / "config/nvim/init.lua"),
                    "-c", f"lua dofile('{ROOT / 'tests/browser-ui.lua'}')",
                ]
                os.execvpe(NVIM, argv, self.env)
            finally:
                os._exit(127)
        self.pid = pid
        self.master = master

        def drain():
            while True:
                try:
                    data = os.read(self.master, 65536)
                except OSError:
                    break
                if not data:
                    break
                with self.lock:
                    self.output.extend(data)
                    if len(self.output) > 262144:
                        del self.output[:-131072]

        self.reader = threading.Thread(target=drain, daemon=True)
        self.reader.start()

    def remote(self, expression):
        result = subprocess.run(
            [NVIM, "--server", str(self.socket), "--remote-expr", expression],
            env=self.env, capture_output=True, text=True, timeout=5,
        )
        if result.returncode != 0:
            raise RuntimeError((result.stderr or result.stdout).strip())
        return result.stdout

    def call(self, function, *args):
        code = f"{function}({','.join(json.dumps(arg) for arg in args)})"
        return self.remote("luaeval('" + code.replace("'", "''") + "')")

    def check(self, code):
        value = self.remote("luaeval('(" + code.replace("'", "''") + ") and 1 or 0')")
        return value.strip() in TRUE_VALUES

    def assert_call(self, function, *args):
        self.call(function, *args)

    def string(self, function, *args):
        return self.call(function, *args).strip()

    def columns(self):
        return int(self.remote("luaeval('vim.o.columns')").strip())

    def send(self, data):
        if isinstance(data, str):
            data = data.encode()
        os.write(self.master, data)

    def resize(self, columns, rows):
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))

    def wait(self, description, predicate, timeout=8):
        deadline = time.monotonic() + timeout
        last_error = None
        while time.monotonic() < deadline:
            if self.exit_code is not None:
                raise AssertionError(f"{description}: browser exited early ({self.exit_code})")
            try:
                if predicate():
                    return
            except Exception as error:
                last_error = error
            time.sleep(0.04)
        tail = bytes(self.output[-2000:]).decode("utf-8", "replace")
        raise AssertionError(f"{description} (last error: {last_error})\n{tail}")

    def wait_exit(self, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.exit_code is None:
                pid, status = os.waitpid(self.pid, os.WNOHANG)
                if pid:
                    self.exit_code = os.waitstatus_to_exitcode(status)
                    break
            time.sleep(0.04)
        if self.exit_code is None:
            raise AssertionError("browser did not exit")
        self.reader.join(timeout=1)
        return self.exit_code

    def cleanup(self):
        if self.master is not None:
            try:
                os.close(self.master)
            except OSError:
                pass
            self.master = None
        if self.pid is not None and self.exit_code is None:
            try:
                os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
            self.exit_code = -9
        shutil.rmtree(self.base, ignore_errors=True)


def select_path(harness, path):
    harness.wait("tree item visible " + path, lambda: harness.check(f'BUI_visible({json.dumps(path)})'))
    for _ in range(30):
        current = harness.string("BUI_current_path")
        if current == path:
            return
        harness.send("j")
        harness.wait("selection advances", lambda: harness.string("BUI_current_path") != current)
    raise AssertionError("could not select " + path)


def open_dialog(harness):
    harness.send("d")
    harness.wait("confirmation dialog", lambda: harness.check("BUI_is_dialog()"))
    harness.assert_call("BUI_assert_dialog_above")


def wait_dialog_closed(harness):
    harness.wait("dialog closed and list focused",
                 lambda: not harness.check("BUI_is_dialog()") and harness.check("BUI_list_normal()"))


def start_search(harness, text):
    harness.wait("list focused", lambda: harness.check("BUI_list_normal()"))
    harness.send("/")
    harness.wait("search input focused", lambda: harness.check("BUI_input_focused()"))
    harness.send(text)
    harness.wait("search active " + text,
                 lambda: harness.check(f"BUI_search_ready({json.dumps(text)})"))
    harness.assert_call("BUI_assert_search_text", text)


def wait_search_cleared(harness):
    harness.wait("search cleared and list focused", lambda: harness.check("BUI_search_cleared()"))
    harness.assert_call("BUI_assert_search_cleared")


def assert_exists(path, expected=True):
    assert (path.exists()) == expected, f"{path} exists={path.exists()} expected={expected}"


def navigation_checks(harness, root):
    sub = str(root / "sub")
    alpha = str(root / "alpha.txt")
    select_path(harness, sub)
    harness.send(".")
    harness.wait("browse here enters directory", lambda: harness.string("BUI_cwd") == sub)
    harness.send(BACKSPACE)
    harness.wait("browse parent returns", lambda: harness.string("BUI_cwd") == str(root))
    select_path(harness, sub)
    harness.send(".")
    harness.wait("browse here re-enters directory", lambda: harness.string("BUI_cwd") == sub)
    harness.send("R")
    harness.wait("reset returns to root", lambda: harness.string("BUI_cwd") == str(root))
    select_path(harness, alpha)
    open_dialog(harness)
    harness.send(ESCAPE)
    wait_dialog_closed(harness)
    assert_exists(Path(alpha))


def interaction_checks(harness):
    root = harness.project
    alpha = root / "alpha.txt"
    trash_key = root / "trash-key.txt"
    trash_mouse = root / "trash-mouse.txt"

    harness.send("/")
    harness.wait("search input focused", lambda: harness.check("BUI_input_focused()"))
    harness.send(ESCAPE)
    wait_search_cleared(harness)

    select_path(harness, str(alpha))
    open_dialog(harness)
    harness.assert_call("BUI_assert_dialog_above")
    harness.resize(100, 30)
    harness.wait("terminal resize applied", lambda: harness.columns() == 100)
    harness.assert_call("BUI_assert_dialog_above")
    harness.resize(120, 40)
    harness.wait("terminal resize restored", lambda: harness.columns() == 120)
    harness.assert_call("BUI_assert_dialog_above")

    # Default selection is Cancel.
    harness.send(ENTER)
    wait_dialog_closed(harness)
    assert_exists(alpha)
    harness.send("u")
    assert_exists(alpha)

    open_dialog(harness)
    harness.send(ESCAPE)
    wait_dialog_closed(harness)
    assert_exists(alpha)

    open_dialog(harness)
    harness.assert_call("BUI_dialog_click", "Cancel [c]")
    wait_dialog_closed(harness)
    assert_exists(alpha)

    harness.assert_call("BUI_install_linux_trash")

    select_path(harness, str(trash_key))
    open_dialog(harness)
    harness.send("y")
    wait_dialog_closed(harness)
    harness.wait("keyboard confirmation moved file", lambda: not trash_key.exists())
    harness.send("u")
    harness.wait("undo restored keyboard-trashed file", trash_key.exists)

    select_path(harness, str(trash_mouse))
    open_dialog(harness)
    harness.assert_call("BUI_dialog_click", "Move to Trash [y]")
    wait_dialog_closed(harness)
    harness.wait("mouse confirmation moved file", lambda: not trash_mouse.exists())
    harness.send("u")
    harness.wait("undo restored mouse-trashed file", trash_mouse.exists)

    # Punctuation and q stay editable; Backspace edits; Esc cancels search.
    start_search(harness, "beta.qx")
    harness.send(BACKSPACE)
    harness.wait("Backspace edits search text",
                 lambda: harness.check("BUI_search_ready('beta.q')"))
    harness.assert_call("BUI_assert_search_text", "beta.q")
    harness.send(ESCAPE)
    wait_search_cleared(harness)
    assert str(harness.string("BUI_cwd")) == str(root)
    navigation_checks(harness, root)

    # Search results select with arrow keys and Enter reveals in the tree.
    select_path(harness, str(alpha))
    start_search(harness, "txt")
    first = harness.string("BUI_current_path")
    harness.send(DOWN)
    harness.wait("Down changes selected result",
                 lambda: harness.string("BUI_current_path") != first)
    second = harness.string("BUI_current_path")
    harness.send(UP)
    harness.wait("Up restores first result", lambda: harness.string("BUI_current_path") == first)
    harness.send(DOWN)
    harness.wait("Down restores second result", lambda: harness.string("BUI_current_path") == second)
    harness.send(ENTER)
    wait_search_cleared(harness)
    harness.wait("Enter reveals selected result",
                 lambda: harness.string("BUI_current_path") == second)
    navigation_checks(harness, root)

    # Repeated searches and navigation, including directory reveal.
    sub = root / "sub"
    start_search(harness, "sub")
    harness.send(ENTER)
    wait_search_cleared(harness)
    harness.wait("directory result revealed", lambda: harness.string("BUI_current_path") == str(sub))
    harness.send(".")
    harness.wait("directory reveal can be entered",
                 lambda: harness.string("BUI_cwd") == str(sub))
    harness.send(BACKSPACE)
    harness.wait("browse parent after reveal", lambda: harness.string("BUI_cwd") == str(root))
    start_search(harness, "gamma")
    harness.send(ESCAPE)
    wait_search_cleared(harness)
    navigation_checks(harness, root)
    start_search(harness, "alpha.txt")
    harness.send(ENTER)
    wait_search_cleared(harness)
    harness.wait("alpha revealed", lambda: harness.string("BUI_current_path") == str(alpha))
    navigation_checks(harness, root)

    start_search(harness, "beta.q.txt")
    harness.send(ENTER)
    wait_search_cleared(harness)
    harness.send("q")
    code = harness.wait_exit()
    assert code == 0, f"q exit code {code}"
    assert harness.result.read_bytes() == b"cd\0" + str(root).encode() + b"\0"


def open_checks(harness):
    root = harness.project
    start_search(harness, "alpha.txt")
    harness.send(ENTER)
    wait_search_cleared(harness)
    harness.send("o")
    code = harness.wait_exit()
    assert code == 0, f"o exit code {code}"
    assert harness.result.read_bytes() == b"open\0" + str(root).encode() + b"\0"


def cancel_checks(harness):
    start_search(harness, "alpha")
    harness.send(ESCAPE)
    wait_search_cleared(harness)
    harness.send(ESCAPE)
    code = harness.wait_exit()
    assert code == 0, f"cancel exit code {code}"
    assert not harness.result.exists(), "cancelled browser wrote a result"


def folder_checks(harness):
    root = harness.project
    sub = root / "sub"
    select_path(harness, str(sub))
    harness.send(".")
    harness.wait("folder browser enters directory", lambda: harness.string("BUI_cwd") == str(sub))
    harness.send("o")
    code = harness.wait_exit()
    assert code == 0, f"folder exit code {code}"
    assert harness.result.read_bytes() == b"open\0" + str(sub).encode() + b"\0"


def run_scenario(name, checks, mode="shell"):
    harness = Harness(mode)
    try:
        harness.start()
        harness.wait("browser ready", lambda: harness.check("BUI_ready()"))
        checks(harness)
    except Exception:
        try:
            if harness.exit_code is None:
                pid, status = os.waitpid(harness.pid, os.WNOHANG)
                if pid:
                    harness.exit_code = os.waitstatus_to_exitcode(status)
        except ChildProcessError:
            pass
        sys.stderr.write(f"Browser UI scenario failed: {name}\n")
        raise
    finally:
        harness.cleanup()
    print(f"Browser UI {name} checks passed.")


if __name__ == "__main__":
    run_scenario("interaction", interaction_checks)
    run_scenario("open", open_checks)
    run_scenario("cancel", cancel_checks)
    run_scenario("folder", folder_checks, mode="folder")
