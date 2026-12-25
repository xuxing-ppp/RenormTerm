#!/usr/bin/env python3
"""Standalone Manager services, configuration review and curses entry checks."""

import curses
import fcntl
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
import renorm_maintenance
import renorm_manager
import renorm_manager_ui
import renorm_python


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
            store=self.app.STATE / "managed",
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
        self.assertIn("does not switch Providers automatically", reminder["message"])
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._overview = lambda: (report, None)
        text = "\n".join(entry.get("text", "") for entry in ui._overview_entries())
        self.assertIn(reminder["message"], text)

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
        ui._set_feature(next(iter(base["features"])),
                        not base["features"][next(iter(base["features"]))])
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
        features = list(self.catalog.features)
        first._toggle_feature(features[0])
        second._toggle_feature(features[1])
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
        ui._toggle_feature(next(iter(self.catalog.features)))
        self.assertFalse((self.app.STATE / "managed").exists())
        self.assertIsNone(ui._session if hasattr(ui, "_session") else None)
        report = renorm_activity.activity(self.app)
        self.assertFalse(renorm_activity.blocks(report))
        with patch.object(renorm_maintenance, "activity", return_value=active()):
            other = renorm_manager_ui.ManagerUI(self.app)
            other._toggle_feature(next(iter(self.catalog.features)))
            self.assertEqual(other._entries()[0]["kind"], "heading")

    def test_ui_models_match_service_facts_and_keep_record_editing(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        self.assertEqual(ui._top_page(), "overview")
        self.assertTrue(ui._overview_entries())
        ui.page = "features"
        entries = ui._feature_entries()
        self.assertTrue(any(entry.get("payload", {}).get("kind") == "feature"
                            for entry in entries))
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
                sent = False
                while time.monotonic() < deadline:
                    ready, _, _ = select.select([master], [], [], 0.1)
                    if ready:
                        try:
                            chunk = os.read(master, 65536)
                        except OSError:
                            chunk = b""
                        captured.extend(chunk)
                    text = captured.decode("utf-8", "replace")
                    if not sent and "RenormTerm Manager" in text and "Overview" in text:
                        if "Unavailable Core dependencies" in text or "Maintenance" in text:
                            os.write(master, b"q")
                            sent = True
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
            self.assertEqual(config_path.read_bytes(), before)
            self.assertFalse((layout.state / "renormterm" / "managed").exists())


if __name__ == "__main__":
    unittest.main()
