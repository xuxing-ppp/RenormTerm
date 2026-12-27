"""RenormTerm Settings presentation.

The store, validation and writes live in ``renorm_settings``. This module only
draws the fixed settings page and keeps the originating workspace in sync when
an already-running editor can apply a setting immediately.
"""

import curses
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess as sp
import sys
import time

import renorm_display
import renorm_prompt
import renorm_settings
import renorm_title


SETTINGS_TITLE = "RenormTerm Settings"
SETTINGS_ARGUMENT = "_settings"
SECTIONS = (("appearance", "Appearance"), ("editor", "Editor"), ("preview", "Preview"),
            ("workspace", "Workspace"))
MODE_LABELS = {"pdf": "PDF", "live": "Live PDF", "markdown": "Markdown", "disabled": "Disabled"}
REFRESH_VALUES = (("change", "On change"), ("save", "On save"))
THEME_NOTICE = "Theme saved. Close and reopen the workspace to apply."
THEME_NOTE = "Changes take effect after reopening the workspace."


def _session(app):
    try:
        return app.manager().origin()
    except (OSError, RuntimeError, sp.SubprocessError):
        return None


def _remote(app, session, expression):
    if not session:
        return None
    try:
        value = app.manager().editor(session, expression)
    except (OSError, RuntimeError, sp.SubprocessError):
        return None
    return value


def personal_configuration(app, prompt):
    """Shared action for Settings and Manager, independent of stored preferences."""
    directory = app.CONFIG / "editor"
    choice = prompt.choose("Personal Neovim configuration", [
        ("file", "Open init.lua"),
        ("directory", "Open configuration directory"),
        ("path", "Show path and editing tips"),
    ])
    if not choice:
        return ""
    entry = directory / "init.lua"
    if choice == "path":
        prompt.confirm(f"{entry} — Edit keys in init.lua, plugins in plugins.lua and language tools in tools.lua. Reopen to apply.",
                       [("back", "Back")], "back", ())
        return ""
    target = directory if choice == "directory" else entry
    try:
        session = app.manager().origin()
        if session:
            expression = """luaeval("require('renorm.personal').open('%s')")""" % choice
            if _remote(app, session, expression) != "1":
                raise RuntimeError("Could not open in the workspace editor")
            return "Opened in workspace. Close this menu to edit."
        code = _open_editor(app, prompt, config_path=target)
        if code:
            raise RuntimeError(f"Neovim exited with status {code}")
        return "Reopen the workspace to apply changes."
    except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
        prompt.confirm(f"{target} — {error}", [("back", "Back")], "back", ())
        return ""


def _open_editor(app, prompt, **options):
    prompt.mouse.enable(False)
    curses.def_prog_mode()
    curses.endwin()
    try:
        return app.standalone_nvim(**options)
    finally:
        curses.reset_prog_mode()
        prompt.screen.clear()
        prompt.screen.refresh()
        prompt.mouse.enable(True)


def restore_personal(app, prompt):
    choice = prompt.choose("Load trusted personal configuration and review", [
        ("EditorRestorePlugins", "Personal plugins · plugins.lua"),
        ("EditorRestoreTools", "Personal language tools · tools.lua"),
    ])
    if not choice:
        return ""
    try:
        result = _open_editor(app, prompt, restore=choice)
        if isinstance(result, str):
            return result
        if result:
            raise RuntimeError(f"Neovim exited with status {result}")
        return "Review closed."
    except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
        prompt.confirm(f"{app.CONFIG / 'editor'} — {error}", [("back", "Back")], "back", ())
        return ""


