#!/usr/bin/env python3
"""Standalone Manager services, configuration review and curses entry checks."""

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import redirect_stdout
import curses
import fcntl
import io
import json
import os
import pty
import select
import shutil
import struct
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
sys.path.insert(0, str(ROOT / "tests"))
import refactor_isolation as isolation

import renorm_config
import renorm_deps
import renorm_install
import renorm_maintenance
import renorm_manager
import renorm_manager_ui
import renorm_plan
import renorm_validation
import renorm_private
import renorm_python
import renorm_settings_ui


class FakeManager:
    @staticmethod
    def read_json(path):
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return None

    @staticmethod
    def write_file(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)


def inactive():
    return {"status": "inactive", "sessions": [], "terminals": [],
            "workspaces": [], "unknown": False}


def active():
    return {"status": "active", "sessions": ["rt-active"], "terminals": [],
            "workspaces": [{"session": "rt-active", "path": "/tmp/rt-active"}],
            "unknown": False}


def decision(name, policy, status="compatible", alternative=None):
    compatible = status == "compatible"
    target = Path("/fixture") / policy / name if compatible else None
    result = ({"ok": True, "version": "1.0", "provider": policy} if compatible else
              None if status == "uninstalled" else
              {"ok": False, "version": "unavailable", "provider": policy,
               "error": f"{policy} {name} unavailable"})
    return {
        "name": name, "provider": policy, "target": target, "result": result,
        "status": status,
        "error": "" if compatible else f"{policy} {name} unavailable",
        "installable": policy == "private",
        "candidates": ([{"source": policy, "path": target, "ok": True}] if compatible else []),
        "alternative": alternative,
    }


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.empty_bin = self.base / "empty-bin"
        self.empty_bin.mkdir()
        self.env = patch.dict(os.environ, {"PATH": str(self.empty_bin)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.app = SimpleNamespace(
            ROOT=ROOT,
            HOME=self.base / "home",
            CONFIG=self.base / "config/renormterm",
            DATA=self.base / "data/renormterm",
            STATE=self.base / "state/renormterm",
            RUNTIME_DATA=self.base / "data/renormterm/runtime",
            CACHE=self.base / "cache/renormterm",
            RUNTIME=self.base / "run",
            ENTRY=self.base / "home/.local/bin/renorm",
            MANIFEST=self.base / "state/renormterm/deployment.json",
            APP="renormterm",
            Manager=FakeManager,
            host=SimpleNamespace(DARWIN=False, LINUX=True),
        )
        for directory in (self.app.CONFIG, self.app.STATE, self.app.CACHE,
                          self.app.RUNTIME, self.app.RUNTIME_DATA):
            directory.mkdir(parents=True, exist_ok=True)
        self.app.manifest = lambda: {}
        self.app.manager = lambda: SimpleNamespace(
            origin=lambda: None, store=self.app.STATE / "managed",
            private=lambda path: path.mkdir(mode=0o700, parents=True, exist_ok=True))
        self.app.zellij_env = lambda make=False: {
            "ZELLIJ_SOCKET_DIR": str(self.base / "sockets")}
        self.catalog = renorm_config.Catalog(ROOT)
        self.config = self.catalog.default_config()
        renorm_config.save(self.app, self.config)
        self.activity = patch.object(renorm_maintenance, "activity",
                                     return_value=inactive())
        self.activity.start()
        self.addCleanup(self.activity.stop)

    def patch_resolve(self, responder):
        def resolve(deps, name, config=None, *, policy=None, probe=True,
                    recheck=False, exclude=None):
            provider = policy or deps.configured_policy(config, name)
            return responder(name, provider)
        patcher = patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                               side_effect=resolve)
        patcher.start()
        self.addCleanup(patcher.stop)

    def overview_reminders_for(self, configured_status, alternative):
        def responder(name, policy):
            if name == "rg":
                return decision(name, policy, configured_status, alternative)
            return decision(name, policy, "uninstalled")
        with patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                          side_effect=lambda deps, name, config=None, *, policy=None,
                          probe=True, recheck=False, exclude=None: responder(
                              name, policy or deps.configured_policy(config, name))):
            report = renorm_manager.overview(self.app)
        return report

    def seed_release(self, name, version="tool 1.0", *, broken=False):
        root = renorm_private.expected_location(
            self.app, name, renorm_private.BACKEND_RELEASE)
        root.mkdir(parents=True, exist_ok=True)
        tool = root / name
        tool.write_text(f"#!/bin/sh\nprintf '%s\\n' '{version}'\n")
        tool.chmod(0o755)
        (root / "LICENSE").write_text("fixture license")
        record = renorm_private.capture(
            self.app, name, renorm_private.BACKEND_RELEASE, root, version=version)
        renorm_private.save(
            self.app, renorm_private.set_record(renorm_private.load(self.app), name, record))
        if broken:
            (root / "extra").write_text("changed")
        return root

    def synthetic_package_plan(self, *, changed=False):
        def item(name, additional, type_key, reason, chain):
            return {
                "name": name, "action": "install", "provider": "private",
                "backend": "Mason", "source": "mason", "version": "1.0",
                "target": "/fixture/" + name, "type": type_key,
                "type_label": renorm_install.TYPE_LABELS[type_key],
                "reason": reason, "chain": list(chain),
                "additional": additional, "error": "",
            }
        selected = item("ruff", False, "selected", "Explicitly selected target", ["ruff"])
        direct = item("node", True, "direct-runtime-prerequisite",
                      "Required to run ruff", ["ruff", "node"])
        items = [selected, direct]
        if changed:
            indirect = item("preparation-tool", True, "preparation-only",
                            "Only needed while preparing ruff",
                            ["ruff", "node", "preparation-tool"])
            items.append(indirect)
            additional = [direct, indirect]
        else:
            additional = [direct]
        return {
            "kind": "install", "scope": ["ruff"], "archives": None,
            "items": items, "additional": additional, "blocked": [],
            "errors": [], "blockers": [], "records_digest": "fixture",
            "config_snapshot": "fixture",
        }

    def apply_reviewed_config(self, value, title, concise=False):
        try:
            code = renorm_manager.apply_config_plan(self.app, value)
        except renorm_manager.ConfigChanged as error:
            return renorm_manager.CONFIG_CHANGED, str(error)
        except renorm_manager.PlanChanged as error:
            return renorm_manager.PLAN_CHANGED, str(error)
        return code or 0, "Configuration applied\n"

    def synthetic_upgrade_plan(self):
        return {
            "kind": "upgrade", "errors": [], "blockers": [],
            "items": [], "additional": [], "blocked": [],
            "current": {"version": "0.3.0", "artifact_id": "a" * 64},
            "target": {"version": "0.3.1", "artifact_id": "b" * 64},
        }

    def prepare_upgrade_stub(self, name):
        temporary = self.base / name
        temporary.mkdir()
        (temporary / "renormterm").mkdir()
        (temporary / "renormterm/artifact.json").write_text("{}\n")
        request = {"kind": "upgrade", "source": str(temporary / "renormterm"),
                   "artifact_id": "b" * 64}
        return temporary, {
            "temporary": str(temporary), "source": str(temporary / "renormterm"),
            "archive": str(self.base / "target.tar.gz"), "metadata": {},
            "request": request, "plan": self.synthetic_upgrade_plan(),
        }

    def test_standalone_entry_and_removed_pane_surface(self):
        for name in ("open_workspace", "file_lock", "read_record", "write_record",
                     "stale_record", "manager_store", "MANAGER_ARGUMENT",
                     "SESSION_ENV", "is_internal_pane", "focus_manager"):
            self.assertFalse(hasattr(renorm_manager, name), name)
        with patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: False)):
            with self.assertRaisesRegex(RuntimeError, "terminal is required"):
                renorm_manager.run_manage(self.app)
        self.assertTrue(renorm_python.maintenance_invocation(["manage"]))
        self.assertTrue(renorm_python.maintenance_invocation(["_manager-run", "plan"]))
        self.assertFalse(renorm_python.maintenance_invocation(["_manager"]))
        self.assertFalse(renorm_python.maintenance_invocation(["_manager-open"]))
        shortcuts = json.loads((ROOT / "config/shortcuts.json").read_text())
        self.assertFalse(any(action[1] == "manager" for action in shortcuts["actions"]))
        import renorm_keys
        bindings = renorm_keys.bindings(shortcuts, str(ROOT / "bin/renorm"),
                                        "session", "token")
        self.assertNotIn("_manager-open", bindings)
        keys = (ROOT / "config/nvim/lua/renorm/keys.lua").read_text()
        self.assertNotIn("_manager-open", keys)
        self.assertNotIn("manager = function", keys)
        documentation = (ROOT / "README.md").read_text()
        self.assertNotIn("| `m` | Manage |", documentation)
        self.assertNotIn("workspace shortcut `m`", documentation)

    def test_overview_no_reminder_when_both_usable(self):
        alternative = {"source": "shared", "ok": True, "unverified": False}
        report = self.overview_reminders_for("compatible", alternative)
        self.assertEqual(report["reminders"], [])
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._overview = lambda: (report, None)
        text = "\n".join(entry.get("text", "") for entry in ui._overview_entries())
        self.assertNotIn("does not switch Providers automatically", text)

    def test_overview_reminder_only_when_other_verified(self):
        alternative = {"source": "shared", "ok": True, "unverified": False}
        report = self.overview_reminders_for("incompatible", alternative)
        self.assertEqual(len(report["reminders"]), 1, report["reminders"])
        reminder = report["reminders"][0]
        self.assertEqual(reminder["name"], "rg")
        self.assertEqual(reminder["alternative"], "shared")
        self.assertIn("Shared verified", reminder["message"])
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._overview = lambda: (report, None)
        text = "\n".join(entry.get("text", "") for entry in ui._overview_entries())
        self.assertIn(reminder["message"], text)
        self.assertEqual(text.count("does not switch Providers automatically"), 1)

    def test_overview_no_reminder_when_both_unusable(self):
        report = self.overview_reminders_for(
            "incompatible", {"source": "private", "ok": False, "unverified": False})
        self.assertEqual(report["reminders"], [])

    def test_overview_no_reminder_for_unverified_alternative(self):
        for alternative in (
                {"source": "private", "ok": True, "unverified": True},
                {"source": "private", "ok": False, "unverified": True},
                None):
            with self.subTest(alternative=alternative):
                report = self.overview_reminders_for("incompatible", alternative)
                self.assertEqual(report["reminders"], [])

    def provider_config(self, changed):
        config = json.loads(json.dumps(self.config))
        for name, provider in changed.items():
            config["dependencies"]["providers"][name] = provider
        return self.config, config

    def test_provider_review_optional_yellow_warning(self):
        base, changed = self.provider_config({"typst": "shared"})
        base["dependencies"]["providers"]["typst"] = "private"
        renorm_config.save(self.app, self.catalog.normalized(base))
        self.config = self.catalog.normalized(base)
        self.patch_resolve(lambda name, policy: decision(name, policy, "incompatible"))
        plan = renorm_manager.config_plan(self.app, changed)
        self.assertEqual(len(plan["warnings"]), 1, plan["warnings"])
        warning = plan["warnings"][0]
        self.assertEqual((warning["severity"], warning["role"], warning["provider"]),
                         ("warning", "optional", "shared"))
        self.assertIn("Optional", warning["message"])
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui.stage = json.loads(json.dumps(changed))
        ui._config_plan = lambda: (plan, None)
        ui._start_config_review()
        roles = [role for role, _text in ui.review["lines"]]
        self.assertIn("warning", roles)
        self.assertIn("Provider Warnings", [text for _role, text in ui.review["lines"]])

    def test_provider_review_core_red_warning(self):
        base, changed = self.provider_config({"nvim": "shared"})
        base["dependencies"]["providers"]["nvim"] = "private"
        renorm_config.save(self.app, self.catalog.normalized(base))
        self.config = self.catalog.normalized(base)
        self.patch_resolve(lambda name, policy: decision(name, policy, "incompatible"))
        plan = renorm_manager.config_plan(self.app, changed)
        self.assertEqual(len(plan["warnings"]), 1, plan["warnings"])
        warning = plan["warnings"][0]
        self.assertEqual((warning["severity"], warning["role"], warning["provider"]),
                         ("error", "core", "shared"))
        self.assertIn("Core", warning["message"])
        self.assertIn("New workspaces may not start", warning["message"])

    def test_provider_review_both_unavailable_still_warns_and_saves(self):
        base, changed = self.provider_config({"typst": "shared", "nvim": "shared"})
        base["dependencies"]["providers"]["typst"] = "private"
        base["dependencies"]["providers"]["nvim"] = "private"
        renorm_config.save(self.app, self.catalog.normalized(base))
        self.config = self.catalog.normalized(base)
        self.patch_resolve(lambda name, policy: decision(
            name, policy, "compatible" if policy == "private" else "incompatible"))
        plan = renorm_manager.config_plan(self.app, changed)
        warnings = {item["name"]: item for item in plan["warnings"]}
        self.assertEqual(set(warnings), {"typst", "nvim"})
        self.assertEqual(warnings["typst"]["severity"], "warning")
        self.assertEqual(warnings["nvim"]["severity"], "error")
        value = dict(plan, config=changed,
                     base=renorm_manager.snapshot_digest(renorm_config.snapshot(self.app)))
        with patch.object(renorm_maintenance, "install",
                          side_effect=AssertionError("configuration review installed software")):
            self.assertEqual(renorm_manager.apply_config_plan(self.app, value), 0)
        saved = renorm_config.load(self.app, self.catalog)
        self.assertEqual(saved["dependencies"]["providers"]["typst"], "shared")
        self.assertEqual(saved["dependencies"]["providers"]["nvim"], "shared")

    def test_provider_review_available_target_has_no_warning(self):
        base, changed = self.provider_config({"typst": "shared"})
        base["dependencies"]["providers"]["typst"] = "private"
        renorm_config.save(self.app, self.catalog.normalized(base))
        self.config = self.catalog.normalized(base)
        self.patch_resolve(lambda name, policy: decision(name, policy, "compatible"))
        plan = renorm_manager.config_plan(self.app, changed)
        self.assertEqual(plan["warnings"], [])

    def test_two_managers_concurrent_apply_one_succeeds_other_reconfigures(self):
        first = renorm_manager_ui.ManagerUI(self.app)
        second = renorm_manager_ui.ManagerUI(self.app)
        self.assertFalse((self.app.STATE / "managed" / "manager-instance-standalone.lock").exists())
        first._cycle_policy("typst")
        second._cycle_policy("rg")
        self.assertNotEqual(first.stage, second.stage)
        self.assertEqual(renorm_config.load(self.app, self.catalog), self.config)
        first_plan = dict(renorm_manager.config_plan(self.app, first.stage),
                          config=first.stage,
                          base=renorm_manager.snapshot_digest(renorm_config.snapshot(self.app)))
        second_plan = dict(renorm_manager.config_plan(self.app, second.stage),
                           config=second.stage,
                           base=renorm_manager.snapshot_digest(renorm_config.snapshot(self.app)))
        barrier = threading.Barrier(2)
        outcomes = {}

        def apply(label, plan):
            barrier.wait(timeout=5)
            try:
                outcomes[label] = ("ok", renorm_manager.apply_config_plan(self.app, plan))
            except Exception as error:  # noqa: BLE001 - recorded for assertion
                outcomes[label] = (type(error).__name__, str(error))

        threads = [threading.Thread(target=apply, args=("first", first_plan)),
                   threading.Thread(target=apply, args=("second", second_plan))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        self.assertEqual(sorted(value[0] for value in outcomes.values()),
                         ["ConfigChanged", "ok"], outcomes)
        winner = "first" if outcomes["first"][0] == "ok" else "second"
        saved = renorm_config.load(self.app, self.catalog)
        staged = first.stage if winner == "first" else second.stage
        self.assertEqual(saved, self.catalog.normalized(staged))
        # The losing Manager still has its draft; reloading exposes the new
        # authoritative snapshot and its stale plan is rejected again.
        loser = second if winner == "first" else first
        self.assertNotEqual(loser.stage, saved)
        loser._reload_config()
        self.assertEqual(loser.base_config, saved)
        self.assertTrue(loser._dirty() is False)

    def test_manager_is_not_activity_and_has_no_instance_lock(self):
        import renorm_activity
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._cycle_policy("typst")
        self.assertFalse((self.app.STATE / "managed").exists())
        self.assertIsNone(ui._session if hasattr(ui, "_session") else None)
        report = renorm_activity.activity(self.app)
        self.assertFalse(renorm_activity.blocks(report))
        with patch.object(renorm_maintenance, "activity", return_value=active()):
            other = renorm_manager_ui.ManagerUI(self.app)
            other._cycle_policy("typst")
            self.assertEqual(other._entries()[0]["kind"], "heading")

    def test_personal_configuration_available_while_loading(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui.menu_focus = False
        ui._loading = Future()
        self.assertIn(str(self.app.CONFIG / "editor/init.lua"), ui._selected_entry()["detail"])
        ui._move(1)
        self.assertEqual(ui.scroll[ui._view_key()], 1)
        with patch.object(renorm_manager_ui.renorm_settings_ui, "personal_configuration",
                          return_value="Opened") as action:
            ui._handle("\n")
            action.assert_called_once_with(self.app, ui._prompt)
        self.assertEqual(ui.notice, "Opened")

    def test_personal_restore_opens_only_the_selected_review(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui.page = "maintenance"
        entry = next(row for row in ui._maintenance_entries() if row.get("id") == "action:restore-personal")
        settings = renorm_manager_ui.renorm_settings_ui
        with patch.object(settings, "_open_editor", return_value=0) as launch:
            for command in (None, "EditorRestorePlugins", "EditorRestoreTools"):
                ui._prompt = SimpleNamespace(choose=lambda *_: command)
                ui._run_action(entry["payload"])
                if command:
                    launch.assert_called_once_with(self.app, ui._prompt, restore=command)
                    launch.reset_mock()
                else:
                    launch.assert_not_called()

    def test_settings_switches_round_trip_and_reset_without_package_edits(self):
        self.patch_resolve(lambda name, policy: decision(name, policy))
        ui = renorm_settings_ui.SettingsUI(self.app)
        ui._handle("5")
        self.assertEqual([r["key"] for r in ui.rows()], list(self.catalog.languages))
        ui._handle(curses.KEY_ENTER)
        self.assertEqual(ui.rows()[1]["role"], "lsp")
        ui._handle("j")
        ui._handle(" ")
        self.assertEqual(ui.rows()[0]["value"], "mixed", ui.notice)
        saved = renorm_config.load(self.app, self.catalog)
        self.assertEqual(saved["languages"]["python"],
                         {"lsp": False, "formatter": True, "linter": True})
        ui._select_row(0)
        self.assertEqual(ui.rows()[1]["kind"], "language")
        ui._handle(" ")
        self.assertEqual(ui.rows()[0]["value"], "on")
        ui._handle(" ")
        self.assertEqual(ui.rows()[0]["value"], "off")
        ui._handle("6")
        self.assertEqual(ui.section, 4)
        ui = renorm_settings_ui.SettingsUI(self.app)
        ui._handle("5")
        self.assertEqual(ui.rows()[0]["value"], "off")
        ui._reset_section()
        self.assertEqual(renorm_config.load(self.app, self.catalog), self.config)
        self.assertFalse((self.app.CONFIG / "settings.json").exists())
        self.assertFalse(list(self.app.RUNTIME_DATA.iterdir()))

    def test_missing_runtime_blocks_only_the_affected_switch_and_group_reset(self):
        self.config["languages"]["python"] = dict.fromkeys(self.config["languages"]["python"], False)
        renorm_config.save(self.app, self.config)
        statuses = {"node": "uninstalled"}
        self.patch_resolve(lambda name, policy: decision(name, policy, statuses.get(name, "compatible")))
        ui = renorm_settings_ui.SettingsUI(self.app)
        ui._handle("5")
        ui._handle("\n")
        with ThreadPoolExecutor(max_workers=1) as worker:
            ui._refresh_checks(worker)
            ui._checking.result(timeout=5)
            ui._refresh_checks(worker)
        row = ui.rows()[1]
        self.assertEqual(row["problem"], "Missing: node")
        ui._mouse_value(row, "on")
        self.assertIn("Manager", ui.notice)
        ui._handle("j")
        ui._handle(" ")
        self.assertIn("Missing: node", ui.notice)
        ui._reset_current()
        self.assertEqual(renorm_config.load(self.app, self.catalog), self.config)
        ui._handle("k")
        ui._handle(" ")
        expected = {"lsp": False, "formatter": False, "linter": True}
        self.assertEqual(renorm_config.load(self.app, self.catalog)["languages"]["python"], expected)
        ui._reset_section()
        self.assertEqual(renorm_config.load(self.app, self.catalog)["languages"]["python"], expected)
        statuses.clear()
        ui._handle("r")
        ui._handle(" ")
        self.assertEqual(ui.switches["languages"]["python"], dict(expected, lsp=True))

    def test_settings_checks_selected_auto_tools_once_on_open_and_refreshes(self):
        second = self.base / "second"
        second.mkdir()
        self._isolate_public_tools(self.empty_bin, second)
        tool = self.empty_bin / "ruff"
        for path in (tool, second / "ruff", self.empty_bin / "tmux", self.empty_bin / "stylua"):
            path.write_text("#!/bin/sh\nexit 1\n")
            path.chmod(0o755)
        for name in ("ruff", "tmux", "stylua"):
            self.config["dependencies"]["providers"][name] = "shared"
        self.config["languages"]["python"]["linter"] = False
        renorm_config.save(self.app, self.config)
        ui = renorm_settings_ui.SettingsUI(self.app)
        with patch.object(renorm_deps.Dependencies, "external_mason_probe",
                          return_value=("1.0", True)) as probe, \
                ThreadPoolExecutor(max_workers=1) as worker:
            ui._refresh_checks(worker)
            ui._handle("5")
            ui._handle("\n")
            ui._mouse_value(ui.rows()[2], "on")
            self.assertIn("Checking", ui.notice)
            ui._checking.result(timeout=5)
            ui._refresh_checks(worker)
            self.assertEqual(ui.rows()[2]["problem"], "")
            self.assertIn("LSP", ui.rows()[2]["label"])
            probe.assert_called_once_with("ruff", tool)
            with patch("renorm_validation.probe_candidate", side_effect=AssertionError("probe")):
                for problem in ("", "Missing: ruff"):
                    ui._handle("r")
                    ui._refresh_checks(worker)
                    ui._checking.result(timeout=5)
                    ui._refresh_checks(worker)
                    self.assertEqual(ui.rows()[2]["problem"], problem)
                    tool.unlink(missing_ok=True)
                    (second / "ruff").unlink(missing_ok=True)
                ui._mouse_value(ui.rows()[2], "on")
                self.assertIn("Missing: ruff", ui.notice)
                self.assertEqual(renorm_config.load(self.app, self.catalog), self.config)

    def test_settings_workspace_uses_plan_and_cancel_stops_checks(self):
        plan = {"tools": {"ruff": {"available": False}, "pyright": {"available": True}}}
        event = threading.Event()
        with patch("renorm_plan.read", return_value=plan), \
                patch.object(renorm_deps.Dependencies, "resolve", side_effect=AssertionError("resolve")):
            self.assertEqual(renorm_manager.check_language_tools(self.app, self.config, event, workspace=True),
                             {"ruff": "unavailable", "pyright": "compatible"})
            event.set()
            with self.assertRaises(renorm_manager.CancelledError):
                renorm_manager.check_language_tools(self.app, self.config, event, workspace=False)

    def test_settings_preserves_on_demand_choices_and_rechecks_before_enabling(self):
        statuses = {}
        self.patch_resolve(lambda name, policy: decision(name, policy, statuses.get(name, "compatible")))
        self.config["features"]["git"] = False
        self.config["features"]["pdf_preview"] = False
        self.config["languages"]["typst"]["compiler"] = False
        renorm_config.save(self.app, self.config)
        ui = renorm_settings_ui.SettingsUI(self.app)
        ui._handle("5")
        ui._handle("j")
        ui._handle(" ")
        self.assertEqual(ui.switches["languages"]["c"], {"lsp": False, "formatter": True})
        report = renorm_manager.overview(self.app, ui.switches)
        self.assertNotIn("C/C++", report["switch_issues"])
        self.assertIn("Enable Git Integration", report["switch_issues"]["GitHub Integration"])
        ui._handle("\n")
        self.assertEqual([r["role"] for r in ui.rows() if r["key"] == "c"], [None, "lsp"])
        statuses["clangd"] = "incompatible"
        ui._handle(" ")
        self.assertIn("Incompatible: clangd", ui.notice)
        self.assertFalse(ui.switches["languages"]["c"]["lsp"])
        statuses.clear()
        ui._reset_section()
        self.assertEqual(renorm_config.load(self.app, self.catalog), self.config)

    def test_language_packages_explain_personal_servers_and_tinymist(self):
        self._isolate_public_tools(self.empty_bin)
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui.tabs["packages"] = "language-tools"
        entries = ui._package_entries()
        self.assertIn("editor/tools.lua", str(entries))
        self.assertEqual([e["text"] for e in entries if e["kind"] == "heading"],
                         ["Language servers", "Formatters & linters", "Typst integration"])
        self.assertEqual(sum(e.get("id") == "package:ruff" for e in entries), 1)
        self.assertIn("Manual formatting", str(ui._package_detail_entries("ruff")))
        self.assertIn("editor/tools.lua", str(ui._package_detail_entries("pyright")))
        self.assertIn("Reserved for Typst", str(ui._package_detail_entries("tinymist")))

    def test_inventory_shows_leading_shared_version_even_if_only_later_copy_works(self):
        second = self.base / "second"
        second.mkdir()
        self._isolate_public_tools(self.empty_bin, second)
        self.config["dependencies"]["providers"]["typst"] = "shared"
        first = self.empty_bin / "typst"
        other = second / "typst"
        for path in (first, other):
            path.write_text("#!/bin/sh\nexit 1\n")
            path.chmod(0o755)
        with patch.object(renorm_deps.Dependencies, "check", side_effect=lambda name, path:
                          ("0.1", "too old") if path == first else ("0.15", "")), \
                patch.object(renorm_deps.Dependencies, "verify"):
            _, report, packages = renorm_manager.load_display(
                self.app, self.config, threading.Event(), validate_all=True)
        typst = packages["by_name"]["typst"]
        self.assertEqual((typst["path"], typst["version"], typst["status"]),
                         (str(first), "0.1", "incompatible"))
        self.assertIsNone(typst["policy"]["target"])
        self.assertTrue(next(c for c in typst["candidates"] if c["path"] == str(other))["ready"])
        self.assertIn("Incompatible: typst", report["switch_issues"]["Typst"])
        self.assertLess(report["checks"]["compatible"], report["checks"]["total"])

    def test_live_settings_only_change_automatic_roles_and_use_existing_bindings(self):
        running = dict(active(), workspace_states={"first": {"workspace_live": True},
                                                  "second": {"workspace_live": True},
                                                  "shell": {"workspace_live": False}})
        plan = dict(configured_components=self.config["languages"], configured_features=self.config["features"],
                    components=self.config["languages"], platform="linux",
                    tools={name: {"available": name != "ruff"} for name in self.catalog.tool_names()})
        plan["components"] = renorm_validation.feature_status(
            self.catalog, self.config, {name: {"ok": t["available"]} for name, t in plan["tools"].items()},
            "linux")[1]
        notified = []

        def editor(name, expr, timeout):
            notified.append((name, json.loads(json.loads(expr.split(",", 1)[1][:-1]))))
            return "1" if name == "first" else None
        self.app.manager = lambda: SimpleNamespace(editor=editor, origin=lambda: "first")
        with patch.object(renorm_maintenance, "activity", return_value=running), \
                patch.object(renorm_plan, "read", return_value=plan), \
                patch.object(renorm_deps.Dependencies, "resolve", side_effect=AssertionError("probe")):
            snapshot = renorm_config.snapshot(self.app)
            with self.assertRaises(ValueError):
                renorm_manager.save_language_settings(self.app, {("python", "formatter"): False}, snapshot)
            ui = renorm_settings_ui.SettingsUI(self.app)
            ui._handle("5")
            ui._handle(" ")
            self.assertIn("Reopen 1", ui.notice)
            self.assertEqual([s for s, _ in notified], ["first", "second"])
            self.assertFalse(notified[0][1]["python"]["lsp"])
            self.assertFalse(notified[0][1]["python"]["linter"])
            self.assertTrue(plan["components"]["python"]["lsp"])
            self.assertTrue(ui.switches["languages"]["python"]["linter"])
            self.assertEqual(ui.switches["dependencies"], self.config["dependencies"])
            with self.assertRaises(renorm_manager.ConfigChanged):
                renorm_manager.save_language_settings(self.app, {("python", "lsp"): True}, snapshot)
            with self.assertRaisesRegex(RuntimeError, "Close running"):
                renorm_manager.save_configuration(self.app, self.config)
            ui._handle(" ")
            self.assertTrue(notified[-1][1]["python"]["lsp"])
            self.assertFalse(notified[-1][1]["python"]["linter"])

    def test_settings_respects_activity_and_concurrent_provider_saves(self):
        self.patch_resolve(lambda name, policy: decision(name, policy))
        ui = renorm_settings_ui.SettingsUI(self.app)
        ui._handle("5")
        with patch.object(renorm_maintenance, "activity", return_value=active()):
            ui._handle(" ")
            self.assertIn("plan is unavailable", ui.notice)
            self.assertEqual(renorm_config.load(self.app, self.catalog), self.config)
        manager = renorm_manager_ui.ManagerUI(self.app)
        manager._cycle_policy("typst")
        renorm_manager.save_configuration(self.app, manager.stage)
        ui._handle(" ")
        self.assertIn("Changed elsewhere", ui.notice)
        self.assertEqual(renorm_config.load(self.app, self.catalog), manager.stage)
        ui._handle(" ")
        saved = renorm_config.load(self.app, self.catalog)
        self.assertFalse(saved["languages"]["python"]["lsp"])
        self.assertEqual(saved["dependencies"], manager.stage["dependencies"])

    def test_auto_checks_only_missing_selected_tools_and_full_check_covers_copies(self):
        self.config["dependencies"]["providers"]["typst"] = "shared"
        second = self.base / "second"
        second.mkdir()
        self._isolate_public_tools(self.empty_bin, second)
        private = self.seed_release("typst") / "typst"
        first = self.empty_bin / "typst"
        other = second / "typst"
        unused = second / "gh"
        self.config["features"]["github"] = False
        for path in (first, other, unused):
            shutil.copy2(private, path)
        renorm_config.save(self.app, self.config)
        event = threading.Event()
        with patch.object(renorm_deps.Dependencies, "check",
                          side_effect=lambda name, path: ("1.0", "broken" if path == other else "")) as check, \
                patch.object(renorm_deps.Dependencies, "verify"):
            _, _, packages = renorm_manager.load_display(self.app, self.config, event)
            check.assert_called_once_with("typst", first)
            tool = next(item for item in packages["packages"] if item["name"] == "typst")
            self.assertEqual(tool["provider_status"], "compatible")
            check.reset_mock()
            renorm_manager.load_display(self.app, self.config, event)
            check.assert_not_called()
            _, report, _ = renorm_manager.load_display(self.app, self.config, event, validate_all=True)
            self.assertCountEqual([call.args[1] for call in check.call_args_list],
                                  [first, other, private, unused])
            self.assertEqual(report["validation"], {"count": 4, "issues": [
                {"name": "typst", "path": str(other), "error": "broken", "provider_ok": True}]})
            ui = renorm_manager_ui.ManagerUI(self.app)
            ui._overview_cache = (report, None)
            detail = next(row["text"] for row in ui._maintenance_entries()
                          if str(other) in row.get("text", ""))
            self.assertIn("broken", detail)
            self.assertIn("Selected provider compatible", detail)
            self.assertEqual(renorm_config.load(self.app, self.catalog), self.config)

    def _isolate_public_tools(self, *paths):
        for method, value in (("public_path", list(paths)), ("_clangd_paths", [])):
            patcher = patch.object(renorm_deps.Dependencies, method, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_validate_all_confirmation_cancel_and_draft(self):
        self._isolate_public_tools()
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._cycle_policy("typst")
        ui._open_page(2)
        action = next(row for row in ui._entries() if row.get("label") == "Validate All")
        ui._prompt = SimpleNamespace(confirm=lambda *args, **kwargs: "cancel")
        ui._activate_entry(action)
        self.assertIsNone(ui._loading)
        ui._prompt.confirm = lambda *args, **kwargs: "validate"
        with ThreadPoolExecutor(max_workers=1) as worker:
            ui._worker = worker
            ui._activate_entry(action)
            cancel = ui._cancelled
            ui._handle("\x1b")
            self.assertTrue(cancel.is_set())
            self.assertFalse(ui._validating_all)
            ui._activate_entry(action)
            ui._loading.result(timeout=10)
            ui._refresh_display()
            self.assertTrue(any("Checked 0 installations" in row.get("text", "") for row in ui._entries()))
            self.assertTrue(ui._dirty())

    def test_ui_models_match_service_facts_and_keep_record_editing(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        self.assertEqual(ui._top_page(), "overview")
        self.assertTrue(ui._overview_entries())
        self.assertEqual(list(dict(renorm_manager_ui.PAGES)), ["overview", "packages", "maintenance"])
        self.assertTrue(any("renorm settings" in item.get("text", "") for item in ui._entries()))
        ui.page = "packages"
        records, error = ui._filtered_packages()
        self.assertIsNone(error)
        self.assertTrue(any(record.get("name") == "python-runtime" for record in records))
        state = SimpleNamespace(
            notice="", _screen=SimpleNamespace(getmaxyx=lambda: (24, 80)),
            _top_page=lambda: "packages", _package_editing=True,
            _package_search="👩🏽‍💻e\u0301🇨🇳", _rows_cache=[])
        renorm_manager_ui.ManagerUI._handle(state, "\x7f")
        self.assertEqual(state._package_search, "👩🏽‍💻e\u0301")

    def test_overview_limits_alerts_to_core_and_verified_provider_changes(self):
        tool = {"name": "pyright", "provider": "private", "status": "uninstalled"}
        status = {"missing": ["typst"], "tools": [{"name": "typst", "status": "not-checked"}],
                  "mason": {"required_detail": [tool]}}
        with patch.object(renorm_manager, "status_report", return_value=status):
            report = renorm_manager.overview(self.app, self.config)
            self.assertTrue(report["availability"]["unavailable"])
            self.assertEqual(report["warnings"], [])
            tool["alternative"] = {"source": "shared", "ok": True}
            report = renorm_manager.overview(self.app, self.config)
            self.assertEqual([item["name"] for item in report["warnings"]], ["pyright"])
            tool["status"] = "not-checked"
            status["missing"].append("rg")
            report = renorm_manager.overview(self.app, self.config)
            self.assertEqual([item["code"] for item in report["warnings"]], ["core-unavailable"])
            self.assertIn("rg", report["warnings"][0]["message"])

    def test_only_enter_or_mouse_opens_primary_menu(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._handle("2")
        for key in ("\t", curses.KEY_BTAB, curses.KEY_LEFT, curses.KEY_RIGHT, "l", "h", " "):
            ui._handle(key)
            self.assertTrue(ui.menu_focus)
            self.assertEqual(ui.tabs["packages"], "all")
        ui._handle(curses.KEY_ENTER)
        self.assertFalse(ui.menu_focus)
        ui._handle("\t")
        self.assertEqual(ui.tabs["packages"], "core")
        ui._handle("\x1b")
        self.assertTrue(ui.menu_focus)
        ui._draw_menu(24, 100)
        with patch.object(ui, "_get_mouse", return_value=(0, 5, 6, 0, curses.BUTTON1_CLICKED)):
            ui._handle(curses.KEY_MOUSE)
        self.assertFalse(ui.menu_focus)
        self.assertEqual(ui.page, "packages")
        self.assertFalse(ui._dirty())

    def test_table_status_alignment_selection_and_footer(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._handle("2")
        ui._handle("\n")
        ui.styles = {"selected_success": 1, "selected_title": 2}
        ui._screen = SimpleNamespace(getmaxyx=lambda: (20, width), erase=lambda: None,
                                     bkgdset=lambda *args: None)
        entries = [{"kind": "row", "id": name, "label": name, "status": status,
                    "provider": "Shared", "detail": "1.0", "payload": {"kind": "package", "name": name}}
                   for name, status in (("中文" * 30, "Available"), ("Lua", "Unavailable"))]
        entries.insert(1, {"kind": "heading", "text": "Language servers"})
        for width in (48, 80, 112):
            with self.subTest(width=width), patch.object(ui, "_entries", return_value=entries), \
                    patch.object(ui, "_put") as put:
                ui._draw()
                cells = {call.args[2]: call.args for call in put.call_args_list}
                self.assertNotIn(cells["Language servers"][0], ui._row_hits)
                self.assertLess(cells["Available"][0], cells["Language servers"][0])
                self.assertLess(cells["Language servers"][0], cells["Unavailable"][0])
                self.assertEqual(cells["Status"][1], cells["Available"][1])
                self.assertEqual(cells["Status"][1], cells["Unavailable"][1])
                self.assertEqual(cells["Available"][3], "selected_success")
                self.assertEqual(cells["Unavailable"][3], "warning")
                self.assertEqual(cells[ui._glyph("▶", ">")][0], cells["Available"][0])
                hints = " ".join(call.args[2] for call in put.call_args_list if call.args[0] >= 18)
                for shortcut in ("Reload", "Quit", "Review", "Help"):
                    self.assertEqual(hints.count(shortcut), 1)
                with patch.object(ui, "_get_mouse", return_value=(
                        0, cells["Unavailable"][1], cells["Unavailable"][0], 0, curses.BUTTON1_CLICKED)):
                    ui._mouse()
                self.assertEqual(ui.detail["name"], "Lua")
                ui._handle("\x1b")
                ui.selection.clear()

    def test_loading_allows_navigation_and_reload_discards_old_result(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        started = threading.Event()
        release = threading.Event()
        calls = []
        load = renorm_manager.load_display

        def delayed(app, config, cancelled):
            calls.append(cancelled)
            if len(calls) == 1:
                started.set()
                self.assertTrue(release.wait(5))
                return None, {"status": {"obsolete": True}}, {}
            return load(app, config, cancelled)

        with ThreadPoolExecutor(max_workers=1) as worker, patch.object(
                renorm_manager, "load_display", delayed):
            ui._worker = worker
            ui._refresh_display()
            try:
                self.assertTrue(started.wait(2))
                self.assertTrue(any("Checking" in row.get("text", "") for row in ui._entries()))
                ui._handle(curses.KEY_DOWN)
                self.assertEqual(ui.page, "packages")
                ui._handle("\n")
                self.assertFalse(any(row.get("id", "").startswith("package:") for row in ui._entries()))
                ui._handle("\n")
                self.assertFalse(ui._dirty())
                ui._handle(curses.KEY_RIGHT)
                self.assertEqual(ui.tabs["packages"], "core")
                ui._handle(curses.KEY_LEFT)
                self.assertIn("Checking", ui._entries()[0]["text"])
                ui._handle("r")
                self.assertTrue(calls[0].is_set())
                ui._refresh_display()
            finally:
                release.set()
            ui._loading.result(timeout=5)
            ui._refresh_display()
            self.assertNotIn("obsolete", ui._status()[0])
            ui._handle("l")
            self.assertEqual(ui.tabs["packages"], "core")
            self.assertTrue(all(item.get("category", "core") == "core"
                                for item in ui._filtered_packages()[0]))
            ui._handle("2")
            self.assertEqual(ui.tabs["packages"], "core")
            self.assertTrue(any(row.get("id", "").startswith("package:") for row in ui._entries()))

    def test_display_reuses_health_until_reload_and_does_not_launch_tool_probes(self):
        self.seed_release("typst")
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._handle("2")
        with patch.object(renorm_private, "load", wraps=renorm_private.load) as load, \
                patch.object(renorm_private, "health", wraps=renorm_private.health) as health, \
                patch("renorm_validation.probe_candidate", side_effect=AssertionError("probe")):
            self.assertIsNone(ui._inventory()[1])
            ui._cycle_policy("typst")
            self.assertIsNone(ui._status()[1])
            self.assertIsNone(ui._inventory()[1])
            ui._package_detail_entries("typst")
            self.assertEqual(load.call_count, 1)
            self.assertEqual(sum(call.args[1] == "typst" for call in health.call_args_list), 1)
            ui._reload_action()
            self.assertIsNone(ui._inventory()[1])
            self.assertEqual(load.call_count, 2)

    def test_pending_runtime_is_distinct_from_known_missing_dependency(self):
        report = {"tools": [{"name": "node", "status": "not-checked"},
                            {"name": "npm", "status": "compatible"}],
                  "mason": {"required_detail": [{"name": "pyright", "status": "compatible"}]}}
        result = renorm_manager.availability(self.app, self.config, report)
        self.assertIn("python.lsp", result["unchecked"])
        self.assertFalse(result["components"]["python"]["lsp"])
        report["tools"][1]["status"] = "uninstalled"
        self.assertIn("python.lsp", renorm_manager.availability(
            self.app, self.config, report)["unavailable"])

    def test_manager_opens_without_core_or_explicit_python(self):
        with isolation.isolated_environment(prefix="rt-manager-nocore-") as layout:
            config_dir = layout.config / "renormterm"
            config_dir.mkdir(parents=True)
            config = self.catalog.default_config()
            for name in config["dependencies"]["providers"]:
                config["dependencies"]["providers"][name] = "shared"
            config["python"] = {"mode": "explicit", "path": "/nonexistent/python3"}
            config_path = config_dir / "config.json"
            config_path.write_text(json.dumps(self.catalog.normalized(config), indent=2) + "\n")
            before = config_path.read_bytes()
            env = dict(layout.env)
            env["PATH"] = str(layout.bin)
            env.pop("RENORM_PYTHON", None)
            master, slave = pty.openpty()
            rows, cols = 30, 120
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            process = subprocess.Popen(
                [str(ROOT / "bin/renorm"), "manage"], env=env, cwd=str(layout.home),
                stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
            os.close(slave)
            captured = bytearray()
            try:
                deadline = time.monotonic() + 15
                steps = [(b"Maintenance", b"3\njj\n"), (b"Run checks on all installed tools", b"v"),
                         (b"Checked ", b"q")]
                while time.monotonic() < deadline:
                    ready, _, _ = select.select([master], [], [], 0.1)
                    if ready:
                        try:
                            chunk = os.read(master, 65536)
                        except OSError:
                            chunk = b""
                        captured.extend(chunk)
                    if steps and steps[0][0] in captured:
                        _, keys = steps.pop(0)
                        os.write(master, keys)
                    if process.poll() is not None:
                        break
                if process.poll() is None:
                    process.wait(timeout=5)
            finally:
                os.close(master)
                if process.poll() is None:
                    os.killpg(process.pid, 9)
                    process.wait(timeout=5)
            output = bytes(captured).decode("utf-8", "replace")
            self.assertEqual(process.returncode, 0, output[-2000:])
            self.assertIn("RenormTerm Manager", output)
            self.assertIn("Overview", output)
            self.assertFalse(steps, output[-1800:])
            self.assertNotIn("Features", output)
            self.assertEqual(config_path.read_bytes(), before)
            self.assertFalse((layout.state / "renormterm" / "managed").exists())

    def test_manager_operation_review_matches_cli_extra_installations(self):
        plan = self.synthetic_package_plan()
        cli = renorm_install.format_plan(plan)
        service_lines = renorm_manager.operation_review_lines(plan)
        self.assertEqual(cli, "\n".join(text for _role, text in service_lines))
        self.assertIn("Additional Installations:", cli)
        self.assertIn("node@1.0", cli)
        self.assertIn("type=direct runtime prerequisite", cli)
        self.assertIn("reason: Required to run ruff", cli)
        self.assertIn("chain: ruff -> node", cli)
        ui = renorm_manager_ui.ManagerUI(self.app)
        with patch.object(renorm_manager, "build_operation_plan", return_value=plan):
            ui._start_operation_review({"kind": "install", "names": ["ruff"]},
                                       "Install ruff")
        self.assertEqual(ui.mode, "review")
        text = "\n".join(line for _role, line in ui.review["lines"])
        self.assertIn("Additional Installations", text)
        self.assertIn("node@1.0", text)
        self.assertIn("chain: ruff -> node", text)
        self.assertTrue(ui.review["can_apply"])
        self.assertEqual(ui.review["value"]["expect"],
                         renorm_manager.plan_digest(plan))

    def test_review_change_invalidates_confirmation_before_commit(self):
        first = self.synthetic_package_plan()
        second = self.synthetic_package_plan(changed=True)
        ui = renorm_manager_ui.ManagerUI(self.app)
        with patch.object(renorm_manager, "build_operation_plan", return_value=first):
            ui._start_operation_review({"kind": "install", "names": ["ruff"]},
                                       "Install ruff")
        value = dict(ui.review["value"])
        with patch.object(renorm_manager, "build_operation_plan", return_value=second), \
                patch.object(renorm_install, "apply_package_plan",
                             side_effect=AssertionError("stale plan applied")):
            with self.assertRaises(renorm_manager.PlanChanged):
                renorm_manager.apply_request(self.app, value)
        self.assertIn("preparation-tool", {item["name"] for item in second["additional"]})

    def test_manager_package_actions_follow_shared_health(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        self.assertEqual(
            [item["label"] for item in renorm_manager.package_operation_actions(self.app, "typst")],
            ["Install Private"])
        root = self.seed_release("typst")
        self.assertEqual(
            [item["label"] for item in renorm_manager.package_operation_actions(self.app, "typst")],
            ["Uninstall Private"])
        ui.detail = {"kind": "package", "name": "typst"}
        ui.mode = "detail"
        actions = [entry for entry in ui._detail_entries()
                   if entry.get("payload", {}).get("action", "").startswith("package-")]
        self.assertEqual([entry["label"] for entry in actions], ["Uninstall Private"])
        (root / "extra").write_text("broken")
        self.assertEqual(
            [item["label"] for item in renorm_manager.package_operation_actions(self.app, "typst")],
            ["Repair", "Uninstall Private"])
        (root / "extra").unlink()
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.HEALTHY)

    def test_manager_packages_ignores_unknown_mason_residual(self):
        self.seed_release("typst")
        residual = self.app.RUNTIME_DATA / "mason/packages/ghost-tool"
        residual.mkdir(parents=True)
        (residual / "ghost-tool").write_text("#!/bin/sh\nexit 0\n")
        (residual / "ghost-tool").chmod(0o755)
        (residual / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/ghost-tool@1.0"}}))
        called = []

        def responder(name, policy):
            called.append(name)
            return decision(name, policy, "uninstalled")

        with patch.object(
                renorm_deps.Dependencies, "resolve", autospec=True,
                side_effect=lambda deps, name, config=None, *, policy=None,
                probe=True, recheck=False, exclude=None: responder(
                    name, policy or deps.configured_policy(config, name))):
            ui = renorm_manager_ui.ManagerUI(self.app)
            ui.page = "packages"
            entries = ui._package_entries()
            detail = ui._package_detail_entries("typst")
        text = "\n".join(entry.get("text", "") + entry.get("label", "")
                         for entry in entries)
        self.assertNotIn("Package inventory unavailable", text)
        self.assertTrue(any(entry.get("id") == "package:typst" for entry in entries))
        self.assertFalse(any("ghost-tool" in str(entry) for entry in entries))
        self.assertNotIn("ghost-tool", called)
        self.assertIn("typst", called)
        self.assertTrue(any("Provider" in entry.get("text", "") for entry in detail))

    def test_inline_maintenance_reviews_default_upgrade_and_cancel_returns_to_page(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        temporary, prepared = self.prepare_upgrade_stub("upgrade-cancel")
        with patch.object(renorm_manager, "prepare_upgrade", return_value=prepared) as prepare, \
                patch.object(ui, "_run_plan") as apply:
            ui._handle("3")
            self.assertIn("Clean Up", [row.get("text") for row in ui._entries()])
            ui._handle("\n")
            self.assertEqual(ui._selected_entry()["id"], "action:upgrade-review")
            ui._handle(" ")
            prepare.assert_not_called()
            ui._handle("\n")
            prepare.assert_called_once_with(self.app, None)
            self.assertEqual(ui.mode, "review")
            ui._handle("\x1b")
            self.assertEqual((ui.page, ui.mode, ui.menu_focus), ("maintenance", "main", False))
            self.assertFalse(temporary.exists())
            apply.assert_not_called()

    def test_inline_upgrade_target_mouse_and_error_return(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._open_page(2)
        ui._handle(curses.KEY_DOWN)
        ui._handle("\n")
        for key in "v1.2.3":
            ui._handle(key)
        ui._handle("\n")
        self.assertEqual(ui._selected_entry()["id"], "action:upgrade-review")
        ui._handle(curses.KEY_DOWN)
        ui._handle("\n")
        ui._handle("3")
        ui._handle("\x1b")
        self.assertEqual(ui._upgrade_input, "v1.2.3")
        ui._row_hits[5] = (2, next(row for row in ui._entries()
                                  if row.get("id") == "action:upgrade-review"))
        with patch.object(ui, "_get_mouse", return_value=(0, 6, 5, 0, curses.BUTTON1_CLICKED)), \
                patch.object(renorm_manager, "prepare_upgrade", side_effect=RuntimeError("offline")) as prepare:
            ui._mouse()
            prepare.assert_called_once_with(self.app, "v1.2.3")
        self.assertEqual(ui.mode, "text")
        ui._handle("\x1b")
        self.assertEqual((ui.page, ui.mode), ("maintenance", "main"))
        self.assertEqual(ui._upgrade_input, "v1.2.3")

    def test_manager_clean_review_removes_selected_resources_and_refreshes(self):
        cache = self.base / "cache/renormterm/nvim"
        cache.mkdir(parents=True)
        (cache / "cache-entry").write_text("cache")
        residual = self.app.RUNTIME_DATA / "tools/residual-tool"
        residual.mkdir(parents=True)
        (residual / "file").write_text("residual")
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._open_page(2)
        with ThreadPoolExecutor(max_workers=1) as worker:
            ui._worker = worker
            ui._refresh_display()
            self.assertTrue(any("Scanning" in row.get("text", "") for row in ui._entries()))
            ui._clean_task.result(timeout=5)
            ui._refresh_display()
            entries = ui._entries()
        self.assertIn(str(cache), ui._clean_selected)
        self.assertNotIn(str(residual), ui._clean_selected)
        residual_entry = next(entry for entry in entries if entry.get("id") == "clean:" + str(residual))
        ui._toggle_entry(residual_entry)
        self.assertIn(str(residual), ui._clean_selected)
        ui._handle(curses.KEY_DOWN)
        ui._handle(curses.KEY_DOWN)
        self.assertEqual(ui._selected_entry()["id"], "action:validate-all")
        ui._handle(curses.KEY_DOWN)
        self.assertEqual(ui._selected_entry()["id"], "action:restore-personal")
        ui._handle(curses.KEY_DOWN)
        self.assertEqual(ui._selected_entry()["id"], "action:clean-review")
        ui._handle("\n")
        self.assertEqual(ui.mode, "review")
        ui._handle("\x1b")
        self.assertTrue(cache.exists() and residual.exists())
        self.assertEqual(ui.mode, "main")
        self.assertEqual(ui.page, "maintenance")
        ui._handle("\n")
        self.assertEqual(ui.mode, "review")
        text = "\n".join(line for _role, line in ui.review["lines"])
        self.assertIn("Residual Private", text)
        self.assertIn("Residual", text)

        def fake_run(value, title, concise=False):
            self.assertEqual(value["request"]["kind"], "clean")
            renorm_manager.apply_request(self.app, value)
            return 0, "Removed selected cleanup entries"

        with patch.object(ui, "_run_plan", side_effect=fake_run):
            ui._apply_review()
        self.assertFalse(cache.exists())
        self.assertFalse(residual.exists())
        self.assertEqual(ui.mode, "text")
        self.assertIn("completed", ui.text["title"])
        self.assertIsNone(ui._clean_plan)
        self.assertIsNone(ui._clean_selected)

    def test_manager_operation_failure_reloads_real_records_without_optimism(self):
        plan = self.synthetic_package_plan()
        ui = renorm_manager_ui.ManagerUI(self.app)
        with patch.object(renorm_manager, "build_operation_plan", return_value=plan):
            ui._start_operation_review({"kind": "install", "names": ["ruff"]},
                                       "Install ruff")
            before = renorm_config.snapshot(self.app)

            def fake_run(value, title, concise=False):
                with patch.object(renorm_install, "apply_package_plan",
                                  side_effect=RuntimeError("injected apply failure")), \
                        patch("renorm_maintenance.print_package_plan"):
                    try:
                        renorm_manager.apply_request(self.app, value)
                    except RuntimeError as error:
                        return 1, str(error)
                return 0, ""

            with patch.object(ui, "_run_plan", side_effect=fake_run):
                ui._apply_review()
        self.assertEqual(ui.mode, "text")
        self.assertIn("failed", ui.text["title"])
        text = "\n".join(line for _role, line in ui.text["lines"])
        self.assertIn("injected apply failure", text)
        self.assertIn("State was reloaded from the real records", text)
        self.assertIn("_inventory_cache", ui.__dict__)
        self.assertEqual(renorm_config.snapshot(self.app), before)


    def test_config_plan_uses_edit_snapshot_and_rejects_other_manager_review(self):
        first = renorm_manager_ui.ManagerUI(self.app)
        second = renorm_manager_ui.ManagerUI(self.app)
        original_snapshot = renorm_config.snapshot(self.app)
        self.assertEqual(first.base_snapshot, original_snapshot)
        self.assertEqual(second.base_snapshot, original_snapshot)
        first._cycle_policy("typst")
        second._cycle_policy("rg")
        # A's review uses the snapshot captured for its draft without re-reading
        # the configuration through renorm_config.load().
        with patch.object(renorm_config, "load",
                          side_effect=AssertionError("draft review re-read disk config")):
            plan, error = first._config_plan()
        self.assertIsNone(error)
        self.assertEqual(plan["base"], renorm_manager.snapshot_digest(original_snapshot))
        self.assertEqual([item["name"] for item in plan["changes"]["providers"]], ["typst"])
        # A saves first through the real maintenance lock and configuration core.
        first._start_config_review()
        self.assertEqual(first.mode, "review")
        with patch.object(first, "_run_plan", side_effect=self.apply_reviewed_config):
            first._apply_review()
        saved = renorm_config.load(self.app, self.catalog)
        self.assertNotEqual(saved["dependencies"]["providers"]["typst"], self.config["dependencies"]["providers"]["typst"])
        self.assertEqual(saved["dependencies"]["providers"]["rg"], self.config["dependencies"]["providers"]["rg"])
        self.assertNotEqual(renorm_config.snapshot(self.app), second.base_snapshot)
        # B clicks Review only after A saved: its old draft must be rejected,
        # not re-planned against the new disk snapshot.
        before_review = renorm_config.snapshot(self.app)
        with patch.object(second, "_run_plan",
                          side_effect=AssertionError("stale draft submitted")):
            second._start_config_review()
        self.assertEqual(second.mode, "main")
        self.assertIsNone(second.review)
        self.assertTrue(second.config_conflict)
        self.assertIn("changed in another session", second.notice)
        self.assertEqual(renorm_config.snapshot(self.app), before_review)
        self.assertEqual(renorm_config.load(self.app, self.catalog), saved)
        with self.assertRaises(renorm_manager.ConfigChanged):
            renorm_manager.config_plan(
                self.app, second.stage, base_snapshot=second.base_snapshot)
        # Reloading discards the stale draft and adopts the saved snapshot.
        second._prompt = SimpleNamespace(confirm=lambda *args: "discard")
        second._reload_action()
        self.assertFalse(second._dirty())
        self.assertFalse(second.config_conflict)
        self.assertEqual(second.base_config, saved)
        self.assertEqual(second.base_snapshot, renorm_config.snapshot(self.app))

    def test_reload_reads_draft_and_snapshot_from_the_same_revision(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._cycle_policy("typst")
        changed = self.catalog.default_config()
        changed["features"]["git"] = False
        previous = ui.base_snapshot
        with patch.object(renorm_config, "snapshot", wraps=renorm_config.snapshot) as read:
            renorm_config.save(self.app, changed)
            ui._prompt = SimpleNamespace(confirm=lambda *args: "discard")
            ui._reload_action()
            self.assertEqual(read.call_count, 1)
        self.assertEqual(ui.stage, changed)
        self.assertEqual(json.loads(ui.base_snapshot), ui.base_config)
        with self.assertRaises(renorm_manager.ConfigChanged):
            renorm_manager.save_configuration(self.app, self.config, base_snapshot=previous)
        self.assertEqual(renorm_config.load(self.app, self.catalog), changed)

    def test_manager_uses_mason_and_runtime_evidence_for_components(self):
        report = {"tools": [{"name": name, "status": "compatible"} for name in ("node", "npm")],
                  "mason": {"required_detail": [{"name": "pyright", "status": "compatible"}]}}
        for expected in (True, False):
            result = renorm_manager.availability(self.app, self.config, report)
            self.assertEqual(result["components"]["python"]["lsp"], expected)
            report["tools"][0]["status"] = "uninstalled"
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._load_error = "probe failed"
        self.assertTrue(any("probe failed" in row.get("text", "") for row in ui._entries()))

    def test_reload_action_preserves_draft_when_disk_snapshot_unchanged(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._cycle_policy("typst")
        draft = json.loads(json.dumps(ui.stage))
        base_snapshot = ui.base_snapshot
        ui._reload_action()
        self.assertEqual(ui.base_config, self.config)
        self.assertEqual(ui.base_snapshot, base_snapshot)
        self.assertEqual(ui.stage, draft)
        self.assertIsNone(ui.config_error)
        self.assertFalse(ui.config_conflict)
        self.assertTrue(ui._dirty())
        self.assertEqual(renorm_config.load(self.app, self.catalog), self.config)

    def test_reload_action_discards_draft_after_other_manager_save(self):
        first = renorm_manager_ui.ManagerUI(self.app)
        second = renorm_manager_ui.ManagerUI(self.app)
        second._cycle_policy("rg")
        first._cycle_policy("typst")
        first._start_config_review()
        with patch.object(first, "_run_plan", side_effect=self.apply_reviewed_config):
            first._apply_review()
        saved = renorm_config.load(self.app, self.catalog)
        self.assertNotEqual(second.stage, saved)
        second._prompt = SimpleNamespace(confirm=lambda *args: "keep")
        draft = json.loads(json.dumps(second.stage))
        original = second.base_snapshot
        second._handle("r")
        self.assertEqual(second.stage, draft)
        self.assertEqual(second.base_snapshot, original)
        self.assertTrue(second._dirty())
        self.assertTrue(second.config_conflict)
        second._prompt = SimpleNamespace(confirm=lambda *args: "discard")
        second._reload_action()
        self.assertEqual(second.base_config, saved)
        self.assertEqual(second.base_snapshot, renorm_config.snapshot(self.app))
        self.assertEqual(second.stage, saved)
        self.assertIsNone(second.config_error)
        self.assertFalse(second.config_conflict)
        self.assertFalse(second._dirty())
        self.assertIsNone(second.review)
        self.assertIn("discarded", second.notice)
        # The refreshed Manager reviews and saves against the new snapshot.
        second._cycle_policy("rg")
        second._start_config_review()
        self.assertEqual(second.mode, "review")
        with patch.object(second, "_run_plan", side_effect=self.apply_reviewed_config):
            second._apply_review()
        final = renorm_config.load(self.app, self.catalog)
        self.assertEqual(final["dependencies"]["providers"]["typst"], saved["dependencies"]["providers"]["typst"])
        self.assertNotEqual(final["dependencies"]["providers"]["rg"],
                            saved["dependencies"]["providers"]["rg"])
        self.assertEqual(second.base_config, final)
        self.assertEqual(second.base_snapshot, renorm_config.snapshot(self.app))
        self.assertEqual(second.stage, final)

    def test_reload_action_failure_preserves_state_and_recovers(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._cycle_policy("typst")
        draft = json.loads(json.dumps(ui.stage))
        base_snapshot = ui.base_snapshot
        config_file = renorm_config.config_path(self.app)
        broken = b"{not valid json\n"
        config_file.write_bytes(broken)
        ui._reload_action()
        self.assertTrue(ui.config_error)
        self.assertIn("incompatible", ui.config_error)
        self.assertIn("reload failed", ui.notice)
        self.assertEqual(ui.notice_role, "warning")
        self.assertEqual(ui.base_config, self.config)
        self.assertEqual(ui.base_snapshot, base_snapshot)
        self.assertEqual(ui.stage, draft)
        self.assertIsNone(ui.review)
        self.assertEqual(config_file.read_bytes(), broken)
        # A failed snapshot read also keeps the last authoritative state.
        with patch.object(renorm_config, "snapshot",
                          side_effect=OSError("permission denied")):
            ui._reload_action()
        self.assertIn("permission denied", ui.config_error)
        self.assertEqual(ui.base_snapshot, base_snapshot)
        self.assertEqual(ui.stage, draft)
        config_file.write_bytes(base_snapshot)
        ui._reload_action()
        self.assertIsNone(ui.config_error)
        self.assertEqual(ui.base_snapshot, base_snapshot)
        self.assertEqual(ui.stage, draft)
        self.assertNotIn("reload failed", ui.notice)
        self.assertTrue(ui._dirty())
        with patch.object(ui, "_run_plan", side_effect=self.apply_reviewed_config):
            ui._start_config_review()
            ui._apply_review()
        saved = renorm_config.load(self.app, self.catalog)
        self.assertNotEqual(saved["dependencies"]["providers"]["typst"], self.config["dependencies"]["providers"]["typst"])

    def test_manager_exits_after_successful_upgrade_and_cleans_temporary_resources(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        temporary, prepared = self.prepare_upgrade_stub("upgrade-success")
        before = renorm_config.snapshot(self.app)
        with patch.object(renorm_manager, "prepare_upgrade", return_value=prepared):
            ui._start_upgrade_review()
        self.assertEqual(ui.mode, "review")
        self.assertTrue(temporary.exists())
        with patch.object(ui, "_run_plan", return_value=(0, "Upgrade complete.\n")), \
                patch.object(ui, "_reload_config",
                             side_effect=AssertionError("hot switched after upgrade")), \
                patch.object(ui, "_invalidate",
                             side_effect=AssertionError("invalidated after upgrade")), \
                patch.object(renorm_manager_ui, "terminal_ui",
                             side_effect=lambda _draw: (ui._apply_review(), 0)[1]):
            output = io.StringIO()
            with redirect_stdout(output):
                code = ui.run()
        self.assertEqual(code, 0)
        self.assertTrue(ui._exit_after_upgrade)
        self.assertFalse(temporary.exists())
        self.assertIsNone(ui._upgrade_prepared)
        self.assertIsNone(ui.review)
        message = output.getvalue()
        self.assertIn("Reopen RenormTerm Manager", message)
        self.assertEqual(renorm_config.snapshot(self.app), before)

    def test_manager_upgrade_failure_keeps_existing_error_page(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        temporary, prepared = self.prepare_upgrade_stub("upgrade-failure")
        with patch.object(renorm_manager, "prepare_upgrade", return_value=prepared):
            ui._start_upgrade_review()
        reloads = []
        with patch.object(ui, "_run_plan", return_value=(1, "Upgrade failed detail\n")), \
                patch.object(ui, "_reload_config",
                             side_effect=lambda *args, **kwargs: reloads.append(True)):
            ui._apply_review()
        self.assertFalse(ui._exit_after_upgrade)
        self.assertEqual(ui.mode, "text")
        self.assertIn("failed", ui.text["title"])
        text = "\n".join(line for _role, line in ui.text["lines"])
        self.assertIn("Upgrade failed detail", text)
        self.assertIn("State was reloaded from the real records", text)
        self.assertEqual(reloads, [True])
        self.assertFalse(temporary.exists())
        self.assertIsNone(ui._upgrade_prepared)

if __name__ == "__main__":
    unittest.main()
