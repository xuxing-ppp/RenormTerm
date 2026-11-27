#!/usr/bin/env python3
"""Isolated Ubuntu integration tests. --record enables reclamation after all checks pass."""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import errno
import fcntl
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time


sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "bin/renorm"
sys.path.insert(0, str(ENTRY.parent))
import renorm_reclaim as reclaim
import renorm_test
from renorm_display import ANSI, display_width


def load_app(name):
    spec = spec_from_loader(name, SourceFileLoader(name, str(ENTRY)))
    app = module_from_spec(spec)
    sys.modules[name] = app
    spec.loader.exec_module(app)
    return app


def eventually(description, probe, timeout=15):
    deadline = time.monotonic() + timeout
    # A Neovim RPC can wait for a redraw while the Zellij PTY is full.
    with ThreadPoolExecutor(max_workers=1) as executor:
        while time.monotonic() < deadline:
            pending = executor.submit(probe)
            while True:
                for client in clients:
                    client.drain()
                if pending.done() or time.monotonic() >= deadline:
                    break
                time.sleep(.02)
            if not pending.done():
                break
            if result := pending.result():
                return result
            time.sleep(.06)
    for client in clients:
        if client.output:
            print(f"PTY {client.pid}: {client.output[-500:]!r}", file=sys.stderr)
    raise AssertionError(description)


class Frontend:
    def __init__(self, *args, size=(28, 100), f8=False):
        self.pid, self.fd = pty.fork()
        if not self.pid:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", *size, 0, 0))
            os.environ["TERM"] = "xterm-256color"
            if f8:
                os.environ["RENORM_WORKSPACE_PREFIX"] = "F8"
            os.execve(ENTRY, [str(ENTRY), *map(str, args)], os.environ)
        self.result = None
        self.output = b""
        clients.append(self)

    def drain(self):
        if self.fd is None:
            return
        for _ in range(8):
            if not select.select([self.fd], [], [], 0)[0]:
                break
            try:
                output = os.read(self.fd, 65536)
                self.output = (self.output + output)[-65536:]
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                break

    def exited(self):
        if self.result is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.result = os.waitstatus_to_exitcode(status)
        return self.result is not None

    def keys(self, data):
        os.write(self.fd, data)

    def click(self, button, x, y):
        self.keys(f"\x1b[<{button};{x};{y}M\x1b[<{button};{x};{y}m".encode())

    def resize(self, rows, columns):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))

    def disconnect(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def clean(self):
        self.disconnect()
        if not self.exited():
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)


clients = []


def recent_centered(output, rows, columns):
    # Read the four visible curses corners at Zellij's rendered cursor positions.
    rendered = output.decode(errors="replace")
    positions = list(re.finditer(r"\x1b\[(\d*);?(\d*)H", rendered))
    corners = {}
    for current, following in zip(positions, positions[1:]):
        text = ANSI.sub("", rendered[current.end():following.start()])
        for char in "╭╮╰╯":
            if char in text:
                corners[char] = (int(current[1] or 1),
                                 int(current[2] or 1) + display_width(text[:text.index(char)]))
    if len(corners) != 4:
        return False
    top, left = corners["╭"]
    bottom, right = corners["╯"]
    return (corners["╮"] == (top, right) and corners["╰"] == (bottom, left)
            and right - left + 1 == min(90, columns - 2) and bottom - top + 1 == 16
            and abs(left + right - (1 + columns)) <= 2
            and abs(top + bottom - (2 + rows)) <= 2)


def popup_process(manager, project, action):
    signature = b"\0_manage\0" + action.encode() + b"\0"
    for pid in manager.scope("workspace", project) or ():
        try:
            if signature in (Path("/proc") / str(pid) / "cmdline").read_bytes():
                return pid
        except (FileNotFoundError, ProcessLookupError):
            continue
    return False


def folder_browser_running(manager, project):
    for pid in manager.scope("workspace", project) or ():
        try:
            process = Path("/proc") / str(pid)
            command = (process / "cmdline").read_bytes().split(b"\0", 1)[0]
            if command.endswith(b"nvim") and b"RENORM_BROWSE_MODE=folder\0" in (process / "environ").read_bytes():
                return True
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    return False


