#!/usr/bin/env python3
"""Preference store, migration and preview catalog checks."""

import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import termios
from types import SimpleNamespace
import time
import unittest
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

import renorm_manage
import renorm_settings
import renorm_settings_ui


EXPECTED = {
    "csv": ("CSV table", "markdown", ("pdf", "markdown")),
    "docx": ("Word document", "pdf", ("pdf", "markdown")),
    "epub": ("EPUB book", "pdf", ("pdf", "markdown")),
    "htm": ("HTML document", "markdown", ("pdf", "markdown")),
    "html": ("HTML document", "markdown", ("pdf", "markdown")),
    "md": ("Markdown document", "markdown", ("pdf", "markdown")),
    "markdown": ("Markdown document", "markdown", ("pdf", "markdown")),
    "odt": ("OpenDocument text", "pdf", ("pdf", "markdown")),
    "org": ("Org document", "markdown", ("pdf", "markdown")),
    "pptx": ("PowerPoint presentation", "pdf", ("pdf", "markdown")),
    "rst": ("reStructuredText document", "markdown", ("pdf", "markdown")),
    "rtf": ("Rich Text document", "markdown", ("pdf", "markdown")),
    "tex": ("LaTeX document", "markdown", ("pdf", "markdown")),
    "typ": ("Typst document", "live", ("pdf", "live", "markdown")),
    "xlsx": ("Excel spreadsheet", "markdown", ("pdf", "markdown")),
}


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.config = self.base / "config/renormterm"
        self.state = self.base / "state/renormterm"
        self.config.mkdir(parents=True)
        (self.state / "nvim").mkdir(parents=True)

    def app(self):
        return SimpleNamespace(CONFIG=self.config, STATE=self.state, ROOT=ROOT)

    def write(self, data):
        (self.config / "settings.json").write_text(json.dumps(data))

    def read(self):
        return json.loads((self.config / "settings.json").read_text())

    def test_catalog_matches_previous_preview_metadata(self):
        catalog = renorm_settings.load_catalog(ROOT)
        self.assertEqual(sorted(catalog), sorted(EXPECTED))
        for ext, (name, default, modes) in EXPECTED.items():
            entry = catalog[ext]
            self.assertEqual(entry["name"], name)
            self.assertEqual(entry["default"], default)
            self.assertEqual(tuple(entry["modes"]), modes)

    def test_missing_store_has_defaults_and_no_file(self):
        data, status = renorm_settings.read(self.config, ROOT)
        self.assertEqual(status, "missing")
        self.assertEqual(renorm_settings.defaults(), {
            "menu_theme": "dark", "tab_icons": True,
            "temporary_file_tabs": True, "typst_save_only": False,
            "tree_follow": False, "tree_hidden": False, "tree_ignored": True,
            "workspace_prefix": "Ctrl+r", "hint_delay": 250,
        })
        self.assertEqual(data, {"version": 1})
        self.assertFalse((self.config / "settings.json").exists())

    def test_values_are_sparse_and_unknown_keys_survive(self):
        self.write({"version": 1, "tab_icons": True, "unknown": {"keep": 1}})
        renorm_settings.set_value(self.config, ROOT, "tab_icons", False)
        renorm_settings.set_value(self.config, ROOT, "menu_theme", "light")
        data = self.read()
        self.assertEqual(data["tab_icons"], False)
        self.assertEqual(data["menu_theme"], "light")
        self.assertEqual(data["unknown"], {"keep": 1})
        renorm_settings.set_value(self.config, ROOT, "tab_icons", True)
        self.assertNotIn("tab_icons", self.read())

    def test_preview_overrides_validate_and_reset(self):
        renorm_settings.set_preview(self.config, ROOT, "docx", "markdown")
        self.assertEqual(self.read()["preview_defaults"], {"docx": "markdown"})
        renorm_settings.set_preview(self.config, ROOT, "docx", "default")
        self.assertNotIn("preview_defaults", self.read())
        with self.assertRaises(renorm_settings.SettingsError):
            renorm_settings.set_preview(self.config, ROOT, "docx", "live")
        with self.assertRaises(renorm_settings.SettingsError):
            renorm_settings.set_preview(self.config, ROOT, "nope", "pdf")

    def test_malformed_and_newer_stores(self):
        self.write({"version": 2, "tab_icons": False})
        self.assertEqual(renorm_settings.read(self.config, ROOT)[1], "newer")
        with self.assertRaises(renorm_settings.SettingsError):
            renorm_settings.set_value(self.config, ROOT, "tab_icons", True)
        with self.assertRaises(renorm_settings.SettingsError):
            renorm_settings.reset_all(self.config, ROOT)
        with self.assertRaises(renorm_settings.SettingsError):
            renorm_settings.reset_all(self.config, ROOT, force=True)
        self.assertEqual(self.read()["version"], 2)

        (self.config / "settings.json").write_text("{broken")
        self.assertEqual(renorm_settings.read(self.config, ROOT)[1], "malformed")
        with self.assertRaises(renorm_settings.SettingsError):
            renorm_settings.set_value(self.config, ROOT, "tab_icons", False)
        renorm_settings.reset_all(self.config, ROOT, force=True)
        self.assertEqual(self.read(), {"version": 1})

    def test_migration_creates_store_and_renames_originals(self):
        (self.config / "menu-theme").write_text("light\n")
        (self.config / "tab-icons").write_text("off\n")
        (self.config / "file-tabs").write_text("persistent\n")
        (self.state / "nvim/preview-settings.json").write_text(json.dumps({
            "docx": "markdown", "typ": "pdf", "xlsx": "edit", "unknown": "pdf"}))
        self.assertEqual(renorm_settings.ensure_migrated(self.app()), "migrated")
        self.assertEqual(self.read()["menu_theme"], "light")
        self.assertEqual(self.read()["tab_icons"], False)
        self.assertEqual(self.read()["temporary_file_tabs"], False)
        self.assertEqual(self.read()["preview_defaults"], {"docx": "markdown", "typ": "pdf"})
        self.assertTrue((self.config / "menu-theme.migrated").exists())
        self.assertTrue((self.config / "tab-icons.migrated").exists())
        self.assertTrue((self.config / "file-tabs.migrated").exists())
        self.assertTrue((self.state / "nvim/preview-settings.json.migrated").exists())
        self.assertEqual(renorm_settings.ensure_migrated(self.app()), "existing")

    def test_migration_keeps_original_when_migrated_name_exists(self):
        (self.config / "tab-icons").write_text("off\n")
        (self.config / "tab-icons.migrated").write_text("older\n")
        self.assertEqual(renorm_settings.ensure_migrated(self.app()), "migrated")
        self.assertTrue((self.config / "tab-icons").exists())
        self.assertEqual((self.config / "tab-icons.migrated").read_text(), "older\n")

    def test_non_file_legacy_path_is_left_alone(self):
        (self.config / "tab-icons").mkdir()
        self.assertEqual(renorm_settings.ensure_migrated(self.app()), "missing")
        self.assertTrue((self.config / "tab-icons").is_dir())
        self.assertFalse((self.config / "settings.json").exists())

    def test_existing_store_wins_over_legacy(self):
        self.write({"version": 1, "tab_icons": False})
        (self.config / "tab-icons").write_text("on\n")
        self.assertEqual(renorm_settings.ensure_migrated(self.app()), "existing")
        self.assertFalse((self.config / "tab-icons.migrated").exists())

    def test_invalid_legacy_values_are_ignored_before_renaming(self):
        (self.config / "menu-theme").write_text("purple\n")
        (self.config / "tab-icons").write_text("maybe\n")
        (self.state / "nvim/preview-settings.json").write_text("{broken")
        self.assertEqual(renorm_settings.ensure_migrated(self.app()), "migrated")
        self.assertEqual(self.read(), {"version": 1})
        self.assertTrue((self.config / "menu-theme.migrated").exists())

    def test_concurrent_key_updates_do_not_lose_each_other(self):
        renorm_settings.set_value(self.config, ROOT, "tab_icons", False)
        script = (
            "import sys; sys.path.insert(0, %r); import renorm_settings as s; "
            "s.set_value(%r, %r, %r, %r)"
            % (str(ROOT / "bin"), str(self.config), str(ROOT), "menu_theme", "light"))
        process = subprocess.Popen([sys.executable, "-B", "-c", script])
        renorm_settings.set_value(self.config, ROOT, "typst_save_only", True)
        self.assertEqual(process.wait(timeout=5), 0)
        data = self.read()
        self.assertFalse(data["tab_icons"])
        self.assertEqual(data["menu_theme"], "light")
        self.assertTrue(data["typst_save_only"])

    def test_lock_is_independent_and_bounded(self):
        with renorm_settings.locked(self.config):
            with self.assertRaises(renorm_settings.SettingsError):
                with renorm_settings.locked(self.config, timeout=0.05):
                    pass

    def test_settings_symlink_is_never_replaced(self):
        target = self.base / "outside.json"
        target.write_text('{"version": 1}')
        (self.config / "settings.json").symlink_to(target)
        self.assertEqual(renorm_settings.read(self.config, ROOT)[1], "malformed")
        with self.assertRaises(renorm_settings.SettingsError):
            renorm_settings.set_value(self.config, ROOT, "tab_icons", False)
        with self.assertRaises(renorm_settings.SettingsError):
            renorm_settings.reset_all(self.config, ROOT, force=True)
        self.assertTrue((self.config / "settings.json").is_symlink())
        self.assertEqual(target.read_text(), '{"version": 1}')

    def test_theme_setting_drives_manager_palette(self):
        self.assertEqual(renorm_manage.menu_theme(self.app()), "dark")
        renorm_settings.set_value(self.config, ROOT, "menu_theme", "light")
        self.assertEqual(renorm_manage.menu_theme(self.app()), "light")

    def test_cli_set_and_preview(self):
        command = [sys.executable, "-B", str(ROOT / "bin/renorm_settings.py"),
                   "--config", str(self.config), "--state", str(self.state)]
        result = subprocess.run(command + ["set", "tab_icons", "off"],
                                text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = subprocess.run(command + ["preview", "docx", "markdown"],
                                text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read()["tab_icons"], False)
        self.assertEqual(self.read()["preview_defaults"], {"docx": "markdown"})
        result = subprocess.run(command + ["preview", "docx", "live"],
                                text=True, capture_output=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unknown preview method", result.stderr)


class FakePrompt:
    def __init__(self, height=30, width=100):
        self.height = height
        self.width = width
        self.lines = []
        self.screen = self

    def frame(self, title):
        return True

    def put(self, y, x, text, role):
        self.lines.append((y, x, text, role))

    def refresh(self):
        pass


class FakeWorkspace:
    """Stateful editor stand-in for runtime Settings checks."""

    def __init__(self, config, *, icons=True, typst=False, editor_failure=False):
        self.config = Path(config)
        self.icons = icons
        self.typst = typst
        self.editor_failure = editor_failure
        self.calls = []

    def origin(self):
        return "renormterm-abcdef012345"

    def editor(self, _session, expression):
        self.calls.append(expression)
        if self.editor_failure:
            return None
        match = re.search(r"apply_tab_icons\((true|false)\)", expression)
        if match:
            self.icons = match.group(1) == "true"
            return "1"
        return "1"


class SettingsUITests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.config = self.base / "config/renormterm"
        self.state = self.base / "state/renormterm"
        self.config.mkdir(parents=True)

    def app(self):
        manager = SimpleNamespace(origin=lambda: None, editor=lambda *args: None)
        return SimpleNamespace(CONFIG=self.config, STATE=self.state, ROOT=ROOT,
                               host=SimpleNamespace(DARWIN=False), manager=lambda: manager)

    def workspace(self, **kwargs):
        fake = FakeWorkspace(self.config, **kwargs)
        app = SimpleNamespace(CONFIG=self.config, STATE=self.state, ROOT=ROOT,
                              host=SimpleNamespace(DARWIN=True), manager=lambda: fake)
        return fake, app

    def test_rows_cover_the_fixed_sections(self):
        ui = renorm_settings_ui.SettingsUI(self.app())
        self.assertEqual(len(ui.rows()), 1)
        ui.section = 1
        self.assertEqual([row["kind"] for row in ui.rows()],
                         ["tab_icons", "temporary_file_tabs", "tree_follow", "tree_hidden", "tree_ignored"]
                         + ["personal"] * 5)
        ui.section = 2
        rows = ui.rows()
        self.assertEqual(sum(row["kind"] == "preview" for row in rows), len(EXPECTED))
        self.assertFalse(any(row["kind"] == "feature" for row in rows))
        self.assertEqual(rows[-1]["kind"], "typst_save_only")
        self.assertIn(".docx  Word document", [row.get("label") for row in rows])

    def test_checking_is_visible_without_showing_unverified_counts(self):
        ui = renorm_settings_ui.SettingsUI(self.app())
        ui._checking = mock.Mock()
        for section in ("1", "5"):
            ui._handle(section)
            ui.prompt = FakePrompt(height=16, width=48)
            ui._draw()
            output = " ".join(line[2] for line in ui.prompt.lines)
            self.assertIn("Checking language tools", output)
            self.assertNotIn("Not checked", output)
            self.assertNotIn("2/2 on", output)

    def test_workspace_languages_apply_and_expand_on_click(self):
        fake, app = self.workspace()
        ui = renorm_settings_ui.SettingsUI(app)
        ui._handle("3")
        self.assertEqual(len(renorm_settings_ui.SECTIONS), 5)
        self.assertEqual(ui.rows()[0]["kind"], "preview")
        ui._handle("5")
        ui.prompt = FakePrompt(height=16, width=48)
        ui._draw()
        hit = ui.hits[len(renorm_settings_ui.SECTIONS)]
        ui.mouse = SimpleNamespace(getmouse=lambda: (
            0, hit[2], hit[0], 0, renorm_settings_ui.curses.BUTTON1_CLICKED))
        ui._mouse()
        self.assertEqual(ui.rows()[1]["role"], "lsp")
        ui._handle("j")
        with mock.patch.object(renorm_settings_ui.renorm_manager, "save_language_settings",
                               return_value=([], [], True)) as save:
            ui._handle(" ")
            save.assert_called_once_with(app, {("python", "lsp"): False}, None, workspace=fake.origin())
        self.assertIn("updated", ui.notice)
        self.assertFalse((self.config / "config.json").exists())
        self.assertFalse(fake.calls)

    def test_invalid_config_keeps_switches_read_only_and_preserves_preferences(self):
        path = self.config / "config.json"
        path.write_text('{"version":2}')
        ui = renorm_settings_ui.SettingsUI(self.app())
        ui._handle("5")
        self.assertTrue(ui.switch_error)
        self.assertFalse(ui.rows())
        ui._handle(" ")
        ui._handle("3")
        self.assertFalse(any(row["kind"] == "feature" for row in ui.rows()))
        ui._handle("1")
        ui._handle(" ")
        self.assertEqual(ui.theme(), "light")
        self.assertEqual(path.read_text(), '{"version":2}')

    def test_workspace_and_tree_settings(self):
        ui = renorm_settings_ui.SettingsUI(self.app())
        ui._handle("4")
        self.assertEqual((ui.focus, ui.section), ("content", 3))
        self.assertEqual([r["value"] for r in ui.rows()], ["Ctrl+r", 250])
        ui._handle(" ")
        ui._handle("j")
        ui._change(ui.rows()[1], -1)
        self.assertEqual(ui.data, {"version": 1, "workspace_prefix": "Ctrl+g", "hint_delay": 0})
        ui._handle("r")
        self.assertEqual(ui.data["hint_delay"], 0)
        ui.prompt = mock.Mock()
        ui.prompt.confirm.return_value = "current"
        ui._handle("R")
        self.assertNotIn("hint_delay", ui.data)
        ui._handle("2")
        for row in ui.rows()[2:]:
            ui._change(row)
        self.assertEqual([ui.data[k] for k in ("tree_hidden", "tree_follow", "tree_ignored")], [True, True, False])
        ui._reset_section()
        self.assertEqual(ui.data, {"version": 1, "workspace_prefix": "Ctrl+g"})
        ui._handle("4")
        ui._reset_section()
        self.assertEqual(ui.data, {"version": 1})
        for key, value in (("hint_delay", False), ("hint_delay", 10), ("hint_delay", 250.0),
                           ("workspace_prefix", "Space"), ("tree_ignored", "off")):
            with self.assertRaises(renorm_settings.SettingsError):
                renorm_settings.validate({"version": 1, key: value})

    def test_theme_write_persists_without_runtime_changes(self):
        fake, app = self.workspace()
        ui = renorm_settings_ui.SettingsUI(app)
        self.assertEqual(fake.calls, [])
        ui._save(ui.rows()[0], "light")
        self.assertEqual(renorm_settings.read(self.config, ROOT)[0]["menu_theme"], "light")
        self.assertEqual(ui.notice, renorm_settings_ui.THEME_NOTICE)
        self.assertEqual(ui.notice_role, "title")
        self.assertEqual(fake.calls, [])
        row = ui.rows()[0]
        self.assertEqual(row["value"], "light")
        self.assertEqual(row["note"], renorm_settings_ui.THEME_NOTE)
        self.assertFalse(row["readonly"])
        fresh = renorm_settings_ui.SettingsUI(app)
        self.assertEqual(fresh.rows()[0]["value"], "light")
        self.assertEqual(renorm_manage.menu_theme(app), "light")

    def test_standalone_theme_write_uses_restart_semantics(self):
        ui = renorm_settings_ui.SettingsUI(self.app())
        ui._save(ui.rows()[0], "light")
        self.assertEqual(renorm_settings.read(self.config, ROOT)[0]["menu_theme"], "light")
        self.assertEqual(ui.notice, renorm_settings_ui.THEME_NOTICE)
        self.assertEqual(ui.rows()[0]["value"], "light")

    def test_repeated_theme_changes_only_update_the_store(self):
        fake, app = self.workspace()
        ui = renorm_settings_ui.SettingsUI(app)
        ui._save(ui.rows()[0], "light")
        ui._save(ui.rows()[0], "dark")
        self.assertEqual(renorm_settings.read(self.config, ROOT)[0], {"version": 1})
        self.assertEqual(ui.notice, renorm_settings_ui.THEME_NOTICE)
        self.assertEqual(fake.calls, [])

    def test_theme_current_reset_uses_restart_semantics(self):
        renorm_settings.set_value(self.config, ROOT, "menu_theme", "light")
        fake, app = self.workspace()
        ui = renorm_settings_ui.SettingsUI(app)
        ui._reset_current()
        self.assertNotIn("menu_theme", renorm_settings.read(self.config, ROOT)[0])
        self.assertEqual(ui.notice, renorm_settings_ui.THEME_NOTICE)
        self.assertEqual(fake.calls, [])

    def test_theme_section_reset_uses_restart_semantics(self):
        renorm_settings.set_value(self.config, ROOT, "menu_theme", "light")
        fake, app = self.workspace()
        ui = renorm_settings_ui.SettingsUI(app)
        ui._reset_section()
        self.assertNotIn("menu_theme", renorm_settings.read(self.config, ROOT)[0])
        self.assertEqual(ui.notice, renorm_settings_ui.THEME_NOTICE)
        self.assertEqual(fake.calls, [])

    def test_reset_all_from_light_uses_restart_notice(self):
        renorm_settings.set_value(self.config, ROOT, "menu_theme", "light")
        renorm_settings.set_value(self.config, ROOT, "tab_icons", False)
        renorm_settings.set_value(self.config, ROOT, "typst_save_only", True)
        fake, app = self.workspace(icons=False, typst=True)
        ui = renorm_settings_ui.SettingsUI(app)
        ui._reset_all()
        self.assertEqual(renorm_settings.read(self.config, ROOT)[0], {"version": 1})
        self.assertEqual(ui.notice, renorm_settings_ui.THEME_NOTICE)
        self.assertTrue(fake.icons)
        self.assertTrue(any("apply_tab_icons(true)" in call for call in fake.calls))

    def test_reset_all_without_theme_change_keeps_general_notice(self):
        renorm_settings.set_value(self.config, ROOT, "tab_icons", False)
        fake, app = self.workspace(icons=False)
        ui = renorm_settings_ui.SettingsUI(app)
        ui._reset_all()
        self.assertEqual(ui.notice, "All preferences reset")
        self.assertTrue(fake.icons)

    def test_workspace_writes_use_the_existing_editor_rpc(self):
        fake, app = self.workspace(icons=True)
        ui = renorm_settings_ui.SettingsUI(app)
        ui.section = 1
        icons, tabs = ui.rows()[:2]
        ui._save(icons, "off")
        self.assertFalse(fake.icons)
        ui._save(tabs, "off")
        self.assertFalse(renorm_settings.read(self.config, ROOT)[0]["tab_icons"])
        self.assertFalse(renorm_settings.read(self.config, ROOT)[0]["temporary_file_tabs"])
        self.assertTrue(any("apply_tab_icons(false)" in call for call in fake.calls))
        self.assertTrue(any("promote_all()" in call for call in fake.calls))

    def test_personal_action_reuses_editor_and_does_not_save_or_reset(self):
        fake, app = self.workspace()
        ui = renorm_settings_ui.SettingsUI(app)
        ui.prompt = mock.Mock()
        ui._handle("2")
        for i, row in enumerate(ui.rows()):
            if row["kind"] == "personal":
                ui._select_row(i)
        self.assertEqual(len(fake.calls), 5)
        for choice, expression in zip(("file", "plugins", "tools", "lazy", "directory"), fake.calls):
            self.assertIn(f"open('{choice}')", expression)
        ui._handle("\n")
        self.assertIn("open('directory')", fake.calls[-1])
        ui._handle("r")
        self.assertFalse((self.config / "settings.json").exists())

    def test_personal_action_shows_path_if_workspace_editor_is_unavailable(self):
        fake, app = self.workspace(editor_failure=True)
        prompt = mock.Mock()
        prompt.choose.return_value = "file"
        renorm_settings_ui.personal_configuration(app, prompt)
        self.assertIn(str(self.config / "editor/init.lua"), prompt.confirm.call_args.args[0])
        self.assertEqual(len(fake.calls), 1)

    def test_standalone_repair_restores_menu_on_failure(self):
        app = self.app()
        app.standalone_nvim = mock.Mock(side_effect=RuntimeError("Unavailable"))
        prompt = mock.Mock()
        prompt.choose.return_value = "directory"
        with mock.patch.object(renorm_settings_ui, "curses") as terminal:
            renorm_settings_ui.personal_configuration(app, prompt)
        app.standalone_nvim.assert_called_once_with(config_path=self.config / "editor")
        terminal.reset_prog_mode.assert_called_once()
        self.assertEqual(prompt.mouse.enable.call_args_list, [mock.call(False), mock.call(True)])
        self.assertIn("Unavailable", prompt.confirm.call_args.args[0])

    def test_reset_applies_default_tab_icons(self):
        renorm_settings.set_value(self.config, ROOT, "tab_icons", False)
        fake, app = self.workspace(icons=False)
        ui = renorm_settings_ui.SettingsUI(app)
        ui.section = 1
        ui._reset_current()
        self.assertNotIn("tab_icons", renorm_settings.read(self.config, ROOT)[0])
        self.assertTrue(fake.icons)
        self.assertTrue(any("apply_tab_icons(true)" in call for call in fake.calls))
        self.assertEqual(ui.notice, "Reset")

    def test_workspace_rpc_failure_is_reported_but_store_keeps_value(self):
        fake, app = self.workspace(editor_failure=True)
        ui = renorm_settings_ui.SettingsUI(app)
        ui.section = 1
        ui._save(ui.rows()[0], "off")
        self.assertFalse(renorm_settings.read(self.config, ROOT)[0]["tab_icons"])
        self.assertEqual(ui.notice, "Saved; the running editor could not apply tab icons.")
        self.assertEqual(ui.notice_role, "warning")

    def test_keyboard_navigation_matches_manager(self):
        ui = renorm_settings_ui.SettingsUI(self.app())
        self.assertEqual(ui.focus, "nav")
        self.assertFalse(ui._handle("j"))
        self.assertEqual((ui.focus, ui.section), ("nav", 1))
        self.assertFalse(ui._handle("k"))
        self.assertEqual((ui.focus, ui.section), ("nav", 0))
        self.assertFalse(ui._handle("\n"))
        self.assertEqual(ui.focus, "content")
        self.assertFalse(ui._handle("\x1b"))
        self.assertEqual(ui.focus, "nav")
        self.assertFalse(ui._handle("\x1b"))
        self.assertEqual(ui.focus, "nav")
        self.assertTrue(ui._handle("q"))
        self.assertFalse(ui._handle("2"))
        self.assertEqual((ui.focus, ui.section), ("content", 1))
        self.assertFalse(ui._handle("\x1b"))
        self.assertEqual(ui.focus, "nav")
        self.assertTrue(ui._handle("Q"))

    def test_space_changes_the_focused_setting_and_enter_does_not(self):
        ui = renorm_settings_ui.SettingsUI(self.app())
        ui.section = 1
        ui.rows()
        ui.focus = "content"
        ui._handle("\n")
        self.assertFalse((self.config / "settings.json").exists())
        ui._handle(" ")
        self.assertFalse(renorm_settings.read(self.config, ROOT)[0]["tab_icons"])
        ui._handle("\n")
        self.assertFalse(renorm_settings.read(self.config, ROOT)[0]["tab_icons"])

    def test_narrow_navigation_and_footer_hints(self):
        ui = renorm_settings_ui.SettingsUI(self.app())
        ui.prompt = FakePrompt(height=30, width=60)
        ui._draw()
        self.assertTrue(any("Enter Open" in line[2] for line in ui.prompt.lines))
        ui.mouse = SimpleNamespace(getmouse=lambda: (
            0, ui.hits[1][2], ui.hits[1][0], 0, renorm_settings_ui.curses.BUTTON1_CLICKED))
        ui._mouse()
        self.assertEqual((ui.focus, ui.section), ("content", 1))
        ui.prompt = FakePrompt(height=30, width=60)
        ui._draw()
        self.assertTrue(any("Space Change" in line[2] for line in ui.prompt.lines))
        self.assertTrue(any("Esc Nav" in line[2] for line in ui.prompt.lines))
        self.assertFalse(any("Enter Select" in line[2] for line in ui.prompt.lines))
        option = [hit for hit in ui.hits if hit[0] == 5][-1]
        ui.mouse = SimpleNamespace(getmouse=lambda: (
            0, option[2], option[0], 0, renorm_settings_ui.curses.BUTTON1_CLICKED))
        ui._mouse()
        self.assertFalse(renorm_settings.read(self.config, ROOT)[0]["tab_icons"])

    def test_preview_groups_are_not_selectable_and_scroll_with_the_selection(self):
        ui = renorm_settings_ui.SettingsUI(self.app())
        ui._handle("3")
        rows = ui.rows()
        self.assertEqual([row["heading"] for row in rows if row.get("heading")],
                         ["Preview defaults", "Refresh behavior"])
        for width in (48, 82):
            for index, row in enumerate(rows):
                ui.prompt = FakePrompt(height=12, width=width)
                ui.row = index
                ui._draw()
                headers = {y for y, x, text, role in ui.prompt.lines
                           if text in ("Preview defaults", "Refresh behavior")}
                for hit in ui.hits[len(renorm_settings_ui.SECTIONS):]:
                    self.assertNotIn(hit[0], headers)
                    self.assertLess(hit[0], ui.prompt.height - 3)
                self.assertTrue(any(role == "selected" and text.startswith("› ")
                                    for y, x, text, role in ui.prompt.lines))

    def test_draw_is_direct_and_mouse_targets_exist(self):
        ui = renorm_settings_ui.SettingsUI(self.app())
        for section in range(len(renorm_settings_ui.SECTIONS)):
            ui.prompt = FakePrompt(height=40)
            ui.section = section
            ui.row = 0
            ui._draw()
            self.assertTrue(ui.prompt.lines)
            self.assertTrue(ui.hits)
        ui.prompt = FakePrompt(height=40)
        ui.section = 2
        ui.row = 15
        ui._draw()
        self.assertTrue(any("Typst live-preview refresh" in line[2] for line in ui.prompt.lines))

    def test_writes_are_sparse_and_reset_current(self):
        ui = renorm_settings_ui.SettingsUI(self.app())
        ui.section = 1
        row = ui.rows()[0]
        ui._save(row, "off")
        self.assertEqual(renorm_settings.read(self.config, ROOT)[0]["tab_icons"], False)
        ui._reset_current()
        self.assertNotIn("tab_icons", renorm_settings.read(self.config, ROOT)[0])

    def test_malformed_store_is_read_only_until_reset_all(self):
        (self.config / "settings.json").write_text("{broken")
        ui = renorm_settings_ui.SettingsUI(self.app())
        self.assertEqual(ui.status, "malformed")
        self.assertTrue(ui.read_only())
        ui._reset_all()
        self.assertEqual(renorm_settings.read(self.config, ROOT)[1], "ok")

    def test_failed_migration_is_read_only(self):
        with mock.patch.object(renorm_settings, "ensure_migrated", return_value="failed"):
            ui = renorm_settings_ui.SettingsUI(self.app())
        self.assertTrue(ui.read_only())
        self.assertFalse(ui.can_reset_all())
        ui._reset_current()
        self.assertFalse((self.config / "settings.json").exists())

    def test_newer_store_cannot_reset(self):
        (self.config / "settings.json").write_text('{"version": 2}')
        ui = renorm_settings_ui.SettingsUI(self.app())
        self.assertEqual(ui.status, "newer")
        ui._reset_all()
        self.assertEqual(renorm_settings.read(self.config, ROOT)[1], "newer")

    def test_interactive_ui_starts_and_closes(self):
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("XDG_", "ZELLIJ", "RENORM_"))}
        env.update({
            "HOME": str(self.base / "home"),
            "XDG_CONFIG_HOME": str(self.base / "xdg-config"),
            "XDG_DATA_HOME": str(self.base / "xdg-data"),
            "XDG_STATE_HOME": str(self.base / "xdg-state"),
            "XDG_CACHE_HOME": str(self.base / "xdg-cache"),
            "XDG_RUNTIME_DIR": str(self.base / "run"),
            "RENORM_PYTHON": sys.executable,
            "TERM": "xterm-256color",
        })
        for name in ("home", "run"):
            (self.base / name).mkdir(mode=0o700, exist_ok=True)
        child, fd = pty.fork()
        if child == 0:
            os.execvpe(sys.executable, [sys.executable, "-B", str(ROOT / "bin/renorm"),
                                       "settings"], env)
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
            output = b""
            deadline = time.monotonic() + 10
            while b"RenormTerm Settings" not in output and time.monotonic() < deadline:
                ready, _, _ = select.select([fd], [], [], 0.2)
                if ready:
                    output += os.read(fd, 4096)
            self.assertIn(b"RenormTerm Settings", output)
            os.write(fd, b"\x1b")
            time.sleep(0.2)
            pid, _ = os.waitpid(child, os.WNOHANG)
            self.assertEqual(pid, 0, "Esc closed Settings at the top level")
            os.write(fd, b"5\n")
            deadline = time.monotonic() + 5
            while b"Language server (LSP)" not in output and time.monotonic() < deadline:
                if select.select([fd], [], [], 0.2)[0]:
                    output += os.read(fd, 65536)
            self.assertIn(b"Language server (LSP)", output)
            os.write(fd, b"q")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                # Drain the pending redraw so the child cannot block on a full
                # PTY before it processes the key.
                while select.select([fd], [], [], 0)[0]:
                    try:
                        if not os.read(fd, 65536):
                            break
                    except OSError:
                        break
                pid, status = os.waitpid(child, os.WNOHANG)
                if pid:
                    break
                time.sleep(0.05)
            else:
                os.kill(child, 9)
                os.waitpid(child, 0)
                self.fail("Settings did not close after q")
            self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        finally:
            try:
                pid, _ = os.waitpid(child, os.WNOHANG)
                if not pid:
                    os.kill(child, 9)
                    os.waitpid(child, 0)
            except (ChildProcessError, ProcessLookupError):
                pass
            try:
                os.close(fd)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
