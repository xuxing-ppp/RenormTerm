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
        with mock.patch.dict(os.environ, {"RENORM_MENU_THEME": "dark"}):
            self.assertEqual(renorm_manage.menu_theme(self.app()), "dark")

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
    """Stateful editor and Zellij stand-in for Settings application checks."""

    def __init__(self, config, *, theme="dark", icons=True, typst=False,
                 theme_override=False, icons_override=False, typst_override=False,
                 env_theme=None, editor_failure=False, zellij_failure=False,
                 ignore_apply=False, ignore_icons_apply=False):
        self.config = Path(config)
        self.theme = theme
        self.icons = icons
        self.typst = typst
        self.theme_override = theme_override
        self.icons_override = icons_override
        self.typst_override = typst_override
        self.env_theme = env_theme
        self.editor_failure = editor_failure
        self.zellij_failure = zellij_failure
        self.ignore_apply = ignore_apply
        self.ignore_icons_apply = ignore_icons_apply
        self.calls = []
        self.zellij_calls = []

    def origin(self):
        return "renormterm-abcdef012345"

    def state(self):
        data, status = renorm_settings.read(self.config, ROOT)
        if self.theme_override:
            theme_source = "local.lua"
        elif self.env_theme in renorm_settings.THEMES:
            theme_source = "environment"
        elif status != "ok":
            theme_source = "unavailable"
        elif "menu_theme" in data:
            theme_source = "store"
        else:
            theme_source = "default"
        if self.icons_override:
            icon_source = "local.lua"
        elif status != "ok":
            icon_source = "unavailable"
        elif "tab_icons" in data:
            icon_source = "store"
        else:
            icon_source = "default"
        if self.typst_override:
            typst_source = "local.lua"
        elif status != "ok":
            typst_source = "unavailable"
        elif "typst_save_only" in data:
            typst_source = "store"
        else:
            typst_source = "default"
        return {
            "theme": {"value": self.theme,
                      "stored": data.get("menu_theme", "dark"),
                      "source": theme_source},
            "tab_icons": {"value": self.icons,
                          "stored": bool(data.get("tab_icons", True)),
                          "source": icon_source},
            "typst_save_only": {"value": self.typst,
                                "stored": bool(data.get("typst_save_only", False)),
                                "source": typst_source},
        }

    def editor(self, _session, expression):
        self.calls.append(expression)
        if self.editor_failure:
            return None
        if "effective" in expression:
            return json.dumps(self.state())
        match = re.search(r"apply_theme\('(dark|light)'\)", expression)
        if match:
            if not self.ignore_apply:
                self.theme = match.group(1)
            return "1"
        match = re.search(r"apply_tab_icons\((true|false)\)", expression)
        if match:
            if not (self.ignore_apply or self.ignore_icons_apply):
                self.icons = match.group(1) == "true"
            return "1"
        return "1"

    def zellij(self, *args):
        self.zellij_calls.append(args)
        return SimpleNamespace(returncode=1 if self.zellij_failure else 0)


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
                               manager=lambda: manager)

    def workspace(self, **kwargs):
        fake = FakeWorkspace(self.config, **kwargs)
        app = SimpleNamespace(CONFIG=self.config, STATE=self.state, ROOT=ROOT,
                              manager=lambda: fake)
        return fake, app

    def test_rows_cover_the_fixed_sections(self):
        ui = renorm_settings_ui.SettingsUI(self.app())
        self.assertEqual(len(ui.rows()), 1)
        ui.section = 1
        self.assertEqual([row["kind"] for row in ui.rows()],
                         ["tab_icons", "temporary_file_tabs"])
        ui.section = 2
        rows = ui.rows()
        self.assertEqual(len(rows), len(EXPECTED) + 1)
        self.assertEqual(rows[-1]["kind"], "typst_save_only")
        self.assertIn(".docx  Word document", [row.get("label") for row in rows])

    def test_remote_override_marks_only_that_row_read_only(self):
        manager = SimpleNamespace(
            origin=lambda: "renormterm-abcdef012345",
            editor=lambda *args: json.dumps({
                "tab_icons": {"value": True, "stored": False, "source": "local.lua"},
                "typst_save_only": {"value": False, "stored": False, "source": "default"},
            }))
        app = SimpleNamespace(CONFIG=self.config, STATE=self.state, ROOT=ROOT,
                              manager=lambda: manager)
        ui = renorm_settings_ui.SettingsUI(app)
        ui.section = 1
        rows = ui.rows()
        self.assertTrue(rows[0]["readonly"])
        self.assertIn("local.lua", rows[0]["note"])
        self.assertFalse(rows[1]["readonly"])
        self.assertEqual(rows[0]["value"], "on")
        ui._reset_current()
        self.assertFalse((self.config / "settings.json").exists())
        self.assertEqual(ui.notice_role, "warning")

    def test_theme_row_uses_effective_editor_override(self):
        manager = SimpleNamespace(
            origin=lambda: "renormterm-abcdef012345",
            editor=lambda *args: json.dumps({
                "theme": {"value": "light", "stored": "dark", "source": "local.lua"},
                "tab_icons": {"value": True, "stored": True, "source": "default"},
                "typst_save_only": {"value": False, "stored": False, "source": "default"},
            }))
        app = SimpleNamespace(CONFIG=self.config, STATE=self.state, ROOT=ROOT,
                              manager=lambda: manager)
        ui = renorm_settings_ui.SettingsUI(app)
        row = ui.rows()[0]
        self.assertEqual(row["label"], "Theme")
        self.assertEqual(row["value"], "light")
        self.assertTrue(row["readonly"])
        self.assertIn("local.lua", row["note"])
        # local.lua overrides the editor only; Python surfaces keep the stored theme.
        self.assertEqual(ui.theme(), "dark")

    def test_environment_theme_override_is_read_only(self):
        with mock.patch.dict(os.environ, {"RENORM_MENU_THEME": "light"}):
            ui = renorm_settings_ui.SettingsUI(self.app())
        row = ui.rows()[0]
        self.assertEqual(row["value"], "light")
        self.assertTrue(row["readonly"])
        self.assertIn("Environment override", row["note"])
        manager = SimpleNamespace(
            origin=lambda: "renormterm-abcdef012345",
            editor=lambda *args: json.dumps({
                "theme": {"value": "dark", "stored": "light", "source": "local.lua"},
                "tab_icons": {"value": True, "stored": True, "source": "default"},
                "typst_save_only": {"value": False, "stored": False, "source": "default"},
            }))
        app = SimpleNamespace(CONFIG=self.config, STATE=self.state, ROOT=ROOT,
                              manager=lambda: manager)
        with mock.patch.dict(os.environ, {"RENORM_MENU_THEME": "light"}):
            ui = renorm_settings_ui.SettingsUI(app)
        row = ui.rows()[0]
        self.assertEqual(row["value"], "light")
        self.assertIn("editor: dark", row["note"])

    def test_theme_write_applies_editor_and_zellij_theme(self):
        fake, app = self.workspace(theme="dark")
        ui = renorm_settings_ui.SettingsUI(app)
        ui._save(ui.rows()[0], "light")
        self.assertEqual(renorm_settings.read(self.config, ROOT)[0]["menu_theme"], "light")
        self.assertEqual(fake.theme, "light")
        self.assertTrue(any("apply_theme('light')" in call for call in fake.calls))
        self.assertEqual(fake.zellij_calls,
                         [("--session", fake.origin(), "action", "set-light-theme")])
        self.assertEqual(ui.notice, "Saved")
        self.assertEqual(ui.notice_role, "title")
        self.assertEqual(ui._effective("theme")[:2], ("light", "store"))

    def test_theme_write_refreshes_manager_and_new_settings(self):
        fake, app = self.workspace(theme="dark")
        ui = renorm_settings_ui.SettingsUI(app)
        ui._save(ui.rows()[0], "light")
        self.assertEqual(renorm_manage.menu_theme(app), "light")
        fresh = renorm_settings_ui.SettingsUI(app)
        self.assertEqual(fresh.rows()[0]["value"], "light")
        self.assertFalse(fresh.rows()[0]["readonly"])

    def test_stale_runtime_theme_is_not_a_local_override(self):
        renorm_settings.set_value(self.config, ROOT, "menu_theme", "light")
        stale, app = self.workspace(theme="dark")
        ui = renorm_settings_ui.SettingsUI(app)
        row = ui.rows()[0]
        self.assertEqual(row["value"], "dark")
        self.assertFalse(row["readonly"])
        self.assertIn("stored Light", row["note"])
        self.assertEqual(ui.theme(), "light")
        ui._save(row, "dark")
        self.assertNotIn("menu_theme", renorm_settings.read(self.config, ROOT)[0])
        self.assertEqual(stale.theme, "dark")
        fresh, second = self.workspace(theme="light")
        self.assertFalse(renorm_settings_ui.SettingsUI(second).rows()[0]["readonly"])
        self.assertEqual(fresh.state()["theme"]["source"], "default")

    def test_same_value_local_theme_override_is_read_only(self):
        fake, app = self.workspace(theme="dark", theme_override=True)
        ui = renorm_settings_ui.SettingsUI(app)
        row = ui.rows()[0]
        self.assertEqual(row["value"], "dark")
        self.assertTrue(row["readonly"])
        self.assertIn("local.lua", row["note"])
        self.assertEqual(ui._effective("theme")[:2], ("dark", "local.lua"))

    def test_same_value_environment_theme_override_is_read_only(self):
        renorm_settings.set_value(self.config, ROOT, "menu_theme", "light")
        with mock.patch.dict(os.environ, {"RENORM_MENU_THEME": "light"}):
            fake, app = self.workspace(theme="light", env_theme="light")
            ui = renorm_settings_ui.SettingsUI(app)
        row = ui.rows()[0]
        self.assertEqual(row["value"], "light")
        self.assertTrue(row["readonly"])
        self.assertIn("Environment override", row["note"])

    def test_repeated_theme_changes_use_the_same_instance(self):
        fake, app = self.workspace(theme="dark")
        ui = renorm_settings_ui.SettingsUI(app)
        ui._save(ui.rows()[0], "light")
        ui._save(ui.rows()[0], "dark")
        self.assertEqual(renorm_settings.read(self.config, ROOT)[0], {"version": 1})
        self.assertEqual(fake.theme, "dark")
        self.assertEqual([row[3] for row in fake.zellij_calls],
                         ["set-light-theme", "set-dark-theme"])
        self.assertEqual(ui.notice, "Saved")

    def test_failed_zellij_theme_is_reported(self):
        fake, app = self.workspace(theme="dark", zellij_failure=True)
        ui = renorm_settings_ui.SettingsUI(app)
        ui._save(ui.rows()[0], "light")
        self.assertEqual(renorm_settings.read(self.config, ROOT)[0]["menu_theme"], "light")
        self.assertEqual(fake.theme, "light")
        self.assertIn("Zellij theme could not be applied", ui.notice)
        self.assertEqual(ui.notice_role, "warning")

    def test_failed_editor_theme_rpc_is_reported(self):
        fake, app = self.workspace(theme="dark", editor_failure=True)
        ui = renorm_settings_ui.SettingsUI(app)
        ui._save(ui.rows()[0], "light")
        self.assertEqual(renorm_settings.read(self.config, ROOT)[0]["menu_theme"], "light")
        self.assertIn("editor theme could not be verified", ui.notice)
        self.assertEqual(ui.notice_role, "warning")

    def test_unapplied_editor_theme_is_detected_after_requery(self):
        fake, app = self.workspace(theme="dark", ignore_apply=True)
        ui = renorm_settings_ui.SettingsUI(app)
        ui._save(ui.rows()[0], "light")
        self.assertEqual(renorm_settings.read(self.config, ROOT)[0]["menu_theme"], "light")
        self.assertEqual(fake.theme, "dark")
        self.assertIn("editor did not apply it", ui.notice)
        self.assertEqual(ui.notice_role, "warning")

    def test_reset_current_theme_applies_dark_immediately(self):
        renorm_settings.set_value(self.config, ROOT, "menu_theme", "light")
        fake, app = self.workspace(theme="light")
        ui = renorm_settings_ui.SettingsUI(app)
        ui._reset_current()
        self.assertNotIn("menu_theme", renorm_settings.read(self.config, ROOT)[0])
        self.assertEqual(fake.theme, "dark")
        self.assertEqual(fake.zellij_calls[-1][3], "set-dark-theme")
        self.assertEqual(ui.notice, "Reset")
        self.assertEqual(ui._effective("theme")[:2], ("dark", "default"))

    def test_reset_appearance_applies_dark_immediately(self):
        renorm_settings.set_value(self.config, ROOT, "menu_theme", "light")
        fake, app = self.workspace(theme="light")
        ui = renorm_settings_ui.SettingsUI(app)
        ui._reset_section()
        self.assertNotIn("menu_theme", renorm_settings.read(self.config, ROOT)[0])
        self.assertEqual(fake.theme, "dark")
        self.assertEqual(fake.zellij_calls[-1][3], "set-dark-theme")
        self.assertEqual(ui.notice, "Section reset")

    def test_reset_all_from_light_restores_defaults(self):
        renorm_settings.set_value(self.config, ROOT, "menu_theme", "light")
        renorm_settings.set_value(self.config, ROOT, "tab_icons", False)
        renorm_settings.set_value(self.config, ROOT, "typst_save_only", True)
        fake, app = self.workspace(theme="light", icons=False, typst=True)
        ui = renorm_settings_ui.SettingsUI(app)
        ui._reset_all()
        self.assertEqual(renorm_settings.read(self.config, ROOT)[0], {"version": 1})
        self.assertEqual(fake.theme, "dark")
        self.assertTrue(fake.icons)
        self.assertEqual(fake.zellij_calls[-1][3], "set-dark-theme")
        self.assertTrue(any("apply_tab_icons(true)" in call for call in fake.calls))
        self.assertEqual(ui.notice, "All settings reset")

    def test_reset_all_verifies_tab_icons_after_theme_application(self):
        renorm_settings.set_value(self.config, ROOT, "menu_theme", "light")
        renorm_settings.set_value(self.config, ROOT, "tab_icons", False)
        fake, app = self.workspace(theme="light", icons=False, ignore_icons_apply=True)
        ui = renorm_settings_ui.SettingsUI(app)
        ui._reset_all()
        self.assertEqual(fake.theme, "dark")
        self.assertFalse(fake.icons)
        self.assertIn("editor did not apply it", ui.notice)
        self.assertNotIn("active overrides", ui.notice)
        self.assertEqual(ui.notice_role, "warning")

    def test_reset_all_verifies_non_overridden_icons_with_theme_override(self):
        renorm_settings.set_value(self.config, ROOT, "tab_icons", False)
        fake, app = self.workspace(theme="dark", icons=False, theme_override=True,
                                   ignore_icons_apply=True)
        ui = renorm_settings_ui.SettingsUI(app)
        ui._reset_all()
        self.assertFalse(fake.icons)
        self.assertIn("editor did not apply it", ui.notice)
        self.assertNotIn("active overrides", ui.notice)
        self.assertEqual(ui.notice_role, "warning")

    def test_reset_all_reports_theme_override_and_keeps_editor_value(self):
        fake, app = self.workspace(theme="dark", theme_override=True)
        ui = renorm_settings_ui.SettingsUI(app)
        ui._reset_all()
        self.assertFalse(any("apply_theme" in call for call in fake.calls))
        self.assertEqual(fake.zellij_calls[-1][3], "set-dark-theme")
        self.assertIn("active overrides still apply", ui.notice)
        self.assertEqual(ui.notice_role, "title")

    def test_reset_all_reports_environment_and_icon_overrides(self):
        renorm_settings.set_value(self.config, ROOT, "tab_icons", False)
        with mock.patch.dict(os.environ, {"RENORM_MENU_THEME": "light"}):
            fake, app = self.workspace(theme="light", icons=False,
                                       env_theme="light", icons_override=True)
            ui = renorm_settings_ui.SettingsUI(app)
            ui._reset_all()
        self.assertEqual(fake.theme, "light")
        self.assertEqual(fake.zellij_calls[-1][3], "set-light-theme")
        self.assertIn("active overrides still apply", ui.notice)

    def test_workspace_writes_use_the_existing_editor_rpc(self):
        fake, app = self.workspace(icons=True)
        ui = renorm_settings_ui.SettingsUI(app)
        ui.section = 1
        icons, tabs = ui.rows()
        ui._save(icons, "off")
        self.assertFalse(fake.icons)
        ui._save(tabs, "off")
        self.assertFalse(renorm_settings.read(self.config, ROOT)[0]["tab_icons"])
        self.assertFalse(renorm_settings.read(self.config, ROOT)[0]["temporary_file_tabs"])
        self.assertTrue(any("apply_tab_icons(false)" in call for call in fake.calls))
        self.assertTrue(any("promote_all()" in call for call in fake.calls))

    def test_reset_applies_default_tab_icons_without_an_override(self):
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
        self.assertIn("could not be verified", ui.notice)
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
        self.assertTrue(any("Esc Nav" in line[2] for line in ui.prompt.lines))
        option = [hit for hit in ui.hits if hit[0] == 5][-1]
        ui.mouse = SimpleNamespace(getmouse=lambda: (
            0, option[2], option[0], 0, renorm_settings_ui.curses.BUTTON1_CLICKED))
        ui._mouse()
        self.assertFalse(renorm_settings.read(self.config, ROOT)[0]["tab_icons"])

    def test_draw_is_direct_and_mouse_targets_exist(self):
        ui = renorm_settings_ui.SettingsUI(self.app())
        for section in range(3):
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
            os.write(fd, b"q")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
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