@contextmanager
def isolated_environment(base, runtime):
    previous = os.environ.copy()
    session_runtime = previous.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        if not previous.get("DBUS_SESSION_BUS_ADDRESS"):
            os.environ["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={session_runtime}/bus"
        isolated = renorm_test.environment(base, runtime)
        isolated.setdefault("XDG_RUNTIME_DIR", session_runtime)
        os.environ.clear()
        os.environ.update(isolated)
        yield
    finally:
        os.environ.clear()
        os.environ.update(previous)


def preview_shortcuts(manager, project, client, source):
    image = source / "preview.png"
    image.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP438AAAAQBAYDFKhhdAAAAAElFTkSuQmCC"
    ))
    client.resize(30, 128)
    eventually("editor has room for a side-by-side preview",
               lambda: int(manager.editor(project, "&columns") or 0) >= 105)
    assert manager.editor(project, "execute('IdePreview preview.png')") is not None

    def preview_pane():
        return next((pane for pane in manager.panes(project) or [] if manager.is_preview(pane)), None)

    def focused(matcher):
        return any(matcher(pane) and pane["is_focused"] for pane in manager.panes(project) or [])

    eventually("image preview opened to the right", preview_pane)
    client.keys(b"\x12ll")
    eventually("Layout moves focus from editor to preview", lambda: focused(manager.is_preview))
    client.keys(b"\x12lh")
    eventually("Layout moves focus from preview to editor", lambda: focused(manager.is_editor))
    client.keys(b"\x12l\x1b[C")
    eventually("Layout right arrow moves focus to preview", lambda: focused(manager.is_preview))
    client.keys(b"\x12bn")
    client.keys(b"\x12bp")
    eventually("tab cycling leaves preview focused", lambda: focused(manager.is_preview))
    client.keys(b"\x12bx")
    eventually("Tabs closes the preview and returns to the editor",
               lambda: focused(manager.is_editor) and not preview_pane())
    image.unlink()
    client.resize(28, 100)
    eventually("editor restored its original width", lambda: manager.editor(project, "&columns") == "100")
    print("Preview pane shortcut checks passed.", flush=True)