class SettingsUI:
    def __init__(self, app):
        self.app = app
        self.config = app.CONFIG
        self.root = app.ROOT
        self.session = _session(app)
        self.screen = None
        self.mouse = None
        self.prompt = None
        self.focus = "nav"
        self.section = 0
        self.row = 0
        self.offset = 0
        self.notice = ""
        self.notice_role = "hint"
        self.hits = []
        self.data = {}
        self.status = "missing"
        self.catalog = {}
        self.defaults = renorm_settings.defaults()
        try:
            self.migration = renorm_settings.ensure_migrated(app)
        except (OSError, RuntimeError, ValueError, ImportError):
            self.migration = "failed"
        self.reload()

    def reload(self):
        self.data, self.status = renorm_settings.read(self.config, self.root)
        try:
            self.catalog = renorm_settings.load_catalog(self.root)
        except renorm_settings.SettingsError as error:
            self.catalog = {}
            self.notice = str(error)
            self.notice_role = "warning"

    def theme(self):
        value = self.data.get("menu_theme", self.defaults["menu_theme"])
        return value if value in renorm_settings.THEMES else self.defaults["menu_theme"]

    def read_only(self):
        return self.migration == "failed" or self.status in ("malformed", "newer")

    def can_reset_all(self):
        return self.migration != "failed" and self.status != "newer"

    def rows(self):
        section = SECTIONS[self.section][0]
        rows = []
        if section == "appearance":
            rows.append({
                "kind": "menu_theme", "key": "menu_theme", "label": "Theme",
                "value": self.theme(), "options": [("dark", "Dark"), ("light", "Light")],
                "readonly": False, "note": THEME_NOTE,
            })
        elif section == "editor":
            stored_icons = self.data.get("tab_icons", self.defaults["tab_icons"])
            rows.append({
                "kind": "tab_icons", "key": "tab_icons", "label": "Tab icons",
                "value": "on" if stored_icons else "off",
                "options": [("on", "On"), ("off", "Off")],
                "readonly": False, "note": "",
            })
            stored_tabs = self.data.get("temporary_file_tabs", self.defaults["temporary_file_tabs"])
            rows.append({
                "kind": "temporary_file_tabs", "key": "temporary_file_tabs",
                "label": "Temporary file tabs", "value": "on" if stored_tabs else "off",
                "options": [("on", "On"), ("off", "Off")],
                "readonly": False,
                "note": "",
            })
            rows.append({
                "kind": "personal", "label": "Personal configuration",
                "value": "open", "options": [("open", "Open…")], "readonly": True,
            })
            for key, label in (("tree_follow", "Follow current file"), ("tree_hidden", "Show hidden files"),
                               ("tree_ignored", "Show gitignored files")):
                rows.append({"kind": key, "key": key, "label": label,
                             "value": "on" if self.data.get(key, self.defaults[key]) else "off",
                             "options": [("on", "On"), ("off", "Off")], "readonly": False,
                             "note": "Reopen tree"})
        elif section == "workspace":
            for key, label, note in (("workspace_prefix", "Global prefix", "Next connection"),
                                     ("hint_delay", "Shortcut hint delay", "Restart workspace")):
                options = [(v, f"{v} ms" if key == "hint_delay" else v)
                           for v in renorm_settings.BY_KEY[key]["values"]]
                rows.append({"kind": key, "key": key, "label": label, "options": options,
                             "value": self.data.get(key, self.defaults[key]), "readonly": False, "note": note})
        else:
            for ext in sorted(self.catalog):
                entry = self.catalog[ext]
                value = self.data.get("preview_defaults", {}).get(ext, entry["default"])
                options = [(mode, MODE_LABELS.get(mode, mode)) for mode in entry["modes"]]
                options.append(("disabled", "Disabled"))
                rows.append({
                    "kind": "preview", "ext": ext,
                    "label": "." + ext + "  " + entry["name"],
                    "value": value, "options": options, "readonly": False, "note": "",
                })
            stored = self.data.get("typst_save_only", self.defaults["typst_save_only"])
            rows.append({
                "kind": "typst_save_only", "key": "typst_save_only",
                "label": "Typst live-preview refresh",
                "value": "save" if stored else "change",
                "options": list(REFRESH_VALUES),
                "readonly": False, "note": "",
            })
        return rows

    def _value_index(self, row):
        values = [value for value, _ in row["options"]]
        try:
            return values.index(row["value"])
        except ValueError:
            return 0

    def _open_personal(self):
        self._report(personal_configuration(self.app, self.prompt))

    def _change(self, row, step=1):
        if self.read_only() or row["readonly"]:
            return
        values = [value for value, _ in row["options"]]
        index = self._value_index(row)
        value = values[(index + step) % len(values)]
        self._save(row, value)

    def _save(self, row, value):
        self.notice = ""
        self.notice_role = "hint"
        kind = row["kind"]
        try:
            if kind == "typst_save_only":
                renorm_settings.set_value(self.config, self.root,
                                          "typst_save_only", value == "save")
            elif kind == "preview":
                renorm_settings.set_preview(self.config, self.root, row["ext"], value)
            else:
                renorm_settings.set_value(self.config, self.root, row["key"], value)
        except (OSError, renorm_settings.SettingsError) as error:
            self.notice = str(error) or "Could not update settings"
            self.notice_role = "warning"
            return
        self.reload()
        if kind == "menu_theme":
            self.notice = THEME_NOTICE
            self.notice_role = "title"
            return
        self._report("Saved", problems=self._post_write(
            icons=kind == "tab_icons", file_tabs=kind == "temporary_file_tabs"))

    def _apply(self, expression):
        if not self.session:
            return None
        return _remote(self.app, self.session, expression) is not None

    def _apply_icons_runtime(self):
        if not self.session:
            return []
        value = bool(self.data.get("tab_icons", self.defaults["tab_icons"]))
        if self._apply('luaeval("require(\'renorm.settings\').apply_tab_icons(%s)")'
                       % ("true" if value else "false")) is False:
            return ["the running editor could not apply tab icons"]
        return []

    def _apply_file_tabs_runtime(self):
        if not self.session:
            return []
        if self.data.get("temporary_file_tabs", self.defaults["temporary_file_tabs"]):
            return []
        if self._apply('luaeval("require(\'renorm.file_tabs\').promote_all()")') is False:
            return ["the running editor could not promote open file tabs"]
        return []

    def _post_write(self, *, icons=False, file_tabs=False):
        problems = []
        if icons:
            problems.extend(self._apply_icons_runtime())
        if file_tabs:
            problems.extend(self._apply_file_tabs_runtime())
        return problems

    def _report(self, notice, *, problems=()):
        if problems:
            self.notice = notice + "; " + "; ".join(problems) + "."
            self.notice_role = "warning"
            return
        self.notice = notice
        self.notice_role = "title"

    def _reset_current(self):
        if self.read_only():
            return
        rows = self.rows()
        if not rows:
            return
        row = rows[min(self.row, len(rows) - 1)]
        if row["kind"] == "personal":
            return
        if row["readonly"]:
            self.notice = "This setting is overridden for the current session"
            self.notice_role = "warning"
            return
        kind = row["kind"]
        try:
            if kind == "preview":
                renorm_settings.set_preview(self.config, self.root, row["ext"], "default")
            else:
                renorm_settings.reset_key(self.config, self.root, row["key"])
        except (OSError, renorm_settings.SettingsError) as error:
            self.notice = str(error)
            self.notice_role = "warning"
            return
        self.reload()
        if kind == "menu_theme":
            self.notice = THEME_NOTICE
            self.notice_role = "title"
            return
        self._report("Reset", problems=self._post_write(
            icons=kind == "tab_icons", file_tabs=kind == "temporary_file_tabs"))

    def _reset_section(self):
        if self.read_only():
            return
        section = SECTIONS[self.section][0]
        try:
            renorm_settings.reset_section(self.config, self.root, section)
        except (OSError, renorm_settings.SettingsError) as error:
            self.notice = str(error)
            self.notice_role = "warning"
            return
        self.reload()
        if section == "appearance":
            self.notice = THEME_NOTICE
            self.notice_role = "title"
            return
        if section == "editor":
            problems = self._post_write(icons=True, file_tabs=True)
        else:
            problems = self._post_write()
        self._report("Section reset", problems=problems)

    def _reset_all(self):
        if not self.can_reset_all():
            return
        theme_before = self.theme()
        try:
            renorm_settings.reset_all(self.config, self.root,
                                      force=self.status == "malformed")
        except (OSError, renorm_settings.SettingsError) as error:
            self.notice = str(error)
            self.notice_role = "warning"
            return
        self.reload()
        problems = self._post_write(icons=True, file_tabs=True)
        notice = THEME_NOTICE if self.theme() != theme_before else "All settings reset"
        self._report(notice, problems=problems)

    def _reset_dialog(self):
        if self.migration == "failed":
            self.notice = "Legacy settings could not be migrated; Settings is read-only."
            self.notice_role = "warning"
            return
        if self.status == "newer":
            self.notice = "Newer settings are read-only"
            self.notice_role = "warning"
            return
        if self.status == "malformed":
            choice = self.prompt.confirm(
                "Reset damaged settings?",
                [("confirm", "Yes"), ("cancel", "No")], "cancel", ("confirm",))
            if choice == "confirm":
                self._reset_all()
            return
        choice = self.prompt.confirm(
            "Reset stored settings",
            [("current", "Current setting"), ("section", "Current section"),
             ("all", "All settings")],
            "current", ("all",))
        if choice == "current":
            self._reset_current()
        elif choice == "section":
            self._reset_section()
        elif choice == "all":
            self._reset_all()

    def _handle(self, key):
        rows = self.rows()
        if key in ("q", "Q"):
            return True
        if key in ("\x1b", "\x03", renorm_prompt.ESCAPE):
            if self.focus == "content":
                self.focus = "nav"
            return False
        if key in ("1", "2", "3", "4"):
            self.section = int(key) - 1
            self.row = 0
            self.offset = 0
            self.focus = "content"
            return False
        if key == "\t":
            if self.focus == "content":
                self.section = (self.section + 1) % len(SECTIONS)
                self.row = 0
                self.offset = 0
            return False
        if key in ("\n", "\r", curses.KEY_ENTER):
            if self.focus == "nav":
                self.focus = "content"
            elif rows and rows[self.row]["kind"] == "personal":
                self._open_personal()
            return False
        if key == " ":
            if self.focus == "content" and rows:
                row = rows[min(self.row, len(rows) - 1)]
                if row["kind"] == "personal":
                    self._open_personal()
                else:
                    self._change(row, 1)
            return False
        if key in (curses.KEY_UP, "k"):
            if self.focus == "nav":
                self.section = max(0, self.section - 1)
                self.row = 0
                self.offset = 0
            else:
                self.row = max(0, self.row - 1)
        elif key in (curses.KEY_DOWN, "j"):
            if self.focus == "nav":
                self.section = min(len(SECTIONS) - 1, self.section + 1)
                self.row = 0
                self.offset = 0
            else:
                self.row = min(max(0, len(rows) - 1), self.row + 1)
        elif key == curses.KEY_HOME:
            if self.focus == "content":
                self.row = 0
        elif key == curses.KEY_END:
            if self.focus == "content":
                self.row = max(0, len(rows) - 1)
        elif key in (curses.KEY_LEFT, "h"):
            if self.focus == "content" and rows:
                self._change(rows[min(self.row, len(rows) - 1)], -1)
        elif key in (curses.KEY_RIGHT, "l"):
            if self.focus == "content" and rows:
                self._change(rows[min(self.row, len(rows) - 1)], 1)
        elif key == "r":
            if self.focus == "content":
                if self.read_only():
                    self.notice = "Read-only settings"
                    self.notice_role = "warning"
                else:
                    self._reset_current()
        elif key == "R":
            if self.focus == "content":
                self._reset_dialog()
        elif key == curses.KEY_MOUSE:
            self._mouse()
        return False

    def _mouse(self):
        try:
            _, x, y, _, event = self.mouse.getmouse()
        except curses.error:
            return
        if not event & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
            return
        for top, bottom, left, right, action in self.hits:
            if top <= y < bottom and left <= x < right:
                action(x)
                return

    def _draw(self):
        prompt = self.prompt
        if prompt is None or not prompt.frame(SETTINGS_TITLE):
            return
        height, width = prompt.height, prompt.width
        self.hits = []
        narrow = width < 72
        y = 1
        content_x = 2
        if narrow:
            x = 2
            for index, (_, name) in enumerate(SECTIONS):
                text = f"{index + 1} {name}" if width >= 53 else f"{index + 1} {name[:4]}"
                active = index == self.section
                role = "selected" if active and self.focus == "nav" else (
                    "title" if active else "hint")
                prompt.put(y, x, text, role)
                self.hits.append((y, y + 1, x, x + renorm_display.display_width(text),
                                  lambda _x, index=index: self._select_section(index)))
                x += renorm_display.display_width(text) + 3
            y += 1
        else:
            nav_width = 18
            for index, (_, name) in enumerate(SECTIONS):
                active = index == self.section
                role = "selected" if active and self.focus == "nav" else (
                    "title" if active else "body")
                prompt.put(y + index, 2, ("› " if active else "  ") + name, role)
                self.hits.append((y + index, y + index + 1, 2, 2 + nav_width,
                                  lambda _x, index=index: self._select_section(index)))
            content_x = nav_width + 2
        section_name = SECTIONS[self.section][1]
        rows = self.rows()
        selected = min(self.row, max(0, len(rows) - 1))
        self.row = selected
        title = section_name
        if rows:
            title += " › " + ("Preview defaults" if rows[selected]["kind"] == "preview"
                              else rows[selected]["label"])
        prompt.put(y, content_x, renorm_display.clip(title, width - content_x - 2), "title")
        y += 2
        bottom = height - 3
        # Reserve one line for choices only while the content has focus.
        capacity = max(1, bottom - y - (1 if self.focus == "content" else 0))
        offset = self.offset
        if selected < offset:
            offset = selected
        elif selected >= offset + capacity:
            offset = selected - capacity + 1
        offset = max(0, min(offset, max(0, len(rows) - 1)))
        self.offset = offset
        for index in range(offset, min(len(rows), offset + capacity)):
            row = rows[index]
            active = index == selected
            focused = active and self.focus == "content"
            role = "selected" if focused else "body"
            mark = "› " if focused else "  "
            value = next(label for value, label in row["options"] if value == row["value"])
            note = row.get("note", "")
            prefix = mark + row["label"]
            suffix = value + (("  ·  " + note) if note else "")
            room = max(1, width - content_x - 4)
            left = renorm_display.clip(prefix, room)
            gap = max(2, room - renorm_display.display_width(left)
                      - renorm_display.display_width(suffix))
            prompt.put(y, content_x, left, role)
            prompt.put(y, content_x + renorm_display.display_width(left) + gap,
                       renorm_display.clip(suffix, max(1, room - renorm_display.display_width(left) - gap)),
                       role if not note else "hint")
            self.hits.append((y, y + 1, content_x, width - 2,
                              lambda _x, index=index: self._select_row(index)))
            y += 1
            if focused and row["kind"] == "personal":
                prompt.put(y, content_x + 2, "Enter to open init.lua or its directory", "hint")
                y += 1
            elif focused:
                line = "   ".join(
                    ("(•) " if value == row["value"] else "( ) ") + label
                    for value, label in row["options"])
                prompt.put(y, content_x + 2, renorm_display.clip(line, width - content_x - 4),
                           "hint" if row["readonly"] else "body")
                x = content_x + 2
                for value, label in row["options"]:
                    text = ("(•) " if value == row["value"] else "( ) ") + label
                    self.hits.append((y, y + 1, x, x + renorm_display.display_width(text),
                                      lambda _x, row=row, value=value:
                                      self._mouse_value(row, value)))
                    x += renorm_display.display_width(text) + 3
                y += 1
        narrow = width < 72
        if self.focus == "nav":
            hints = ("↑↓ Move  Enter Open  q" if narrow
                     else "↑↓ Move   Enter Open   q Close")
        elif self.migration == "failed":
            hints = ("Read-only  Esc Nav  q" if narrow
                     else "Read-only   Esc Nav   q Close")
        elif self.read_only():
            hints = ("Read-only  " + ("No reset" if self.status == "newer"
                                      else "R Reset all") + "  Esc Nav  q" if narrow
                     else "Read-only  " + ("Reset all unavailable" if self.status == "newer"
                                           else "R Reset all") + "  Esc Nav  q Close")
        else:
            hints = ("↑↓ Move  Space Change  r  R  Esc Nav  q" if narrow
                     else "↑↓ Move   ←→/Space Change   r Reset   R Reset…   Esc Nav   q Close")
        available = width - 4
        if self.notice:
            available = max(8, width - renorm_display.display_width(self.notice) - 4)
        prompt.put(height - 2, 2, renorm_display.clip(hints, available), "hint")
        if self.notice:
            prompt.put(height - 2, max(2, width - renorm_display.display_width(self.notice) - 2),
                       self.notice, self.notice_role)
        if self.migration == "failed":
            prompt.put(height - 3, 2, "Legacy settings could not be migrated; Settings is read-only.",
                       "warning")
        elif self.status == "malformed":
            prompt.put(height - 3, 2, "Settings are damaged; reset all to recover.", "warning")
        elif self.status == "newer":
            prompt.put(height - 3, 2, "Settings were written by a newer version.", "warning")
        prompt.screen.refresh()

    def _select_section(self, index):
        self.section = index
        self.row = 0
        self.offset = 0
        self.focus = "content"

    def _select_row(self, index):
        self.row = index
        self.focus = "content"
        if self.rows()[index]["kind"] == "personal":
            self._open_personal()

    def _mouse_value(self, row, value):
        if not self.read_only() and not row["readonly"]:
            self._save(row, value)

    def _main(self, screen):
        self.screen = screen
        screen.keypad(True)
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.mouse = renorm_prompt.MouseInput(screen)
        self.prompt = renorm_prompt.Prompt(screen, self.theme(), mouse=self.mouse)
        try:
            self.mouse.enable(True)
            redraw = True
            while True:
                if redraw:
                    self._draw()
                redraw = True
                try:
                    key = self.mouse.read()
                except curses.error:
                    continue
                if self._handle(key):
                    break
        finally:
            self.mouse.enable(False)

    def run(self):
        return renorm_prompt.terminal_ui(self._main)


