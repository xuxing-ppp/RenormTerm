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
        for directory in ("alpha-dir", "beta.dir"):
            (self.project / directory).mkdir()
            (self.project / directory / "inside.txt").write_text("inside\n")
        for directory in ("RenormTerm/child-one", "RenormTerm/child-two/deep",
                          "other/RenormTerm-tools"):
            (self.project / directory).mkdir(parents=True)
            (self.project / directory / "inside.txt").write_text("inside\n")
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
            "NVIM_NOTTYFAST": "1",  # The test PTY cannot answer color queries.
            "XDG_CONFIG_HOME": str(self.base / "config"),
            "XDG_DATA_HOME": str(self.base / "data"),
            "XDG_STATE_HOME": str(self.base / "state"),
            "XDG_CACHE_HOME": str(self.base / "cache"),
            "XDG_RUNTIME_DIR": str(self.base / "run"),
            "NVIM_LOG_FILE": str(self.log),
        })
        self.env.setdefault("RENORM_DATA", str(Path.home() / ".local/share/renormterm/runtime"))
        if mode == "sidebar":
            state = self.base / "state"
            (state / "renormterm").mkdir()
            (state / "layout.json").write_text(json.dumps({
                "version": 3, "tabs": [], "files": [], "tree": {"visible": True},
            }) + "\n")
            (state / "terminals.json").write_text("[]\n")
            (state / "renormterm/execution-plan.json").write_text(json.dumps(dict(
                schema=6, tools={}, commands={}, aliases={}, features={}, components={},
                configured_features={}, configured_components={}, reasons={})))
            self.env.update({
                "RENORM_WORKSPACE": "test",
                "RENORM_WORKSPACE_STATE": str(state),
                "RENORM_STATE": str(state / "renormterm"),
                "RENORM_CACHE": str(self.base / "cache/renormterm"),
                "RENORM_TEST_FIXTURE": "1",
                "RENORM_ENTRY": str(ROOT / "tests/workspace-ui.sh"),
                "RENORM_ROOT": str(ROOT),
                "NVIM_APPNAME": "renormterm/nvim",
            })
        else:
            self.env.update({
                "RENORM_BROWSE_START": str(self.project),
                "RENORM_BROWSE_MODE": mode,
                "RENORM_BROWSE_RESULT": str(self.result),
            })
            self.env.pop("RENORM_ROOT", None)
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
        # Closing a PTY while its drain thread blocks in read hangs on macOS.
        if self.pid is not None and self.exit_code is None:
            try:
                os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
            self.exit_code = -9
        if self.master is not None:
            if hasattr(self, "reader"):
                self.reader.join(timeout=2)
            os.close(self.master)
            self.master = None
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