def lifecycle(manager, source, destination):
    project = manager.project_for(source, opening=True)
    other = manager.project_for(destination, opening=True)
    alias = source.parent / "alias"
    alias.symlink_to(source)
    assert manager.project_for(alias, opening=True) == project
    subdir = source / "nested"
    subdir.mkdir()
    assert manager.project_for(subdir, opening=True) != project
    file = source / "retained.txt"
    file.write_text("user file\n")
    first = Frontend(source, f8=True)
    eventually("the first client opened", lambda: manager.client_count(project) == 1)
    eventually("the project editor started", lambda: manager.editor(project, "1") == "1")
    log = manager.app.STATE / "nvim" / "log"
    assert manager.editor(project, "$NVIM_LOG_FILE") == str(log)
    assert "Failed to start server" not in log.read_text()
    assert manager.editor(project, "stdpath('run')") == os.environ["RENORM_ORIGINAL_XDG_RUNTIME_DIR"]
    assert not (source / ".nvimlog").exists()
    tree_windows = (
        "luaeval(\"#Snacks.picker.get({ source = 'explorer' })\")"
    )
    root_banner = b"Project  " + os.fsencode(source)
    eventually("top bar displays the project path", lambda: root_banner in first.output)
    assert b"Zellij (" + project.encode() not in first.output
    eventually("sidebar visible on first open", lambda: manager.editor(project, tree_windows) == "1")
    first.keys(b" e")
    eventually("Space e hides the sidebar", lambda: manager.editor(project, tree_windows) == "0")
    first.output = b""
    first.resize(18, 26)
    eventually("narrow bar keeps the project directory name with the tree hidden",
               lambda: b"Project  " in first.output and b"project-a" in first.output)
    first.resize(28, 100)
    eventually("bar restores the full path", lambda: root_banner in first.output)
    first.keys(b"\x12e")
    eventually("Ctrl-r e opens the same sidebar", lambda: manager.editor(project, tree_windows) == "1")
    first.keys(b"\x1b[19~e")
    eventually("F8 e hides the same sidebar", lambda: manager.editor(project, tree_windows) == "0")
    first.keys(b"\x1b[19~e")
    eventually("F8 e restores the sidebar", lambda: manager.editor(project, tree_windows) == "1")
    first.keys(b"\x12")
    eventually("global prefix hint appears after a pause", lambda: b"Toggle file tree" in first.output)
    first.output = b""
    first.keys(b"\x1b")
    eventually("Esc leaves the prefix and preserves the sidebar",
               lambda: b" NORMAL " in first.output and manager.editor(project, tree_windows) == "1")
    edit = "luaeval(\"(function(p) vim.cmd.edit(vim.fn.fnameescape(p)); vim.fn.setreg('a', 'pass'); return 1 end)(_A)\"," + json.dumps(str(file)) + ")"
    assert manager.editor(project, edit) == "1"
    first.keys(b"iabc ")
    first.keys(b"\x12\x12a")
    eventually("double Ctrl-r passes the Insert-mode register command",
               lambda: "abc pass" in (manager.editor(project, "getline(1)") or ""))
    first.keys(b"\x12e")
    eventually("global shortcuts work while inserting", lambda: manager.editor(project, tree_windows) == "0")
    first.keys(b"\x1b")
    eventually("back in Normal mode", lambda: manager.editor(project, "mode()") == "n")
    assert manager.editor(project, "execute('edit!')") is not None
    first.keys(b" e")
    eventually("tree opened again from Normal mode", lambda: manager.editor(project, tree_windows) == "1")
    tree_position = "luaeval(\"vim.json.encode(vim.fn.win_screenpos(Snacks.picker.get({source='explorer'})[1].list.win.win))\")"
    position = eventually("file tree mouse target is rendered", lambda: manager.editor(project, tree_position))
    row, column = json.loads(position)
    # Offset the Neovim coordinates by the Zellij bar and the tree winbar.
    first.click(2, column + 2, row + 2)
    eventually("right-click opens the directory menu",
               lambda: manager.editor(project, "&filetype") == "renorm_context_menu")
    entries = manager.editor(project, "join(getline(1,'$'))")
    assert all(label in entries for label in ("Browse Here", "Reset to Project Root", "Open as Project"))
    first.click(0, 83, 8)
    eventually("one outside click closes the directory menu and focuses the editor",
               lambda: manager.editor(project, "expand('%:t')") == file.name)
    preview_shortcuts(manager, project, first, source)
    second = Frontend(alias)
    eventually("the aliased path reused the session", lambda: manager.client_count(project) == 2)
    first.output = b""
    second.output = b""
    first.keys(b"\x12ws")
    eventually("stop confirmation opened only for the initiating client",
               lambda: b"Stop the project" in first.output and b"Stop the project" not in second.output)
    first.keys(b"\x1b[A\x1b[B\x1b[D\x1b[C")
    initial_prompt = popup_process(manager, project, "stop")
    first.output = b""
    first.resize(18, 42)
    eventually("stop dialog repainted in the smaller viewport",
               lambda: b"Stop the project" in first.output)
    assert popup_process(manager, project, "stop") == initial_prompt
    first.keys(b"\x1b")
    eventually("cancel restored both clients",
               lambda: not popup_process(manager, project, "stop")
               and manager.client_count(project) == 2 and not first.exited() and not second.exited())
    first.resize(28, 100)
    first.keys(b"\x12wq")
    eventually("Ctrl-r w q exited the originating client", first.exited)
    assert first.result == 0 and not second.exited()
    eventually("the other client was retained", lambda: manager.client_count(project) == 1)

    second.keys(b"\x12wp")
    eventually("recent projects opened", lambda: b"Recent Projects" in second.output)
    eventually("Recent Projects is centered in the rendered grid",
               lambda: recent_centered(second.output, 28, 100))
    second.keys(b"\x1b[B\x1b[Aselected-by-search")
    eventually("search was entered", lambda: b"selected-by-search" in second.output)
    active_prompt = popup_process(manager, project, "recent")
    second.output = b""
    second.resize(24, 76)
    eventually("resize preserves search and centers the rendered popup",
               lambda: b"selected-by-search" in second.output and recent_centered(second.output, 24, 76))
    assert popup_process(manager, project, "recent") == active_prompt
    second.output = b""
    smaller = Frontend(source, size=(21, 56))
    eventually("the new client shrinks the shared popup viewport",
               lambda: manager.client_count(project) == 2 and b"selected-by-search" in second.output
               and recent_centered(second.output, 21, 56))
    assert b"Recent Projects" not in smaller.output
    second.output = b""
    smaller.disconnect()
    eventually("losing a client restores popup size and search",
               lambda: manager.client_count(project) == 1 and b"selected-by-search" in second.output
               and recent_centered(second.output, 24, 76))
    assert popup_process(manager, project, "recent") == active_prompt
    assert manager.client_count(project) == 1
    second.keys(b"\x1b")
    eventually("the cancelled dialog and helper exited", lambda: not popup_process(manager, project, "recent"))
    second.resize(28, 100)
    assert manager.client_count(project) == 1 and not second.exited()
    second.output = b""
    second.keys(b"\x12wo")
    eventually("folder browser reused the directory tree",
               lambda: folder_browser_running(manager, project) and b"nested" in second.output)
    second.keys(b"\x1b[B\x1b[A")
    second.keys(b"\x1b")
    eventually("folder browser cancellation kept the originating project",
               lambda: not popup_process(manager, project, "folder") and manager.client_count(project) == 1)
    second.output = b""
    second.keys(b"\x12wp")
    eventually("recent projects reopened",
               lambda: popup_process(manager, project, "recent") and b"Recent Projects" in second.output)
    second.output = b""
    second.keys(b"switch-destination")
    eventually("recent projects filtered to the target", lambda: b"switch-destination" in second.output)
    second.keys(b"\r")
    eventually("switching kept the same front-end and opened the target",
               lambda: manager.client_count(other) == 1 and not second.exited())
    assert manager.client_count(project) == 0
    eventually("destination editor and top bar are ready",
               lambda: manager.editor(other, "1") == "1"
               and b"Project  " + os.fsencode(destination) in second.output)
    second.output = b""
    second.keys(b"\x12wp")
    eventually("switching back opened recent projects",
               lambda: popup_process(manager, other, "recent") and b"Recent Projects" in second.output)
    second.output = b""
    second.keys(b"project-a")
    eventually("original project is available for selection", lambda: b"project-a" in second.output)
    second.keys(b"\r")
    eventually("the original project reopened", lambda: manager.client_count(project) == 1)
    eventually("original editor tree is ready", lambda: manager.editor(project, tree_windows) == "1")
    browse = "luaeval(\"(function(p) vim.cmd.IdeFiles(p); return 1 end)(_A)\"," + json.dumps(str(subdir)) + ")"
    assert manager.editor(project, browse) == "1"
    tree_cwd = "luaeval(\"Snacks.picker.get({source='explorer'})[1]:cwd()\")"
    eventually("the tree has its own browsing directory",
               lambda: manager.editor(project, tree_cwd) == str(subdir))
    assert manager.editor(project, "getcwd()") == str(source)
    second.disconnect()
    eventually("the SSH-style disconnection exited the wrapper", second.exited)
    eventually("the detached project has no clients", lambda: manager.client_count(project) == 0)
    assert manager.editor(project, "1") == "1"

    with manager.locked() as data:
        assert not data["workspaces"][project].get("closed")
    third = Frontend(source)
    eventually("the detached project reopened", lambda: manager.client_count(project) == 1)
    eventually("reattach retains the project root and the separate tree directory",
               lambda: root_banner in third.output and manager.editor(project, tree_cwd) == str(subdir))
    third.keys(b"\x12tt")
    try:
        terminal = eventually("the native terminal shortcut creates a terminal",
                              lambda: next((row["id"] for row in manager.terminals(project)), None))
    except AssertionError:
        print(manager.editor(project, "execute('messages')"), file=sys.stderr)
        raise
    live = manager.live()[terminal]
    pid = live[2]
    assert manager.terminals(project)[0]["cwd"] == str(source)
    eventually("native shortcut entered the terminal",
               lambda: manager.editor(project, "mode()") == "t" and terminal_status(manager, terminal) == "IDLE")
    third.click(0, 44, 11)
    third.keys(b"printf 'click-input\\n'\r")
    eventually("a terminal click preserves input", lambda: "\nclick-input\n" in manager.capture(terminal))
    third.keys(b"\x1c\x0e")
    eventually("native terminal Normal mode", lambda: manager.editor(project, "mode()") == "n")
    third.click(0, 45, 11)
    eventually("the click in Normal mode was processed",
               lambda: manager.editor(project, "getmousepos().screencol") == "45")
    assert manager.editor(project, "mode()") == "n"
    third.keys(b"i")
    eventually("i restores terminal input", lambda: manager.editor(project, "mode()") == "t")
    # Screen rows from Neovim start after Zellij's one-row project bar.
    find_output = """(function()
        for i, line in ipairs(vim.api.nvim_buf_get_lines(0, 0, -1, false)) do
          if vim.trim(line) == 'click-input' then
            local pos = vim.fn.screenpos(0, i, 1)
            if pos.row > 0 then return pos.col .. ',' .. (pos.row + 1) end
          end
        end
        return ''
      end)()"""
    drag_position = "luaeval(" + json.dumps(find_output) + ")"
    cell = eventually("terminal output is visible for dragging", lambda: manager.editor(project, drag_position))
    x, y = map(int, cell.split(","))
    third.keys(f"\x1b[<0;{x};{y}M".encode())
    eventually("terminal drag press was processed", lambda: manager.editor(project, "mode()") == "n")
    third.keys(f"\x1b[<32;{x + 6};{y}M".encode())
    eventually("drag selects terminal text",
               lambda: manager.editor(project, "mode()") == "v")
    third.keys(f"\x1b[<0;{x + 6};{y}m".encode())
    third.keys(b"\x1b")
    eventually("left Visual mode", lambda: manager.editor(project, "mode()") == "n")
    third.keys(b"i")
    eventually("return to input after selection", lambda: manager.editor(project, "mode()") == "t")
    third.keys(b"for n in {1..70}; do echo old-terminal-line-$n; done\r")
    eventually("tmux retained older output", lambda: "\nold-terminal-line-70\n" in manager.capture(terminal))
    third.output = b""
    third.keys(b"\x1b[<64;45;11M")
    eventually("terminal wheel opens persistent history", lambda: b"Terminal History" in third.output)
    assert manager.editor(project, "&filetype") == "renorm_history"
    assert manager.editor(project, "index(getline(1,'$'), 'old-terminal-line-1')") != "-1"
    third.keys(b"q")
    eventually("q restores Terminal mode after wheel history", lambda: manager.editor(project, "mode()") == "t")
    for entry, close in ((b"\x12tu", b"q"), (b"\x12tu", b"\x1b"), (b"\x1b[<64;45;11M", b"\x1b")):
        third.output = b""
        third.keys(entry)
        eventually("entered history", lambda: b"Terminal History" in third.output)
        third.keys(close)
        eventually("history restored the initial Terminal mode", lambda: manager.editor(project, "mode()") == "t")
    third.keys(b"\x1c\x0e")
    eventually("entered Normal mode deliberately", lambda: manager.editor(project, "mode()") == "n")
    third.output = b""
    third.keys(b"\x1b[<64;45;11M")
    eventually("entered wheel history from Normal mode", lambda: b"Terminal History" in third.output)
    third.keys(b"q")
    eventually("leaving history retains Normal mode",
               lambda: manager.editor(project, "&buftype ==# 'terminal' && mode() ==# 'n'") == "1")
    third.keys(b"i")
    eventually("i restores terminal input", lambda: manager.editor(project, "mode()") == "t")
    third.keys(b"printf '%s %s\\n' renorm terminal\r")
    eventually("terminal input preserves literal spaces", lambda: "\nrenorm terminal\n" in manager.capture(terminal))
    expression = (
        "luaeval(\"(function() vim.cmd.edit(_A[1]); vim.cmd.vsplit(); "
        "require('renorm.terminals').select(_A[2], true); return 1 end)()\", "
        + json.dumps([str(file), terminal]) + ")"
    )
    assert manager.editor(project, expression) == "1"
    eventually("the terminal appeared in the split", lambda: terminal in (
        manager.editor(project, "luaeval(\"vim.json.encode(vim.fn.getbufinfo())\")") or ""))
    eventually("terminal is active before closing its split", lambda: manager.editor(project, "mode()") == "t")
    third.keys(b"\x12lc")
    active_file = "expand('%:t')"
    eventually("Ctrl-r closes the split without closing the terminal",
               lambda: manager.editor(project, active_file) == file.name)
    assert manager.live()[terminal][2] == pid
    assert manager.editor(project, expression) == "1"
    eventually("split is ready for project Close", lambda: manager.editor(project, "mode()") == "t")
    third.keys(b"\x12e")
    eventually("the tree can be hidden from terminal mode", lambda: manager.editor(project, tree_windows) == "0")
    third.keys(b"\x1c\x0e wq")
    eventually("last client closed", third.exited)
    assert third.result == 0
    with manager.locked() as data:
        assert data["workspaces"][project]["closed"]
        assert terminal in data["terminals"]
    layout = manager.read_json(manager.path(project) / "layout.json")
    assert terminal in json.dumps(layout) and str(file) in json.dumps(layout)
    assert manager.live()[terminal], "without a receipt Close must retain the shell"
    assert layout["tree"]["visible"] is False and layout["tree"]["cwd"] == str(subdir)
    fourth = Frontend(source)
    eventually("Close restored the terminal view and hidden tree",
               lambda: manager.editor(project, "mode()") == "t" and manager.editor(project, tree_windows) == "0")
    assert manager.live()[terminal][2] == pid
    fourth.keys(b"\x12wq")
    eventually("the reopened project closed again", fourth.exited)
    assert fourth.result == 0

    def confirm_stop(title, _choices, default, **_kwargs):
        assert "Stop the project" in title and default == "cancel"
        return "confirm"
    manager.pick = confirm_stop
    manager.prepare("stop", project)
    layout = manager.read_json(manager.path(project) / "layout.json")
    assert terminal not in json.dumps(layout) and str(file) in json.dumps(layout)
    assert manager.scope("terminal", terminal) == set()
    fifth = Frontend(source)
    eventually("Stop restored the file layout and hidden tree",
               lambda: manager.editor(project, "expand('%:t')") == file.name
               and manager.editor(project, tree_windows) == "0")
    assert not manager.terminals(project)
    fifth.keys(b"\x12wq")
    eventually("the file-only project closed again", fifth.exited)
    assert fifth.result == 0
    manager.pick = lambda *_args, **_kwargs: "confirm"
    manager.prepare("forget", project)
    assert file.is_file() and not manager.path(project).exists()
    return other