def run_ui(app):
    renorm_title.set_title("RenormTerm | Settings")
    return SettingsUI(app).run()


def run(app):
    if not sys.stdin.isatty():
        raise RuntimeError("A terminal is required for RenormTerm Settings")
    if _session(app):
        return open_settings(app)
    return run_ui(app)


def _terminal_parts(pane):
    command = pane.get("terminal_command") or ""
    if not command:
        return []
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def _pane_id(pane):
    value = pane.get("pane_id")
    if value:
        return str(value)
    identifier = pane.get("id")
    if identifier is None:
        return None
    return f"plugin_{identifier}" if pane.get("is_plugin") else f"terminal_{identifier}"


def _internal_settings_pane(pane):
    if pane.get("is_plugin") or pane.get("exited"):
        return False
    parts = _terminal_parts(pane)
    if SETTINGS_ARGUMENT not in parts:
        return False
    return any(Path(part).name == "renorm" or part.endswith("/bin/renorm") for part in parts)


def _parse_clients(output):
    clients = []
    lines = (output or "").strip().splitlines()
    for line in lines[1:] if lines and "CLIENT_ID" in lines[0].upper() else lines:
        match = re.match(r"^\s*\*?\s*(\d+)\*?\s+(terminal_\d+|plugin_\d+)\b", line)
        if match:
            clients.append({"client": match[1], "pane": match[2]})
    return clients


