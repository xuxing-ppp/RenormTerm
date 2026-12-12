"""RenormTerm Settings presentation.

The store, validation and writes live in ``renorm_settings``. This module only
draws the fixed settings page and keeps the originating workspace in sync when
an already-running editor can apply a setting immediately.
"""

import curses
import json
import os
import subprocess as sp
import sys

import renorm_display
import renorm_manager
import renorm_prompt
import renorm_settings
import renorm_title


SETTINGS_TITLE = "RenormTerm Settings"
SETTINGS_ARGUMENT = "_settings"
SECTIONS = (("appearance", "Appearance"), ("editor", "Editor"), ("preview", "Preview"))
MODE_LABELS = {"pdf": "PDF", "live": "Live PDF", "markdown": "Markdown", "disabled": "Disabled"}
REFRESH_VALUES = (("change", "On change"), ("save", "On save"))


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


class SettingsUI:
    def __init__(self, app):
        self.app = app
        self.config = app.CONFIG
        self.root = app.ROOT
        self.session = _session(app)
        self.remote = None
        self.remote_error = None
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
        self.env_theme = os.environ.get("RENORM_MENU_THEME")
        self.defaults = renorm_settings.defaults()
        try:
            self.migration = renorm_settings.ensure_migrated(app)
        except (OSError, RuntimeError, ValueError, ImportError):
            self.migration = "failed"
        self.reload()
        self.query_effective()

    def reload(self):
        self.data, self.status = renorm_settings.read(self.config, self.root)
        try:
            self.catalog = renorm_settings.load_catalog(self.root)
        except renorm_settings.SettingsError as error:
            self.catalog = {}
            self.notice = str(error)
            self.notice_role = "warning"

    def query_effective(self):
        value = _remote(
            self.app, self.session,
            'luaeval("vim.json.encode(require(\'renorm.settings\').effective())")')
        if value:
            try:
                parsed = json.loads(value)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                self.remote = parsed
                self.remote_error = None
                return
        self.remote = None
        if self.session:
            self.remote_error = "The running editor did not report override state."
        else:
            self.remote_error = "local.lua overrides cannot be checked outside a workspace."

    def theme(self):
        # The Python surfaces and Zellij follow the application theme. A
        # local.lua assignment belongs to the editor only.
        if self.env_theme in renorm_settings.THEMES:
            return self.env_theme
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
            effective = self._effective("theme")
            value = (self.env_theme if self.env_theme in renorm_settings.THEMES
                     else effective[0] if effective else self.theme())
            readonly = (self.env_theme in renorm_settings.THEMES
                        or bool(effective and effective[1] == "local.lua"))
            if self.env_theme in renorm_settings.THEMES:
                note = "Environment override (RENORM_MENU_THEME)"
                if effective and effective[0] != self.env_theme:
                    note += "; editor: " + str(effective[0])
            else:
                note = self._override_note("theme", effective)
            rows.append({
                "kind": "menu_theme", "key": "menu_theme", "label": "Theme",
                "value": value, "options": [("dark", "Dark"), ("light", "Light")],
                "readonly": readonly, "note": note,
            })
        elif section == "editor":
            stored_icons = self.data.get("tab_icons", self.defaults["tab_icons"])
            effective = self._effective("tab_icons")
            icon_value = effective[0] if effective else stored_icons
            rows.append({
                "kind": "tab_icons", "key": "tab_icons", "label": "Tab icons",
                "value": "on" if icon_value else "off",
                "options": [("on", "On"), ("off", "Off")],
                "readonly": bool(effective and effective[1] == "local.lua"),
                "note": self._override_note("tab_icons", effective),
            })
            stored_tabs = self.data.get("temporary_file_tabs", self.defaults["temporary_file_tabs"])
            rows.append({
                "kind": "temporary_file_tabs", "key": "temporary_file_tabs",
                "label": "Temporary file tabs", "value": "on" if stored_tabs else "off",
                "options": [("on", "On"), ("off", "Off")],
                "readonly": False,
                "note": "",
            })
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
            effective = self._effective("typst_save_only")
            rows.append({
                "kind": "typst_save_only", "key": "typst_save_only",
                "label": "Typst live-preview refresh",
                "value": "save" if (effective[0] if effective else stored) else "change",
                "options": list(REFRESH_VALUES),
                "readonly": bool(effective and effective[1] == "local.lua"),
                "note": self._override_note("typst_save_only", effective),
            })
        return rows

    def _effective(self, key):
        if self.remote and isinstance(self.remote.get(key), dict):
            entry = self.remote[key]
            value = entry.get("value")
            return value, entry.get("source", "unavailable"), entry.get("stored", value)
        return None

    def _override_note(self, key, effective):
        if effective:
            value, source, stored = effective
            if source == "local.lua":
                return "local.lua override"
            if stored != value:
                if key == "theme":
                    return "stored " + str(stored).capitalize()
                if key == "typst_save_only":
                    return "stored " + ("save" if stored else "change")
                return "stored " + ("On" if stored else "Off")
            return ""
        if self.session:
            return "override state unavailable"
        return "local.lua overrides cannot be checked outside a workspace"

    def _value_index(self, row):
        values = [value for value, _ in row["options"]]
        try:
            return values.index(row["value"])
        except ValueError:
            return 0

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
            if kind == "menu_theme":
                renorm_settings.set_value(self.config, self.root, "menu_theme", value)
            elif kind == "tab_icons":
                renorm_settings.set_value(self.config, self.root, "tab_icons", value == "on")
            elif kind == "temporary_file_tabs":
                renorm_settings.set_value(self.config, self.root,
                                          "temporary_file_tabs", value == "on")
            elif kind == "typst_save_only":
                renorm_settings.set_value(self.config, self.root,
                                          "typst_save_only", value == "save")
            elif kind == "preview":
                renorm_settings.set_preview(self.config, self.root, row["ext"], value)
        except (OSError, renorm_settings.SettingsError) as error:
            self.notice = str(error) or "Could not update settings"
            self.notice_role = "warning"
            return
        self.reload()
        problems, expected = self._post_write(
            theme=kind == "menu_theme", icons=kind == "tab_icons",
            file_tabs=kind == "temporary_file_tabs")
        self._report("Saved", key=row.get("key"), expected=expected, problems=problems)

    def _apply(self, expression):
        if not self.session:
            return None
        return _remote(self.app, self.session, expression) is not None

    def _apply_zellij_theme(self, value):
        if not self.session:
            return None
        action = "set-dark-theme" if value == "dark" else "set-light-theme"
        try:
            result = self.app.manager().zellij(
                "--session", self.session, "action", action)
        except (OSError, RuntimeError, sp.SubprocessError):
            return False
        return result.returncode == 0

    def _apply_theme_runtime(self):
        problems = []
        target = self.theme()
        state = self._effective("theme")
        source = state[1] if state else None
        if self.session:
            if source is None:
                problems.append("the editor theme could not be verified")
            elif source != "local.lua":
                if self._apply('luaeval("require(\'renorm.settings\').apply_theme(\'%s\')")'
                               % target) is False:
                    problems.append("the running editor could not apply the theme")
            if self._apply_zellij_theme(target) is False:
                problems.append("the Zellij theme could not be applied")
        return problems, ({"theme": target}
                          if source is not None and source != "local.lua" else {})

    def _apply_icons_runtime(self):
        state = self._effective("tab_icons")
        source = state[1] if state else None
        value = bool(self.data.get("tab_icons", self.defaults["tab_icons"]))
        if not self.session:
            return [], {}
        if source is None:
            return ["the tab icon setting could not be verified"], {}
        if source == "local.lua":
            return [], {}
        if self._apply('luaeval("require(\'renorm.settings\').apply_tab_icons(%s)")'
                       % ("true" if value else "false")) is False:
            return ["the running editor could not apply tab icons"], {"tab_icons": value}
        return [], {"tab_icons": value}

    def _apply_file_tabs_runtime(self):
        if not self.session:
            return []
        if self.data.get("temporary_file_tabs", self.defaults["temporary_file_tabs"]):
            return []
        if self._apply('luaeval("require(\'renorm.file_tabs\').promote_all()")') is False:
            return ["the running editor could not promote open file tabs"]
        return []

    def _post_write(self, *, theme=False, icons=False, file_tabs=False):
        problems = []
        expected = {}
        if theme:
            found, values = self._apply_theme_runtime()
            problems.extend(found)
            expected.update(values)
        if icons:
            found, values = self._apply_icons_runtime()
            problems.extend(found)
            expected.update(values)
        if file_tabs:
            problems.extend(self._apply_file_tabs_runtime())
        self.query_effective()
        self._refresh_theme()
        return problems, expected

    def _source(self, key):
        state = self._effective(self._state_key(key))
        return state[1] if state else None

    def _overridden(self, key):
        if key == "theme" and self.env_theme in renorm_settings.THEMES:
            return True
        return self._source(key) == "local.lua"

    @staticmethod
    def _state_key(key):
        return "theme" if key == "menu_theme" else key

    def _report(self, notice, *, key=None, expected=None, problems=(), all_keys=()):
        if problems:
            self.notice = notice + "; " + "; ".join(problems) + "."
            self.notice_role = "warning"
            return
        expected = expected or {}
        for name, value in expected.items():
            state = self._effective(name)
            if not state or state[0] != value:
                self.notice = notice + "; the editor did not apply it."
                self.notice_role = "warning"
                return
        if self.session and self.remote is None and (key or all_keys):
            self.notice = notice + "; override state could not be verified."
            self.notice_role = "warning"
            return
        if all_keys:
            if any(self._overridden(name) for name in all_keys):
                self.notice = notice + "; active overrides still apply."
                self.notice_role = "title"
                return
        elif key:
            source = self._source(key)
            if source == "local.lua":
                self.notice = notice + "; the local.lua override remains active."
                self.notice_role = "title"
                return
            if source == "environment":
                self.notice = notice + "; the environment override remains active."
                self.notice_role = "title"
                return
        self.notice = notice
        self.notice_role = "title"

    def _refresh_theme(self):
        if self.screen is not None:
            self.prompt = renorm_prompt.Prompt(self.screen, self.theme(), mouse=self.mouse)

    def _reset_current(self):
        if self.read_only():
            return
        rows = self.rows()
        if not rows:
            return
        row = rows[min(self.row, len(rows) - 1)]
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
        key = row.get("key")
        problems, expected = self._post_write(
            theme=kind == "menu_theme", icons=kind == "tab_icons",
            file_tabs=kind == "temporary_file_tabs")
        self._report("Reset", key=key, expected=expected, problems=problems)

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
            problems, expected = self._post_write(theme=True)
            key = "menu_theme"
        elif section == "editor":
            problems, expected = self._post_write(icons=True, file_tabs=True)
            key = "tab_icons"
        else:
            problems, expected = self._post_write()
            key = None
        self._report("Section reset", key=key, expected=expected, problems=problems)

    def _reset_all(self):
        if not self.can_reset_all():
            return
        try:
            renorm_settings.reset_all(self.config, self.root,
                                      force=self.status == "malformed")
        except (OSError, renorm_settings.SettingsError) as error:
            self.notice = str(error)
            self.notice_role = "warning"
            return
        self.reload()
        problems, expected = self._post_write(theme=True, icons=True, file_tabs=True)
        self._report("All settings reset", key="theme", expected=expected,
                     problems=problems,
                     all_keys=("theme", "tab_icons", "typst_save_only"))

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
        if key in ("1", "2", "3"):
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
                return False
            if rows:
                self._change(rows[min(self.row, len(rows) - 1)])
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
        elif key in (curses.KEY_RIGHT, "l", " "):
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
                text = f"{index + 1} {name}"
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
            if focused:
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
            hints = ("↑↓ Move  ←→ Change  Enter  r  R  Esc Nav  q" if narrow
                     else "↑↓ Move   ←→ Change   Enter Select   r Reset   R Reset…   Esc Nav   q Close")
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
        elif self.remote_error:
            prompt.put(height - 3, 2, renorm_display.clip(self.remote_error, width - 4), "hint")
        prompt.screen.refresh()

    def _select_section(self, index):
        self.section = index
        self.row = 0
        self.offset = 0
        self.focus = "content"

    def _select_row(self, index):
        self.row = index
        self.focus = "content"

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


def open_settings(app):
    return renorm_manager.open_workspace(
        app, argument=SETTINGS_ARGUMENT, title=SETTINGS_TITLE, namespace="settings")