def terminal_status(manager, identifier):
    live = manager.live()
    return manager.working(identifier, live.get(identifier)) if live is not None else None


def send(manager, identifier, text):
    result = manager.tmux("send-keys", "-t", "=" + identifier + ":", "-l", text)
    assert result.returncode == 0, result.stderr
    result = manager.tmux("send-keys", "-t", "=" + identifier + ":", "Enter")
    assert result.returncode == 0, result.stderr


def process_safety(manager, project):
    with manager.locked() as data:
        data["workspaces"][project]["closed"] = False
        manager.write_index(data)
    idle = manager.new_terminal(project)
    short = manager.new_terminal(project)
    foreground = manager.new_terminal(project)
    stopped = manager.new_terminal(project)
    pinned, repl, ssh, unknown, disowned, orphan = [manager.new_terminal(project) for _ in range(6)]
    terminals = (idle, short, foreground, stopped, pinned, repl, ssh, unknown, disowned, orphan)
    for identifier in terminals:
        eventually(f"terminal {identifier} reached a certified shell prompt",
                   lambda: terminal_status(manager, identifier) == "IDLE")
    send(manager, idle, "printf 'retained-reclaim-output\\n'")
    send(manager, short, "(sleep 4; printf 'final-background-output\\n') &")
    send(manager, stopped, "sleep 120 & kill -STOP $!")
    send(manager, foreground, "sleep 120")
    send(manager, repl, "python3 -q")
    send(manager, ssh, "ssh -F /dev/null -o 'ProxyCommand=sleep 120' example.invalid")
    send(manager, unknown, "export RENORM_TEST_TEMPORARY=hold")
    send(manager, disowned, "sleep 120 & disown")
    send(manager, orphan, "sleep 120 & disown; exit")
    eventually("the shell can exit while its task is still active",
               lambda: manager.live()[orphan][1] and bool(manager.scope("terminal", orphan)))
    eventually("unsupported temporary environment was classified UNKNOWN",
               lambda: terminal_status(manager, unknown) == "UNKNOWN")
    for identifier in (foreground, stopped, short, repl, ssh, disowned):
        eventually("the live or stopped child was classified BUSY",
                   lambda: terminal_status(manager, identifier) == "BUSY")
    with manager.locked() as data:
        data["terminals"][pinned]["pinned"] = True
        data["workspaces"][project]["closed"] = True
        manager.write_index(data)
    # This receipt is isolated to the test deployment. The real one is written
    # only after every check succeeds.
    manager.write_file(manager.store / "reclaim-verified", reclaim.fingerprint(manager) + "\n")
    manager.reap_service(periodic=True)
    def released(identifier):
        live = manager.live()
        return live is not None and identifier not in live and manager.scope("terminal", identifier) == set()
    eventually("the idle terminal was safely collected", lambda: released(idle), timeout=40)
    try:
        eventually("the completed task was collected", lambda: released(short), timeout=65)
    except AssertionError:
        identifiers = {"idle": idle, "short": short, "orphan": orphan}
        for label, identifier in identifiers.items():
            panes = manager.live() or {}
            print(f"{label} {identifier}: pane={panes.get(identifier)}, state={terminal_status(manager, identifier)}",
                  file=sys.stderr)
        subprocess.run(["journalctl", "--user", "-u", manager.reaper + ".service",
                        "--no-pager", "-n", "20"], check=False)
        raise
    assert "retained-reclaim-output" in manager.history(idle, live=False)
    assert "final-background-output" in manager.history(short, live=False)
    for identifier in (foreground, stopped, pinned, repl, ssh, unknown, disowned, orphan):
        assert not released(identifier), "an active or pinned terminal was released"
    (manager.store / "reclaim-verified").unlink()
    manager.systemctl("stop", manager.reaper + ".timer", manager.reaper + ".service")
    thaw_guard(manager, pinned)
    stop_thaws(manager)
    manager.prepare("stop", project)
    for identifier in terminals:
        assert manager.scope("terminal", identifier) == set()