def _origin_pane():
    return (os.environ.get("ZELLIJ_ORIGIN_PANE_ID")
            or (f"terminal_{os.environ['ZELLIJ_PANE_ID']}"
                if os.environ.get("ZELLIJ_PANE_ID") else None))


def _run_zellij(manager, session, *arguments):
    if session:
        arguments = ("--session", session) + arguments
    return manager.zellij(*arguments)


def _focus_settings(manager, session, pane):
    try:
        _run_zellij(manager, session, "action", "show-floating-panes")
    except (OSError, RuntimeError, sp.SubprocessError):
        pass
    target = _pane_id(pane)
    if not target:
        return False
    origin = _origin_pane()
    clients = []
    try:
        result = _run_zellij(manager, session, "action", "list-clients")
        if result.returncode == 0:
            clients = _parse_clients(result.stdout)
    except (OSError, RuntimeError, sp.SubprocessError):
        clients = []
    selected = [entry for entry in clients if origin and entry["pane"] == origin]
    if not selected and len(clients) == 1:
        selected = clients
    if selected:
        for entry in selected:
            try:
                _run_zellij(manager, session, "pipe", "--name", "renorm-focus-pane",
                            "--args", "client=" + entry["client"], "--", target)
            except (OSError, RuntimeError, sp.SubprocessError):
                pass
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            try:
                result = _run_zellij(manager, session, "action", "list-clients")
                current = _parse_clients(result.stdout) if result.returncode == 0 else []
            except (OSError, RuntimeError, sp.SubprocessError):
                current = []
            if selected and all(any(row["client"] == entry["client"] and row["pane"] == target
                                    for row in current) for entry in selected):
                return True
            time.sleep(0.05)
    try:
        result = _run_zellij(manager, session, "action", "focus-pane-id", target)
        focused = result.returncode == 0
    except (OSError, RuntimeError, sp.SubprocessError):
        focused = False
    if not focused:
        return False
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        panes = manager.panes(session) or []
        existing = next((row for row in panes if _pane_id(row) == target), None)
        if existing is not None:
            if existing.get("is_focused"):
                return True
            try:
                listed = _run_zellij(manager, session, "action", "list-clients")
                current = _parse_clients(listed.stdout) if listed.returncode == 0 else []
            except (OSError, RuntimeError, sp.SubprocessError):
                current = []
            if any(row["pane"] == target for row in current):
                return True
        time.sleep(0.05)
    return False


