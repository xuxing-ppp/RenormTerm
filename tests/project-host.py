#!/usr/bin/env python3
"""Isolated Ubuntu integration tests. --record enables reclamation after all checks pass."""

import argparse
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
import shutil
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
from preview_session import preview_shortcuts


def load_app(name, entry=ENTRY):
    spec = spec_from_loader(name, SourceFileLoader(name, str(entry)))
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


def recent_screen(manager, project):
    for pane in manager.panes(project) or ():
        command = pane.get("terminal_command") or ""
        if not pane["exited"] and " _manage recent " in command:
            screen = manager.zellij("--session", project, "action", "dump-screen",
                                    "--pane-id", f"terminal_{pane['id']}")
            if screen.returncode == 0 and "Projects" in screen.stdout:
                return screen.stdout
    return ""


def switch_recent(manager, project, target, client, path, status):
    client.drain()
    client.output = b""
    client.keys(b"\x12wp")
    eventually("Projects is displayed by the current helper",
               lambda: recent_screen(manager, project) and b"Projects" in client.output)
    client.keys(os.fsencode(path.name))

    def selected():
        lines = recent_screen(manager, project).splitlines()
        return (len(lines) > 2 and f"[ {path.name} " in lines[1]
                and "PROJECT PATH" in lines[2] and "STATUS" in lines[2]
                and any(line.startswith(f"│ ›  {path}") and status in line and " | " not in line
                        for line in lines[3:]))

    eventually(f"Projects selected {path.name} ({status})", selected)
    client.keys(b"\r")
    eventually(f"same frontend switched to {path.name} and closed the source",
               lambda: not client.exited() and manager.client_count(project) == 0
               and manager.client_count(target) == 1 and manager.scope("workspace", project) == set()
               and manager.editor(target, "1") == "1")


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
        isolated["HISTFILE"] = str(base / "history")
        os.environ.clear()
        os.environ.update(isolated)
        yield
    finally:
        os.environ.clear()
        os.environ.update(previous)


def terminal_apps(manager, project, client, terminal, source):
    def capture():
        return manager.capture(terminal)

    sample = source / "terminal-input.txt"
    sample.write_text("one\nline02\nline03\nline04\n")
    result = source / "terminal-input-result"
    # With the old environment, plain Neovim would load this configuration.
    nested = manager.app.CONFIG / "nvim"
    nested.mkdir(parents=True)
    (nested / "init.lua").write_text('vim.g.renorm_nested_fixture = true\n')
    client.keys(b'printf "terminal-%s:%s:%s:%s\\n" env "${NVIM-unset}" "${NVIM_APPNAME-unset}" "${VIMRUNTIME-unset}"\r')
    eventually("the shell has no inherited editor variables",
               lambda: "\nterminal-env:unset:unset:unset\n" in capture())
    original_pid = manager.live()[terminal][2]
    for executable, no_config in (("vim", "-Nu NONE"), ("nvim", "-u NONE")):
        if not shutil.which(executable):
            continue
        for variant, options in (("default", ""), ("none", no_config)):
            result.unlink(missing_ok=True)
            marker = f"{executable}-{variant}"
            client.keys(f'{executable} {options} -i NONE -n {sample.name}; printf "terminal-%s\\n" {marker}\r'.encode())
            eventually(f"{marker} displays the sample", lambda: "\nline04\n" in capture())
            client.keys(b"ia\x1b[C\x1b[B\x1b[A\x1b[DZ\x7f\x1b")
            client.keys(f':call writefile([getline(1),string(line(".")),string(get(g:,"renorm_nested_fixture",0))],"{result.name}")\r'.encode())
            eventually(f"{marker} handled text, arrows, backspace, Escape and Ex input", result.exists)
            assert result.read_text() == "aone\n1\n0\n"
            assert manager.editor(project, "mode()") == "t"
            if marker == "nvim-default":
                result.unlink()
                client.keys(b":set mouse=a\r")
                client.resize(32, 123)
                # Zellij pane frames use one column on each side.
                eventually("outer editor resized", lambda: manager.editor(project, "&columns") == "121")
                cell = eventually("terminal shows the click target after resizing", lambda: manager.editor(
                    project, '''luaeval("(function() for row, line in ipairs(vim.fn.getline(1, '$')) do
                      if vim.trim(line) == 'line04' then
                        local p = vim.fn.screenpos(0, row, 1)
                        if p.row > 0 then return (p.col + 1) .. ',' .. (p.row + 2) end
                      end
                    end return '' end)()")'''.replace("\n", " ")))
                client.click(0, *map(int, cell.split(",")))
                client.keys(f':call writefile([string(line(".")),string(&columns)],"{result.name}")\r'.encode())
                eventually("inner Neovim received click and resize", result.exists)
                row, width = map(int, result.read_text().splitlines())
                assert row == 4 and width > 75, (row, width)
                client.resize(28, 100)
            client.keys(b":q!\r")
            eventually(f"{marker} returned to the original shell", lambda: f"\nterminal-{marker}\n" in capture())
            assert manager.live()[terminal][2] == original_pid
    if shutil.which("less"):
        client.keys(b'LESS= less +G terminal-input.txt; printf "terminal-%s\\n" less\r')
        eventually("less displayed the sample", lambda: "\nline04\n" in capture())
        client.keys(b"\x1b[Aq")
        eventually("less returned to the shell", lambda: "\nterminal-less\n" in capture())
    if shutil.which("lazygit"):
        (source.parent / "lazygit-test.yml").write_text("disableStartupPopups: true\ngui:\n  showRandomTip: false\n")
        client.keys(b'lazygit --use-config-file ../lazygit-test.yml; printf "terminal-%s\\n" lazygit\r')
        eventually("Lazygit shows its panels", lambda: "Files" in capture() and "Commits" in capture())
        client.keys(b"\x1b[Bq")
        eventually("Lazygit returned to the shell", lambda: "\nterminal-lazygit\n" in capture())
    client.keys(b"sleep 60\r")
    eventually("a foreground command is busy", lambda: terminal_status(manager, terminal) == "BUSY")
    client.keys(b'\x03printf "terminal-%s\\n" interrupt\r')
    eventually("Ctrl-C reached the foreground program", lambda: "\nterminal-interrupt\n" in capture())
    result.unlink(missing_ok=True)
    sample.unlink()