def context_checks(harness):
    root = harness.project
    alpha = root / "alpha.txt"
    sub = root / "sub"

    def choose(path, label):
        harness.wait("item visible", lambda: harness.check(f'BUI_visible({json.dumps(str(path))})'))
        harness.assert_call("BUI_right_click", str(path))
        harness.wait("menu visible", lambda: harness.check('vim.bo.ft == "renorm_context_menu"'))
        harness.assert_call("BUI_choose", label)

    def answer(value):
        harness.wait("input above file list", lambda: harness.check(
            'vim.bo.ft == "snacks_input" and vim.fn.mode() == "i"'))
        harness.assert_call("BUI_answer", value)

    header = harness.string("BUI_header")
    assert all(label in header for label in ("q cd", "o open project", "Esc cancel",
               "a New File", "A New Folder", "m move", "r rename")), header
    harness.resize(32, 22)
    harness.wait("short toolbar", lambda: "A dir" in harness.string("BUI_header"))
    assert "a file" in harness.string("BUI_header")
    harness.resize(48, 24)
    harness.wait("compact toolbar", lambda: "A folder" in harness.string("BUI_header"))
    assert "a file" in harness.string("BUI_header")
    harness.resize(120, 40)
    harness.wait("full toolbar", lambda: "a New File" in harness.string("BUI_header"))

    # A right-click on a selected source used to silently move it to itself.
    select_path(harness, str(alpha))
    harness.send(b"\t")
    harness.wait("one selection", lambda: harness.string("BUI_selection_count") == "1")
    choose(alpha, "Move")
    answer("sub")
    moved = sub / alpha.name
    harness.wait("file moved into existing directory", moved.is_file)
    assert not alpha.exists() and moved.read_text() == "alpha\n"
    harness.wait("selection cleared", lambda: harness.string("BUI_selection_count") == "0")
    choose(moved, "Move")
    answer(str(root / "beta.q.txt"))
    harness.wait("replace confirmation", lambda: harness.check("BUI_is_dialog()"))
    harness.send("n")
    wait_dialog_closed(harness)
    assert moved.is_file() and (root / "beta.q.txt").read_text() == "beta\n"
    choose(moved, "Rename")
    answer("new name.txt")
    renamed = sub / "new name.txt"
    harness.wait("renamed", renamed.is_file)
    choose(renamed, "Move")
    answer(str(alpha))
    harness.wait("moved back to full path", alpha.is_file)
    assert not renamed.exists()
    harness.assert_call("BUI_toolbar_click", "a New File")
    answer("new.txt")
    harness.wait("toolbar file", (root / "new.txt").is_file)
    harness.assert_call("BUI_toolbar_click", "A New Folder")
    answer("directory")
    harness.wait("toolbar folder", (root / "directory").is_dir)
    choose(sub, "New Folder")
    answer("destination")
    destination = sub / "destination"
    harness.wait("menu folder", destination.is_dir)
    choose(sub, "New File")
    answer("one.txt")
    first = sub / "one.txt"
    harness.wait("menu file", first.is_file)
    choose(sub, "Browse Here")
    harness.wait("menu enters folder", lambda: harness.string("BUI_cwd") == str(sub))
    select_path(harness, str(sub / "gamma.txt"))
    harness.send(b"\t\t")
    harness.wait("two selections", lambda: harness.string("BUI_selection_count") == "2")
    choose(first, "Move")
    answer(str(destination))
    harness.wait("move confirmation", lambda: harness.check('BUI_is_dialog() and vim.bo.ft ~= "snacks_input"'))
    harness.send("y")
    harness.wait("both items moved", lambda: (destination / "one.txt").exists()
                 and (destination / "gamma.txt").exists())
    assert not first.exists() and not (sub / "gamma.txt").exists()
    choose(destination, "Reset to Initial Root")
    harness.wait("menu returns to root", lambda: harness.string("BUI_cwd") == str(root))
    choose(sub, "Open as Project")
    assert harness.wait_exit() == 0
    assert harness.result.read_bytes() == b"open\0" + str(sub).encode() + b"\0"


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

    # Normal browsing keeps files and directories.
    harness.wait("normal tree shows a file", lambda: harness.check(f'BUI_visible({json.dumps(str(alpha))})'))
    harness.wait("normal tree shows a directory",
                 lambda: harness.check(f'BUI_visible({json.dumps(str(root / "sub"))})'))

    # Search matches directory basenames, not the full tree paths.
    renormterm = root / "RenormTerm"
    renormterm_child = renormterm / "child-one"
    renormterm_deep = renormterm / "child-two"
    renormterm_other = root / "other/RenormTerm-tools"
    start_search(harness, "RenormTerm")
    harness.wait("matching directory basename is found",
                 lambda: harness.check(f'BUI_visible({json.dumps(str(renormterm))})'))
    harness.wait("independent matching directory is found",
                 lambda: harness.check(f'BUI_visible({json.dumps(str(renormterm_other))})'))
    harness.wait("ancestor directory is retained for context",
                 lambda: harness.check(f'BUI_visible({json.dumps(str(root / "other"))})'))
    harness.wait("nonmatching child is not included",
                 lambda: not harness.check(f'BUI_visible({json.dumps(str(renormterm_child))})'))
    harness.wait("nonmatching deep child is not included",
                 lambda: not harness.check(f'BUI_visible({json.dumps(str(renormterm_deep))})'))
    assert harness.string("BUI_result_text", str(renormterm)) == "RenormTerm"
    assert harness.string("BUI_result_text", str(renormterm_other)) == "RenormTerm-tools"
    harness.send(ESCAPE)
    harness.wait("Esc from input preserves the basename search",
                 lambda: harness.check("BUI_filtered_search('RenormTerm')"))
    harness.send(ESCAPE)
    wait_search_cleared(harness)

    # Active searches show directories only; Esc from input keeps filter/results.
    alpha_dir = root / "alpha-dir"
    alpha_dir_inside = alpha_dir / "inside.txt"
    start_search(harness, "alpha")
    harness.wait("search results are directories",
                 lambda: harness.check("BUI_all_results_directories()"))
    harness.wait("directory matches search",
                 lambda: harness.check(f'BUI_visible({json.dumps(str(alpha_dir))})'))
    harness.wait("file is excluded from search",
                 lambda: not harness.check(f'BUI_visible({json.dumps(str(alpha))})'))
    harness.send(ESCAPE)
    harness.wait("Esc from input preserves the filtered list",
                 lambda: harness.check("BUI_filtered_search('alpha')"))
    harness.assert_call("BUI_assert_filtered_search", "alpha")
    harness.send(ESCAPE)
    wait_search_cleared(harness)
    harness.wait("ordinary browsing returns files",
                 lambda: harness.check(f'BUI_visible({json.dumps(str(alpha))})'))

    # q and punctuation remain editable; "/" re-edits the preserved query.
    beta_dir = root / "beta.dir"
    start_search(harness, "beta.dirq")
    harness.send(BACKSPACE)
    harness.wait("Backspace edits search text",
                 lambda: harness.check("BUI_search_ready('beta.dir')"))
    harness.assert_call("BUI_assert_search_text", "beta.dir")
    harness.wait("edited query shows a directory",
                 lambda: harness.check(f'BUI_visible({json.dumps(str(beta_dir))})'))
    harness.wait("edited query excludes the matching file",
                 lambda: not harness.check(f'BUI_visible({json.dumps(str(root / "beta.q.txt"))})'))
    harness.send(ESCAPE)
    harness.wait("Esc from input keeps the edited query",
                 lambda: harness.check("BUI_filtered_search('beta.dir')"))
    harness.send("/")
    harness.wait("slash reopens the preserved query",
                 lambda: harness.check("BUI_search_ready('beta.dir')"))
    harness.assert_call("BUI_assert_search_text", "beta.dir")
    harness.send(ESCAPE)
    harness.wait("Esc returns to the same filtered list",
                 lambda: harness.check("BUI_filtered_search('beta.dir')"))
    harness.wait("filtered selection is the matching directory",
                 lambda: harness.string("BUI_current_path") == str(beta_dir))
    harness.send(".")
    wait_search_cleared(harness)
    harness.wait("dot enters the filtered directory",
                 lambda: harness.string("BUI_cwd") == str(beta_dir))
    harness.wait("ordinary tree returns inside the directory",
                 lambda: harness.check(f'BUI_visible({json.dumps(str(beta_dir / "inside.txt"))})'))
    harness.send("R")
    harness.wait("R returns to the initial root", lambda: harness.string("BUI_cwd") == str(root))

    # Enter still reveals a selected directory result and clears search.
    select_path(harness, str(alpha))
    start_search(harness, "dir")
    harness.wait("multiple directory results are filtered",
                 lambda: harness.check("BUI_all_results_directories()"))
    first = harness.string("BUI_current_path")
    harness.send(DOWN)
    harness.wait("Down changes selected directory",
                 lambda: harness.string("BUI_current_path") != first)
    second = harness.string("BUI_current_path")
    harness.send(UP)
    harness.wait("Up restores first directory", lambda: harness.string("BUI_current_path") == first)
    harness.send(DOWN)
    harness.wait("Down restores second directory", lambda: harness.string("BUI_current_path") == second)
    harness.send(ENTER)
    wait_search_cleared(harness)
    harness.wait("Enter reveals selected directory",
                 lambda: harness.string("BUI_current_path") == second)
    navigation_checks(harness, root)

    # Repeated searches, filtered Esc, directory entry and navigation.
    sub = root / "sub"
    start_search(harness, "sub")
    harness.send(ESCAPE)
    harness.wait("Esc preserves a repeated search",
                 lambda: harness.check("BUI_filtered_search('sub')"))
    harness.send(ESCAPE)
    wait_search_cleared(harness)
    start_search(harness, "sub")
    harness.send(ENTER)
    wait_search_cleared(harness)
    harness.wait("directory result revealed", lambda: harness.string("BUI_current_path") == str(sub))
    harness.send(".")
    harness.wait("directory reveal can be entered",
                 lambda: harness.string("BUI_cwd") == str(sub))
    harness.send(BACKSPACE)
    harness.wait("browse parent after reveal", lambda: harness.string("BUI_cwd") == str(root))
    start_search(harness, "alpha-dir")
    harness.send(ESCAPE)
    harness.wait("Esc preserves the directory filter",
                 lambda: harness.check("BUI_filtered_search('alpha-dir')"))
    harness.send(".")
    wait_search_cleared(harness)
    harness.wait("filtered directory entry clears search",
                 lambda: harness.string("BUI_cwd") == str(alpha_dir))
    harness.wait("ordinary tree returns in the entered directory",
                 lambda: harness.check(f'BUI_visible({json.dumps(str(alpha_dir_inside))})'))
    harness.send("R")
    harness.wait("reset after filtered entry returns to root",
                 lambda: harness.string("BUI_cwd") == str(root))
    navigation_checks(harness, root)

    start_search(harness, "sub")
    harness.send(ESCAPE)
    harness.wait("q starts from a filtered list",
                 lambda: harness.check("BUI_filtered_search('sub')"))
    harness.send("q")
    code = harness.wait_exit()
    assert code == 0, f"q exit code {code}"
    assert harness.result.read_bytes() == b"cd\0" + str(root).encode() + b"\0"