def thaw_guard(manager, identifier):
    group, instance = manager.scope_info("terminal", identifier)
    service = manager.reaper + "-probe"
    intent = manager.store / "frozen-terminal.json"
    try:
        for mode in ("SIGKILL", "timeout"):
            post = f"--property=ExecStopPost=:{ENTRY} _thaw_terminal"
            options = ("--unit", service, "--property=Type=exec",
                       "--property=RuntimeMaxSec=3s", "--property=TimeoutStopSec=2s", post)
            subprocess.run(manager.worker_args(*options) + ["--", "sleep", "30"], check=True)
            supervisor = manager.systemctl("show", "-P", "InvocationID", service + ".service").stdout.strip()
            assert supervisor
            with manager.locked():
                manager.write_json(intent, {"id": identifier, "instance": instance, "worker": supervisor})
                result = manager.systemctl("freeze", manager.unit("terminal", identifier))
                assert result.returncode == 0 and reclaim.frozen(group)
            signo = "SIGKILL" if mode == "SIGKILL" else "SIGSTOP"
            result = manager.systemctl("kill", "--kill-whom=main", "-s", signo, service + ".service")
            assert result.returncode == 0
            eventually(f"the independent guard thawed the terminal after {mode}",
                       lambda: not reclaim.frozen(group) and not intent.exists(), timeout=12)
            assert manager.scope("terminal", identifier)
    finally:
        manager.systemctl("stop", service + ".service")
        manager.systemctl("thaw", manager.unit("terminal", identifier))
        intent.unlink(missing_ok=True)