@contextmanager
def _pane_lock(path):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise RuntimeError(f"Unsafe Settings pane lock: {path}")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def open_settings(app):
    """Open one floating Settings pane for the originating workspace client."""
    manager = app.manager()
    session = manager.origin()
    if not session:
        raise RuntimeError("RenormTerm Settings can only open inside a workspace")
    manager.private(manager.store)
    with _pane_lock(manager.store / "settings-open.lock"):
        panes = manager.panes(session)
        if panes is None:
            raise RuntimeError(f"Could not query workspace: {session}")
        existing = next((pane for pane in panes if _internal_settings_pane(pane)), None)
        if existing is not None:
            if _focus_settings(manager, session, existing):
                return 0
            raise RuntimeError("The existing RenormTerm Settings pane could not be focused")
        with manager.locked() as data:
            record = data["workspaces"].get(session)
            if not record:
                raise RuntimeError(f"Unknown workspace: {session}")
            cwd = Path(record["path"])
        try:
            result = _run_zellij(
                manager, session, "action", "new-pane", "--floating",
                "--width", "100%", "--height", "100%", "--close-on-exit",
                "--name", SETTINGS_TITLE, "--no-focus", "--cwd", str(cwd),
                "--", str(Path(app.ROOT) / "bin/renorm"), SETTINGS_ARGUMENT)
        except (OSError, sp.SubprocessError) as error:
            raise RuntimeError(f"Could not open {SETTINGS_TITLE}: {error}") from error
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or f"Could not open {SETTINGS_TITLE}")
        created = None
        for token in result.stdout.split():
            if re.fullmatch(r"terminal_\d+", token):
                created = token
                break
        deadline = time.monotonic() + 3
        existing = None
        while time.monotonic() < deadline:
            panes = manager.panes(session) or []
            candidates = [pane for pane in panes if _internal_settings_pane(pane)]
            if created:
                existing = next((pane for pane in candidates if _pane_id(pane) == created), None)
            if existing is None and candidates:
                existing = candidates[0]
            if existing is not None:
                break
            time.sleep(0.05)
        if existing is None:
            raise RuntimeError(f"The {SETTINGS_TITLE} pane was not created")
        if not _focus_settings(manager, session, existing):
            raise RuntimeError(f"{SETTINGS_TITLE} opened, but its pane could not be focused")
        return 0