def open_checks(harness):
    root = harness.project
    start_search(harness, "sub")
    harness.send(ENTER)
    wait_search_cleared(harness)
    harness.send("o")
    code = harness.wait_exit()
    assert code == 0, f"o exit code {code}"
    assert harness.result.read_bytes() == b"open\0" + str(root).encode() + b"\0"


def cancel_checks(harness):
    start_search(harness, "alpha")
    harness.send(ESCAPE)
    harness.wait("Esc from input keeps search active",
                 lambda: harness.check("BUI_filtered_search('alpha')"))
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


def sidebar_checks(harness):
    root = harness.project
    alpha = root / "alpha.txt"
    alpha_dir = root / "alpha-dir"
    harness.assert_call("BUI_focus_sidebar")
    harness.wait("workspace sidebar list focused", lambda: harness.check("BUI_list_normal()"))
    start_search(harness, "alpha")
    harness.wait("workspace search keeps file results",
                 lambda: harness.check(f'BUI_visible({json.dumps(str(alpha))})'))
    harness.wait("workspace search keeps directory results",
                 lambda: harness.check(f'BUI_visible({json.dumps(str(alpha_dir))})'))
    harness.send(ESCAPE)
    wait_search_cleared(harness)
    harness.send(":qa!\r")
    code = harness.wait_exit()
    assert code == 0, f"sidebar exit code {code}"


def run_scenario(name, checks, mode="shell"):
    harness = Harness(mode)
    try:
        harness.start()
        ready = "BUI_sidebar_ready()" if mode == "sidebar" else "BUI_ready()"
        harness.wait("browser ready", lambda: harness.check(ready), timeout=20 if mode == "sidebar" else 8)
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
    run_scenario("context", context_checks)
    run_scenario("interaction", interaction_checks)
    run_scenario("open", open_checks)
    run_scenario("cancel", cancel_checks)
    run_scenario("folder", folder_checks, mode="folder")
    run_scenario("sidebar", sidebar_checks, mode="sidebar")