def stop_thaws(manager):
    ready = manager.store / "stop-probe-ready"
    terminated = manager.store / "stop-probe-terminated"
    program = (
        "import signal, sys; from pathlib import Path; "
        "signal.signal(signal.SIGTERM, lambda *_: (Path(sys.argv[2]).touch(), sys.exit(0))); "
        "Path(sys.argv[1]).touch(); signal.pause()"
    )
    fixture = subprocess.Popen(manager.scoped("stop-probe") +
                               [sys.executable, "-c", program, ready, terminated])
    try:
        eventually("stop probe installed a signal handler", ready.exists)
        scope, _ = manager.scope_info("stop-probe")
        unit = manager.unit("stop-probe")
        assert manager.systemctl("freeze", unit).returncode == 0 and reclaim.frozen(scope)
        result = manager.systemctl("stop", unit)
        if result.returncode:
            assert "frozen" in result.stderr and reclaim.frozen(scope)
            print("This systemd rejects stopping a frozen scope. Verified explicit thaw before stop.", flush=True)
            manager.stop_scope("stop-probe")
        else:
            print("This systemd automatically thaws a frozen scope before stop.", flush=True)
        assert terminated.exists(), "TERM handler should run after thaw"
    finally:
        manager.stop_scope("stop-probe")
        fixture.wait(timeout=5)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", action="store_true", help="record the result in the actual RenormTerm state")
    args = parser.parse_args()
    deployment = load_app("renorm_deployment")
    subprocess.run(["systemctl", "--user", "show-environment"], stdout=subprocess.DEVNULL, check=True)
    if not deployment.RUNTIME_DATA.is_dir():
        raise SystemExit("Install the RenormTerm dependencies before running this test")
    if renorm_test.current() is None:
        status = renorm_test.supervise(sys.executable, __file__)
        if status:
            raise SystemExit(status)
    else:
        base = renorm_test.worker()
        with isolated_environment(base, deployment.RUNTIME_DATA):
            app = load_app("renorm_isolated")
            manager = app.manager()
            source, destination = base / "project-a", base / "switch-destination"
            source.mkdir()
            destination.mkdir()
            subprocess.run(["git", "init", "-q", source], check=True)
            try:
                project = lifecycle(manager, source, destination)
                print("Project lifecycle checks passed.", flush=True)
                process_safety(manager, project)
                print("Process and recovery safety checks passed.", flush=True)
            finally:
                for client in clients:
                    client.clean()
                manager.systemctl("stop", manager.reaper + ".timer", manager.reaper + ".service",
                                  manager.reaper + "-probe.service")
                reclaim.thaw(manager)
                # This store and all its terminal scopes were created by this test.
                with manager.locked() as data:
                    for identifier in data["terminals"]:
                        manager.stop_scope("terminal", identifier)
                    for project in data["workspaces"]:
                        manager.zellij("kill-session", project)
                        manager.stop_scope("workspace", project)
                manager.stop_scope("backend")
        return
    if args.record:
        manager = deployment.manager()
        with manager.locked():
            manager.write_file(manager.store / "reclaim-verified", reclaim.fingerprint(manager) + "\n")
        print("Host verification recorded.")


if __name__ == "__main__":
    main()