def editor_origin(manager, project):
    pane = next(pane for pane in manager.panes(project) or () if manager.is_editor(pane))
    return pane["pane_content_x"], pane["pane_content_y"]


def tab_column(manager, project, label):
    code = """(function(label)
      local text = vim.api.nvim_eval_statusline(vim.o.tabline, { use_tabline = true }).str
      local first = text:find(label, 1, true)
      return first and vim.fn.strdisplaywidth(text:sub(1, first - 1)) + 1 or 0
    end)(_A)"""
    return int(manager.editor(project, "luaeval(" + json.dumps(code) + "," + json.dumps(label) + ")"))


def terminal_tabs(manager, project, client, terminal, file):
    def mode():
        return manager.editor(project, "mode()")

    def name():
        return next(row["name"] for row in manager.terminals(project) if row["id"] == terminal)

    original = name()
    client.keys(b"\x1c\x0e:IdeTerminalRename\r")
    eventually("terminal rename opens the Snacks prompt", lambda: manager.editor(project, "&filetype") == "snacks_input")
    client.keys(b"\x1b")
    eventually("Escape leaves Insert mode in the prompt", lambda: mode() == "n")
    client.keys(b"\x1b")
    eventually("cancelled terminal rename returns to the terminal",
               lambda: manager.editor(project, "get(b:,'renorm_terminal_id','')") == terminal)
    assert name() == original
    client.keys(b"\x12br")
    eventually("rename prompt reopened by the Tabs shortcut", lambda: manager.editor(project, "&filetype") == "snacks_input")
    label = "PTY terminal"
    client.keys(b"\x15" + label.encode() + b"\r")
    eventually("terminal renamed", lambda: name() == label and tab_column(manager, project, label))
    assert manager.editor(project, "execute('edit ' . fnameescape(" + json.dumps(str(file)) + "))") is not None
    eventually("terminal's file tab becomes active", lambda: manager.editor(project, "expand('%:t')") == file.name)
    origin_x, origin_y = editor_origin(manager, project)
    tab_row = origin_y + 1

    def drag(col, target_col, target_row):
        def mouse_at(x, y):
            return manager.editor(project, f"getmousepos().screencol == {x} && getmousepos().screenrow == {y}") == "1"

        drag_highlight = """luaeval("require('renorm.terminals').tabline():find('%#RenormTabDrag#', 1, true) and 1 or 0")"""
        client.keys(f"\x1b[<0;{col + origin_x};{tab_row}M".encode())
        eventually("Neovim received the tab press", lambda: mouse_at(col, 1))
        client.keys(f"\x1b[<32;{target_col + origin_x};{target_row}M".encode())
        eventually("Neovim received the mouse movement", lambda: mouse_at(target_col, target_row - origin_y))
        moved = target_row != tab_row or abs(target_col - col) >= 2
        if moved:
            eventually("the tabline shows the drag in progress", lambda: manager.editor(project, drag_highlight) == "1")
        client.keys(f"\x1b[<0;{target_col + origin_x};{target_row}m".encode())
        if moved:
            eventually("the tabline cleared its drag state", lambda: manager.editor(project, drag_highlight) == "0")

    col = tab_column(manager, project, label)
    file_col = tab_column(manager, project, file.name)
    original_order = col < file_col
    drag(col, file_col, tab_row + 2)
    eventually("dragging outside the tabline cancels and keeps the file",
               lambda: manager.editor(project, "expand('%:t')") == file.name)
    assert (tab_column(manager, project, label) < tab_column(manager, project, file.name)) == original_order
    drag(col, file_col, tab_row)
    eventually("drag sorts a non-current terminal tab without switching to it",
               lambda: ((tab_column(manager, project, label) < tab_column(manager, project, file.name))
                        != original_order) and manager.editor(project, "expand('%:t')") == file.name)
    col = tab_column(manager, project, label)
    drag(col, col + 1, tab_row)
    eventually("one-cell movement still activates the terminal", lambda: mode() == "t")
    client.keys(b"\x12b" + (b"p" if original_order else b"n"))
    eventually("the keyboard uses the same tab order and preserves input",
               lambda: ((tab_column(manager, project, label) < tab_column(manager, project, file.name))
                        == original_order) and mode() == "t")
    client.keys(b"printf 'tab-%s\\n' input\r")
    eventually("first input reached the shell after the mouse switch",
               lambda: "\ntab-input\n" in manager.capture(terminal))
    client.keys(b"\x12bl")
    eventually("keyboard cycled to the file tab", lambda: manager.editor(project, "expand('%:t')") == file.name)
    client.keys(b"\x12bh")
    eventually("keyboard cycled back into terminal input", lambda: mode() == "t")
    file_col = tab_column(manager, project, file.name)
    client.click(0, file_col + origin_x, tab_row)
    eventually("mouse selects file tab", lambda: manager.editor(project, "expand('%:t')") == file.name)
    client.click(0, tab_column(manager, project, label) + origin_x, tab_row)
    eventually("coalesced press and release enters terminal input", lambda: mode() == "t")

    def menu_click(label):
        code = """(function(label)
          if vim.bo.filetype ~= 'renorm_context_menu' then return '' end
          for i, line in ipairs(vim.api.nvim_buf_get_lines(0, 0, -1, false)) do
            local first = line:find(label, 1, true)
            if first and vim.trim(line):find(label, 1, true) == 1 then
              local pos = vim.fn.screenpos(0, i, first)
              if pos.row > 0 then return pos.col .. ',' .. pos.row end
            end
          end
          return ''
        end)(_A)"""
        expression = "luaeval(" + json.dumps(" ".join(code.splitlines())) + "," + json.dumps(label) + ")"
        point = eventually("menu row " + label, lambda: manager.editor(project, expression))
        x, y = map(int, point.split(","))
        client.click(0, x + origin_x, y + origin_y)

    main_count = """luaeval("#vim.tbl_filter(require('renorm.terminals').is_main, vim.api.nvim_tabpage_list_wins(0))")"""
    client.keys(b"\x12b?")
    eventually("terminal keyboard menu opens", lambda: manager.editor(project, "&filetype") == "renorm_context_menu")
    client.keys(b"\x1b")
    eventually("closing menu restores terminal input", lambda: mode() == "t")
    original_window = manager.editor(project, "win_getid()")
    client.click(2, tab_column(manager, project, label) + origin_x, tab_row)
    eventually("terminal right-click opens the same actions",
               lambda: manager.editor(project, "&filetype") == "renorm_context_menu")
    menu_click("Move to Split")
    menu_click("New split right")
    eventually("mouse activates the submenu and moves the original terminal",
               lambda: manager.editor(project, main_count) == "2" and
               manager.editor(project, "win_getid()") != original_window and
               manager.editor(project, "get(b:,'renorm_terminal_id','')") == terminal and mode() == "t")
    client.keys(b"\x12bm")
    eventually("direct Move to Split opens", lambda: manager.editor(project, "&filetype") == "renorm_context_menu")
    menu_click("Split 1")
    eventually("existing target receives the same terminal",
               lambda: manager.editor(project, "win_getid()") == original_window
               and manager.editor(project, "get(b:,'renorm_terminal_id','')") == terminal and mode() == "t")
    assert len(manager.terminals(project)) == 1
    client.keys(b"\x12lo")
    eventually("temporary split merged", lambda: manager.editor(project, main_count) == "1")
    client.keys(b"\x12b?")
    eventually("terminal actions open for pin toggle", lambda: manager.editor(project, "&filetype") == "renorm_context_menu")
    client.keys(b"p")
    eventually("pin action updates the durable terminal record and indicator",
               lambda: any(row["id"] == terminal and row.get("pinned") for row in manager.terminals(project))
               and tab_column(manager, project, label + " ⚑"))
    client.keys(b"\x12b?")
    eventually("terminal actions open for pin toggle", lambda: manager.editor(project, "&filetype") == "renorm_context_menu")
    client.keys(b"p")
    eventually("unpin action clears durable terminal pin",
               lambda: any(row["id"] == terminal and not row.get("pinned") for row in manager.terminals(project)))
    client.keys(b"\x12b?")
    eventually("terminal actions open for background hide", lambda: manager.editor(project, "&filetype") == "renorm_context_menu")
    client.keys(b"h")
    eventually("hiding the terminal returns to the file", lambda: manager.editor(project, "expand('%:t')") == file.name)
    client.keys(b"\x12bb")
    eventually("searchable switcher shows the background terminal",
               lambda: b"Background terminal" in client.output)
    client.keys(b"PTY terminal")
    result_id = """luaeval("(function() local picker = Snacks.picker.get({ source = 'select' })[1]; local item = picker and picker:current(); return item and item.item.id or '' end)()")"""
    eventually("filtered switcher selects the background terminal", lambda: manager.editor(project, result_id) == terminal)
    client.keys(b"\r")
    eventually("switcher restores the terminal into Terminal mode",
               lambda: manager.editor(project, "get(b:,'renorm_terminal_id','')") == terminal and mode() == "t")
    assert len(manager.terminals(project)) == 1
    assert (tab_column(manager, project, label) < tab_column(manager, project, file.name)) == original_order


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
    first.drain()
    first.output = b""
    first.keys(b"\x12")
    eventually("global prefix hint appears after a pause", lambda: b"Toggle File Tree" in first.output)
    first.output = b""
    first.keys(b"\x1b")
    eventually("Esc leaves the prefix and preserves the sidebar",
               lambda: b" NORMAL " in first.output and manager.editor(project, tree_windows) == "1")
    # Return focus to the editor with a real click before typing: restoring the
    # sidebar intentionally leaves the tree focused.
    editor_window = """luaeval("require('renorm.terminals').editor_window()")"""
    target = int(manager.editor(project, editor_window))
    top, left = json.loads(manager.editor(project, f"json_encode(win_screenpos({target}))"))
    origin_x, origin_y = editor_origin(manager, project)
    # The first content line is safe to click on the welcome screen.
    first.click(0, left + origin_x + 2, top + origin_y)
    eventually("click returns focus from the tree to the editor",
               lambda: manager.editor(project, "win_getid()") == str(target))
    edit = ("luaeval(\"(function(p) vim.cmd.edit(vim.fn.fnameescape(p));"
            " vim.fn.setreg('a', 'pass'); return 1 end)(_A)\","
            + json.dumps(str(file)) + ")")
    assert manager.editor(project, edit) == "1"
    assert manager.editor(project, "&filetype") == "text"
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
    tree_position = (
        "luaeval(\"(function() local w = Snacks.picker.get({ source = 'explorer' })[1].list.win.win;"
        " local c = vim.api.nvim_win_get_cursor(w); local p = vim.fn.screenpos(w, c[1], 1);"
        " return vim.json.encode({ p.row, p.col }) end)()\")"
    )
    position = eventually("file tree mouse target is rendered", lambda: manager.editor(project, tree_position))
    row, column = json.loads(position)
    # Snacks renders a header and toolbar above the first entry. Zellij's
    # project bar adds one more row above Neovim's grid.
    source_window = manager.editor(project, "win_getid()")
    first.click(2, column + 2, row + 4)
    eventually("right-click opens the directory menu",
               lambda: manager.editor(project, "&filetype") == "renorm_context_menu")
    entries = manager.editor(project, "join(getline(1,'$'))")
    # The tree is rooted at the project, so its root entry offers Browse Parent;
    # Browse Here is used for nested directories.
    assert "Browse Here" in entries or "Browse Parent" in entries, entries
    assert "Reset to Initial Root" in entries, entries
    assert "Open as Project" not in entries
    menu = json.loads(manager.editor(
        project,
        "json_encode([win_screenpos(0)[0], win_screenpos(0)[1], winheight(0), winwidth(0), &lines, &columns])"))
    top, left, height, width, lines, columns = menu

    def inside_menu(x, y):
        return left - 1 <= x <= left + width and top - 1 <= y <= top + height

    editor_pos = json.loads(manager.editor(
        project,
        f"json_encode([win_screenpos({target})[0], win_screenpos({target})[1], "
        f"winheight({target}), winwidth({target})])"))
    editor_top, editor_left, editor_height, editor_width = editor_pos
    candidates = [
        (editor_left + 1, editor_top + 1),
        (editor_left + editor_width - 2, editor_top + 1),
        (editor_left + 1, editor_top + editor_height - 2),
        (editor_left + editor_width - 2, editor_top + editor_height - 2),
        (editor_left + editor_width // 2, editor_top + 1),
        (editor_left + editor_width // 2, editor_top + editor_height - 2),
        (columns, 1), (1, 1), (columns, lines), (1, lines),
    ]
    outside = [point for point in candidates if not inside_menu(*point)]
    assert outside, "the directory menu covers the whole editor"
    editor_points = [
        point for point in outside
        if editor_left <= point[0] < editor_left + editor_width
        and editor_top <= point[1] < editor_top + editor_height
    ]
    if editor_points:
        outside_x, outside_y = max(
            editor_points,
            key=lambda point: abs(point[0] - left) + abs(point[1] - top))
    else:
        outside_x, outside_y = outside[0]
    first.click(0, outside_x + origin_x, outside_y + origin_y)
    eventually("one outside click closes the directory menu without activating the background",
               lambda: manager.editor(project, "&filetype") != "renorm_context_menu")
    assert manager.editor(project, "win_getid()") == source_window
    first.click(0, outside_x + origin_x, outside_y + origin_y)
    eventually("a click in the editor then focuses it",
               lambda: manager.editor(project, "expand('%:t')") == file.name)
    preview_shortcuts(manager, project, source, first.keys, first.resize, eventually)
    second = Frontend(alias)
    eventually("the aliased path reused the session", lambda: manager.client_count(project) == 2)
    first.output = b""
    second.output = b""
    first.keys(b"\x12ws\x12wp")
    eventually("Projects opened only for the initiating client",
               lambda: recent_screen(manager, project) and b"Projects" in first.output
               and b"Projects" not in second.output)
    assert not popup_process(manager, project, "stop") and b"Stop the project" not in first.output
    first.keys(b"\x1b[A\x1b[B\x1b[D\x1b[C")
    initial_prompt = popup_process(manager, project, "recent")
    first.output = b""
    first.resize(18, 42)
    eventually("Projects repainted in the smaller viewport", lambda: b"Projects" in first.output)
    assert popup_process(manager, project, "recent") == initial_prompt
    first.keys(b"\x1b")
    eventually("cancel restored both clients",
               lambda: not popup_process(manager, project, "recent")
               and manager.client_count(project) == 2 and not first.exited() and not second.exited())
    first.keys(b"\x1b[19~wd")
    eventually("F8 w d only detached the originating client",
               lambda: first.exited() and manager.client_count(project) == 1)
    assert first.result == 0 and not second.exited()
    first = Frontend(source)
    eventually("The first client reattached", lambda: manager.client_count(project) == 2)
    first.resize(28, 100)
    first.keys(b"\x12wc")
    eventually("Ctrl-r w c exited the originating client", first.exited)
    assert first.result == 0 and not second.exited()
    eventually("the other client was retained", lambda: manager.client_count(project) == 1)

    second.keys(b"\x12wp")
    eventually("recent projects opened", lambda: b"Projects" in second.output)
    eventually("Projects is centered in the rendered grid",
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
    assert b"Projects" not in smaller.output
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
    second.keys(b"\x12wb")
    eventually("folder browser reused the directory tree",
               lambda: folder_browser_running(manager, project) and b"nested" in second.output)
    second.keys(b"\x1b[B\x1b[A")
    second.keys(b"\x1b")
    eventually("folder browser cancellation kept the originating project",
               lambda: not popup_process(manager, project, "folder") and manager.client_count(project) == 1)
    switch_recent(manager, project, other, second, destination, "Closed")
    eventually("destination editor and top bar are ready",
               lambda: manager.editor(other, "1") == "1"
               and b"Project  " + os.fsencode(destination) in second.output)
    switch_recent(manager, other, project, second, source, "Closed")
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
    eventually("the UI displays Terminal mode", lambda: b"-- TERMINAL --" in third.output)
    terminal_apps(manager, project, third, terminal, source)
    terminal_tabs(manager, project, third, terminal, file)
    origin_x, origin_y = editor_origin(manager, project)
    top, left = json.loads(manager.editor(project, "json_encode(win_screenpos(0))"))
    click_x, click_y = left + 8, top + 7
    third.click(0, click_x + origin_x, click_y + origin_y)
    third.keys(b"printf 'click-input\\n'\r")
    eventually("a terminal click preserves input", lambda: "\nclick-input\n" in manager.capture(terminal))
    third.keys(b"\x1c\x0e")
    eventually("native terminal Normal mode", lambda: manager.editor(project, "mode()") == "n")
    third.click(0, click_x + 1 + origin_x, click_y + origin_y)
    eventually("the click in Normal mode was processed",
               lambda: manager.editor(project, "getmousepos().screencol") == str(click_x + 1))
    assert manager.editor(project, "mode()") == "n"
    third.keys(b"i")
    eventually("i restores terminal input", lambda: manager.editor(project, "mode()") == "t")
    find_output = """(function()
        for i, line in ipairs(vim.api.nvim_buf_get_lines(0, 0, -1, false)) do
          if vim.trim(line) == 'click-input' then
            local pos = vim.fn.screenpos(0, i, 1)
            if pos.row > 0 then return pos.col .. ',' .. pos.row end
          end
        end
        return ''
      end)()"""
    drag_position = "luaeval(" + json.dumps(find_output) + ")"
    cell = eventually("terminal output is visible for dragging", lambda: manager.editor(project, drag_position))
    x, y = map(int, cell.split(","))
    x, y = x + origin_x, y + origin_y
    third.keys(f"\x1b[<0;{x};{y}M".encode())
    eventually("terminal drag press was processed", lambda: manager.editor(project, "mode()") == "n")
    third.keys(f"\x1b[<32;{x + 6};{y}M".encode())
    eventually("drag selects terminal text",
               lambda: manager.editor(project, "mode()") == "v")
    eventually("the UI displays Visual mode", lambda: b"-- VISUAL --" in third.output)
    third.keys(f"\x1b[<0;{x + 6};{y}m".encode())
    third.keys(b"\x1b")
    eventually("left Visual mode", lambda: manager.editor(project, "mode()") == "n")
    third.keys(b"i")
    eventually("return to input after selection", lambda: manager.editor(project, "mode()") == "t")
    third.keys(b"for n in {1..70}; do echo old-terminal-line-$n; done\r")
    eventually("tmux retained older output", lambda: "\nold-terminal-line-70\n" in manager.capture(terminal))
    source_width = int(manager.editor(project, "winwidth(0) - getwininfo(win_getid())[0].textoff"))
    third.output = b""
    wheel = f"\x1b[<64;{click_x + origin_x};{click_y + origin_y}M".encode()
    third.keys(wheel)
    eventually("terminal wheel opens persistent history", lambda: b"Terminal History" in third.output)
    assert manager.editor(project, "&filetype") == "renorm_history"
    assert manager.editor(project, "index(getline(1,'$'), 'old-terminal-line-1')") != "-1"
    layout = json.loads(manager.editor(project, "json_encode({'width': winwidth(0), 'columns': &columns, 'lines': &lines, 'wrap': &wrap})"))
    expected_width = min(max(1, layout["columns"] - 2),
                         max(1, max(layout["columns"] * 9 // 10 - 2, source_width)))
    assert layout["width"] == expected_width, layout
    assert layout["wrap"] == 0, layout
    history_win = manager.editor(project, "win_getid()")
    history_top, history_left = json.loads(manager.editor(project, "json_encode(win_screenpos(0))"))
    history_height = int(manager.editor(project, "winheight(0)"))
    outside_x = history_left + int(manager.editor(project, "winwidth(0)")) // 2
    outside_y = history_top + history_height + 2
    if outside_y > layout["lines"]:
        outside_y = history_top - 2
    assert 1 <= outside_x <= layout["columns"] and 1 <= outside_y <= layout["lines"]
    for button in (0, 2, 64, 65):
        third.click(button, outside_x + origin_x, outside_y + origin_y)
        eventually("outside mouse event processed", lambda: manager.editor(
            project, "getmousepos().screenrow .. ',' .. getmousepos().screencol") == f"{outside_y},{outside_x}")
        assert manager.editor(project, "win_getid()") == history_win
        assert manager.editor(project, "&filetype") == "renorm_history"
    third.keys(f"\x1b[<0;{outside_x + origin_x};{outside_y + origin_y}M".encode())
    third.keys(f"\x1b[<32;{outside_x + 2 + origin_x};{outside_y + origin_y}M".encode())
    eventually("outside drag was processed", lambda: manager.editor(
        project, "getmousepos().screenrow .. ',' .. getmousepos().screencol") == f"{outside_y},{outside_x + 2}")
    assert manager.editor(project, "win_getid()") == history_win
    assert manager.editor(project, "&filetype") == "renorm_history"
    third.keys(f"\x1b[<0;{outside_x + 2 + origin_x};{outside_y + origin_y}m".encode())
    third.keys(b"q")
    eventually("q restores Terminal mode after wheel history", lambda: manager.editor(project, "mode()") == "t")
    for entry, close in ((b"\x12th", b"q"), (b"\x12th", b"\x1b"), (wheel, b"\x1b")):
        third.output = b""
        third.keys(entry)
        eventually("entered history", lambda: b"Terminal History" in third.output)
        third.keys(close)
        eventually("history restored the initial Terminal mode", lambda: manager.editor(project, "mode()") == "t")
    third.keys(b"\x1c\x0e")
    eventually("entered Normal mode deliberately", lambda: manager.editor(project, "mode()") == "n")
    third.output = b""
    third.keys(wheel)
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
    third.keys(b"\x1c\x0e")
    eventually("entered Terminal-Normal before moving between splits", lambda: manager.editor(project, "mode()") == "n")
    assert manager.editor(project, "execute('wincmd p')") is not None
    eventually("the file split is focused", lambda: manager.editor(project, "expand('%:t')") == file.name)
    label_col = tab_column(manager, project, "PTY terminal") + origin_x
    tab_row = origin_y + 1
    press = f"\x1b[<0;{label_col};{tab_row}M".encode()
    release = f"\x1b[<0;{label_col};{tab_row}m".encode()
    third.keys(press)
    assert manager.editor(project, "expand('%:t')") == file.name
    third.keys(release)
    eventually("clicking an already visible terminal focuses it and resumes input",
               lambda: manager.editor(project, "mode()") == "t" and
               manager.editor(project, "b:renorm_terminal_id") == terminal)
    def pane_width():
        return int(manager.tmux("display-message", "-p", "-t", "=" + terminal + ":", "#{pane_width}").stdout)

    width = int(manager.editor(project, "winwidth(0) - getwininfo(win_getid())[0].textoff"))
    eventually("the terminal PTY matches its split before zoom", lambda: pane_width() == width)
    third.keys(b"\x12lz")
    eventually("local zoom widens the terminal PTY", lambda: pane_width() > width)
    third.keys(b"\x12lz")
    eventually("unzoom restores the terminal PTY width", lambda: pane_width() == width)
    third.keys(press)
    eventually("held terminal label is in Normal mode", lambda: manager.editor(project, "mode()") == "n")
    third.keys(b"\x12lc")
    active_file = "expand('%:t')"
    eventually("Ctrl-r closes the split without closing the terminal",
               lambda: manager.editor(project, active_file) == file.name)
    third.keys(release)
    assert manager.live()[terminal][2] == pid
    assert manager.editor(project, expression) == "1"
    eventually("split is ready for project Close", lambda: manager.editor(project, "mode()") == "t")
    third.keys(b"\x12e")
    eventually("the tree can be hidden from terminal mode", lambda: manager.editor(project, tree_windows) == "0")
    third.keys(b"\x1c\x0e wc")
    eventually("last client closed", third.exited)
    assert third.result == 0
    with manager.locked() as data:
        assert data["workspaces"][project]["closed"]
        assert terminal in data["terminals"]
    layout = manager.read_json(manager.path(project) / "layout.json")
    assert terminal in json.dumps(layout) and str(file) in json.dumps(layout)
    saved_order = layout["tab_order"]
    assert {"file": str(file)} in saved_order and {"id": terminal} in saved_order
    assert len(saved_order) == len({json.dumps(ref) for ref in saved_order})
    assert manager.live()[terminal], "without a receipt Close must retain the shell"
    assert layout["tree"]["visible"] is False and layout["tree"]["cwd"] == str(subdir)
    fourth = Frontend(source)
    eventually("Close restored the terminal view and hidden tree",
               lambda: manager.editor(project, "mode()") == "t" and manager.editor(project, tree_windows) == "0")
    assert manager.live()[terminal][2] == pid
    assert (tab_column(manager, project, "PTY terminal") < tab_column(manager, project, file.name)) == (
        saved_order.index({"id": terminal}) < saved_order.index({"file": str(file)})
    )
    fourth.keys(b"\x12wc")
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
    fifth.keys(b"\x12wc")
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


def send_text(manager, identifier, text):
    result = manager.tmux("send-keys", "-t", "=" + identifier + ":", "-l", text)
    assert result.returncode == 0, result.stderr


def send_key(manager, identifier, key):
    result = manager.tmux("send-keys", "-t", "=" + identifier + ":", key)
    assert result.returncode == 0, result.stderr


def input_safety(manager, project):
    """Readline editing must block reclamation even when FIONREAD is empty."""
    with manager.locked(True) as data:
        data["workspaces"][project]["closed"] = False
    bare = manager.new_terminal(project)
    typed = manager.new_terminal(project)
    multiline = manager.new_terminal(project)
    edited = manager.new_terminal(project)
    cleared = manager.new_terminal(project)
    raced = manager.new_terminal(project)
    terminals = (bare, typed, multiline, edited, cleared, raced)
    for identifier in terminals:
        eventually("input test terminal reached a shell prompt",
                   lambda: terminal_status(manager, identifier) == "IDLE")
        eventually("Readline state is observable",
                   lambda: reclaim.readline_state(manager, identifier) is not None)
    send_text(manager, typed, "echo TYPED-NOT-SUBMITTED")
    send_text(manager, multiline, "printf 'alpha")
    send_key(manager, multiline, "Enter")
    send_text(manager, multiline, "beta")
    send_text(manager, edited, "abcdef")
    send_key(manager, edited, "Left")
    send_key(manager, edited, "Left")
    send_key(manager, edited, "BSpace")
    send_key(manager, edited, "Home")
    send_text(manager, edited, "X")
    send_text(manager, cleared, "discard")
    send_key(manager, cleared, "C-c")
    send_text(manager, raced, "echo RACE-NOT-SUBMITTED")
    eventually("typed input is non-empty in Readline",
               lambda: reclaim.readline_state(manager, typed).length > 0)
    assert not reclaim.pending_input(manager.live()[typed][3])
    eventually("multiline input is non-empty in Readline",
               lambda: reclaim.readline_state(manager, multiline).length > 0)
    eventually("edited input is non-empty in Readline",
               lambda: reclaim.readline_state(manager, edited).length > 0)
    eventually("cleared input returns to an empty Readline buffer",
               lambda: reclaim.readline_state(manager, cleared).length == 0
               and not reclaim.readline_state(manager, cleared).dirty)
    eventually("race input is non-empty in Readline",
               lambda: reclaim.readline_state(manager, raced).length > 0)
    with manager.locked(True) as data:
        data["workspaces"][project]["closed"] = True
    manager.write_file(manager.store / "reclaim-verified", reclaim.fingerprint(manager) + "\n")
    manager.reap_service(periodic=True)

    def released(identifier):
        live = manager.live()
        return live is not None and identifier not in live and manager.scope("terminal", identifier) == set()

    eventually("bare prompt was safely collected", lambda: released(bare), timeout=40)
    eventually("cleared input was safely collected", lambda: released(cleared), timeout=40)
    for identifier in (typed, multiline, edited, raced):
        assert not released(identifier), "Readline editing input was released"
        assert reclaim.input_retention(manager, identifier), identifier
    print("Readline input retention checks passed.", flush=True)
    for identifier in (typed, multiline, edited, raced):
        send_key(manager, identifier, "C-c")
        eventually("cleared Readline input becomes empty",
                   lambda: reclaim.readline_state(manager, identifier).length == 0
                   and not reclaim.readline_state(manager, identifier).dirty)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        manager.reap_service(periodic=True)
        time.sleep(1)
        if all(released(identifier) for identifier in (typed, multiline, edited, raced)):
            break
    for identifier in (typed, multiline, edited, raced):
        eventually("cleared Readline terminal was safely collected",
                   lambda: released(identifier), timeout=30)
    (manager.store / "reclaim-verified").unlink(missing_ok=True)
    manager.systemctl("stop", manager.reaper + ".timer", manager.reaper + ".service")


def history_safety(manager, project):
    """A dead, unsettled pane must not add tmux notices or duplicate history."""
    with manager.locked(True) as data:
        data["workspaces"][project]["closed"] = False
    terminal = manager.new_terminal(project)
    eventually("history terminal IDLE", lambda: terminal_status(manager, terminal) == "IDLE")
    send(manager, terminal, "printf 'DEAD-PANE-MARKER\\n'")
    eventually("history marker captured",
               lambda: "DEAD-PANE-MARKER" in manager.capture(terminal))
    manager.save_history(terminal)
    saved = manager.history_path(terminal).read_text()
    with manager.locked(True) as data:
        data["workspaces"][project]["closed"] = True
    assert manager.tmux("set-hook", "-gu", "pane-died").returncode == 0
    send(manager, terminal, "exit")
    eventually("history pane is dead before settlement",
               lambda: (manager.live() or {}).get(terminal, (False, False))[1])
    result = subprocess.run([manager.entry, "_terminal_history", terminal],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert "Pane is dead" not in result.stdout, result.stdout[-300:]
    assert result.stdout.count("DEAD-PANE-MARKER") == saved.count("DEAD-PANE-MARKER"), (
        saved.count("DEAD-PANE-MARKER"), result.stdout.count("DEAD-PANE-MARKER"),
        saved[-400:], result.stdout[-500:])
    manager.reap()
    manager.reap()
    after = manager.history_path(terminal).read_text()
    assert "Pane is dead" not in after
    assert after.count("DEAD-PANE-MARKER") == saved.count("DEAD-PANE-MARKER")
    print("Dead-pane history checks passed.", flush=True)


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


def managed_upgrade(base, runtime):
    """Exercise archive Upgrade with a real closed terminal and a periodic reaper."""
    from runtime_copy import copy_runtime

    def run(*args):
        result = subprocess.run(args, capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout.strip()

    # Distinct artifact identities through the regular packager, with matching
    # runtime inputs when testing a committed candidate.
    package = (sys.executable, "-B", ROOT / "scripts/package_release.py", "build",
               "--output-dir", base / "archives")
    old_archive = run(*package, "--official", "--version", "0.0.0", "--revision", "HEAD")
    new_archive = run(*package, "--local")
    upgrade = base / "upgrade"
    upgrade.mkdir(mode=0o700)
    with isolated_environment(upgrade, runtime):
        os.environ["RENORM_TEST_RUN"] = str(base)
        home = upgrade / "home"
        home.mkdir(mode=0o700)
        os.environ["HOME"] = str(home)
        # The test environment normally symlinks to the runtime. An Upgrade
        # can replace it, so give this deployment a private, writable copy.
        private_runtime = upgrade / "data/renormterm/runtime"
        private_runtime.unlink()
        copy_runtime(runtime, private_runtime)
        run("/bin/sh", ROOT / "install.sh", "--archive", old_archive,
            "--local", "--pilot", "--manual", "--preset", "minimal", "--yes")
        entry = home / ".local/bin/renorm"
        installed = load_app("renorm_upgrade_installed", entry.resolve())
        manager = installed.manager()
        source = upgrade / "project"
        source.mkdir()
        project = manager.project_for(source, opening=True)
        terminal = run(entry, "_terminal_new", project)
        try:
            eventually("installed terminal reached a verified prompt",
                       lambda: terminal_status(manager, terminal) == "IDLE"
                       and reclaim.input_retention(manager, terminal) is None)
            send(manager, terminal, "printf 'MANAGED-%s\\n' UPGRADE-OUTPUT")
            eventually("installed terminal returned to its verified prompt",
                       lambda: "MANAGED-UPGRADE-OUTPUT" in manager.capture(terminal)
                       and terminal_status(manager, terminal) == "IDLE"
                       and reclaim.input_retention(manager, terminal) is None)
            run(entry, "close", source)
            with manager.locked() as state:
                assert state["workspaces"][project]["closed"]
            assert reclaim.diagnose(manager, terminal, manager.live()[terminal])[2] == "idle"
            receipt = manager.store / "reclaim-verified"
            script = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); "
                      "app = runpy.run_path(sys.argv[2]); "
                      "from renorm_reclaim import fingerprint; from types import SimpleNamespace; "
                      "print(fingerprint(app['Manager'](SimpleNamespace(**app))))")
            manager.write_file(receipt, run(sys.executable, "-B", "-c", script,
                                            Path(manager.entry).parent, manager.entry) + "\n")
            timer, service = manager.reaper + ".timer", manager.reaper + ".service"
            # Schedule the normal service without firing it immediately, so
            # Upgrade starts with both an active timer and a live IDLE shell.
            run(*manager.worker_args("--unit", manager.reaper, "--on-active=30s",
                                     "--on-unit-inactive=30s", "--timer-property=AccuracySec=1s",
                                     "--property=Type=exec", "--property=RuntimeMaxSec=8s",
                                     "--property=TimeoutStopSec=2s",
                                     f"--property=ExecStopPost=:{manager.entry} _thaw_terminal"),
                "--", manager.entry, "_reap_terminals", "automatic")
            assert manager.systemctl("is-active", timer).stdout.strip() == "active"
            assert manager.systemctl("is-active", service).stdout.strip() == "inactive"
            assert terminal_status(manager, terminal) == "IDLE"
            old = installed.manifest()["artifact_id"]
            output = run(entry, "manage", "upgrade", "--archive", new_archive, "--yes")
            assert "via the installed reaper" in output, output
            current = installed.manifest()
            assert current["artifact_id"] != old and current["previous_artifact_id"] == old
            assert entry.resolve() == Path(current["root"]) / "bin/renorm"
            assert manager.systemctl("is-active", timer).stdout.strip() in ("inactive", "unknown")
            assert manager.systemctl("is-active", service).stdout.strip() in ("inactive", "unknown")
            assert not (manager.store / "frozen-terminal.json").exists()
            assert manager.scope("terminal", terminal) == set()
            assert manager.live() == {}
            restored = next(row for row in manager.terminals() if row["id"] == terminal)
            assert restored["task"] == "Saved" and restored["exit"] == "released", restored
            assert "MANAGED-UPGRADE-OUTPUT" in manager.history(terminal, live=False)
        finally:
            manager.systemctl("stop", manager.reaper + ".timer", manager.reaper + ".service")
            reclaim.thaw(manager)
            manager.stop_scope("terminal", terminal)
            manager.stop_scope("backend")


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
                input_safety(manager, project)
                print("Readline input safety checks passed.", flush=True)
                history_safety(manager, project)
                print("Dead-pane history checks passed.", flush=True)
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
        managed_upgrade(base, deployment.RUNTIME_DATA)
        print("Managed Upgrade with an active periodic reaper passed.", flush=True)
        return
    if args.record:
        manager = deployment.manager()
        with manager.locked():
            manager.write_file(manager.store / "reclaim-verified", reclaim.fingerprint(manager) + "\n")
        print("Host verification recorded.")


if __name__ == "__main__":
    main()
