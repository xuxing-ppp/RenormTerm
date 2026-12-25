#!/usr/bin/env python3
"""RenormTerm Manager entry, reviewed plans and curses smoke tests."""

from concurrent.futures import Future
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import curses
import io
import json
import os
import time
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

import renorm_config
import renorm_deployment
import renorm_deps
import renorm_maintenance
import renorm_managed
import renorm_manager
import renorm_manager_ui
import renorm_platform
import renorm_settings_ui
import renorm_validation

import fixture_host


def load_app():
    loader = SourceFileLoader("renorm_manager_fixture", str(ROOT / "bin/renorm"))
    spec = spec_from_loader(loader.name, loader)
    module = module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


class FakeScreen:
    def __init__(self, height=24, width=100):
        self.height, self.width = height, width

    def getmaxyx(self):
        return self.height, self.width

    def bkgdset(self, *args):
        pass

    def erase(self):
        pass

    def refresh(self):
        pass

    def addstr(self, *args):
        pass


class ScriptedMouse:
    """Return queued keys, then stop the loop with SystemExit."""

    def __init__(self, script):
        self.script = list(script)
        self.timeouts = []

    def read(self, timeout=-1):
        self.timeouts.append(timeout)
        if not self.script:
            raise SystemExit
        value = self.script.pop(0)
        if value == "stop":
            raise SystemExit
        return value


class FakeManager:
    def __init__(self, base):
        self.base = base
        self.store = base / "state/renormterm/managed"
        self.socket = base / "run/zellij/tmux"
        self.panes_value = []
        self.created = 0
        self.focused = False
        self.calls = []
        self.origin_value = None
        self.session_live = {}

    @staticmethod
    def private(path):
        path.mkdir(parents=True, mode=0o700, exist_ok=True)

    @staticmethod
    def write_file(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
        path.chmod(0o600)

    def origin(self):
        return self.origin_value

    def menu_theme(self):
        return "dark"

    def zellij(self, *args, **options):
        self.calls.append(args)
        if "new-pane" in args:
            self.created += 1
            argument = args[-1] if args and args[-1] in ("_manager", "_settings") else "_manager"
            self.panes_value = [{
                "id": 5, "pane_id": "terminal_5", "is_plugin": False, "exited": False,
                "terminal_command": str(ROOT / "bin/renorm") + " " + argument,
            }]
            return SimpleNamespace(returncode=0, stdout="terminal_5\n", stderr="")
        if "list-panes" in args:
            return SimpleNamespace(returncode=0,
                                   stdout=json.dumps(self.panes_value), stderr="")
        if "list-clients" in args:
            pane = "terminal_5" if self.focused else "terminal_1"
            return SimpleNamespace(
                returncode=0, stderr="",
                stdout="CLIENT_ID ZELLIJ_PANE_ID RUNNING_COMMAND\n1 " + pane + " bash\n")
        if "pipe" in args:
            if "renorm-focus-pane" in args:
                self.focused = True
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def panes(self, name):
        return self.panes_value

    def zellij_sessions(self, **options):
        return self.session_live

    def terminals(self, workspace=None):
        return []

    def scope(self, kind, key=""):
        return set()

    def live(self):
        return {}

    @contextmanager
    def locked(self, write=False):
        data = {"workspaces": {"renormterm-abcdef012345": {"path": str(self.base / "project")}},
                "terminals": {}}
        yield data


class ManagerTests(unittest.TestCase):
    def tool(self, path, version="fixture 1.0", body=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\ncase \"$1\" in --version) echo '"
                        + version + "';; *) echo 'RenormTerm docx pptx xlsx typst --bash --files --json';; esac\n")
        path.chmod(0o755)
        return path

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.app = load_app()
        self.addCleanup(lambda: sys.modules.pop("renorm_manager_fixture", None))
        self.manager = FakeManager(self.base)
        self.manager.origin_value = "renormterm-abcdef012345"
        self.patch = patch.multiple(
            self.app,
            HOME=self.base / "home",
            CONFIG=self.base / "config/renormterm",
            DATA=self.base / "data/renormterm",
            STATE=self.base / "state/renormterm",
            CACHE=self.base / "cache/renormterm",
            RUNTIME_DATA=self.base / "data/renormterm/runtime",
            MANIFEST=self.base / "state/renormterm/deployment.json",
            ENTRY=self.base / "home/.local/bin/renorm",
            ROOT=ROOT,
            host=SimpleNamespace(DARWIN=False, LINUX=True, MANAGED=False,
                                 copy_runtime=renorm_platform.copy_runtime,
                                 preview_ended=renorm_platform.preview_ended),
            manager=lambda: self.manager,
            zellij_env=lambda make=True: {"ZELLIJ_SOCKET_DIR": str(self.base / "run/zellij")},
            paths=lambda: {},
            install_lazy=lambda runtime: None,
            editor_check=lambda *args, **kwargs: None,
            needs_lua_launcher_repair=lambda runtime: False,
        )
        self.patch.start()
        self.addCleanup(self.patch.stop)
        fixture_host.isolate(self, self.base / "home/.local/bin")
        self.app.STATE.mkdir(parents=True, exist_ok=True)
        self.catalog = renorm_config.Catalog(ROOT)
        renorm_config.save(self.app, self.catalog.default_config())

    def review_manager_config(self, ui):
        """Approve the real Manager Review plan and run its worker functions."""
        outcome = {}

        def run_worker(argv, _title, concise=False):
            value = renorm_manager.load_plan(self.app, Path(argv[-1]))
            try:
                with redirect_stdout(io.StringIO()):
                    code = renorm_manager.apply_config_plan(self.app, value)
            except renorm_manager.PlanChanged as error:
                outcome["error"] = error
                return renorm_manager.PLAN_CHANGED, str(error)
            except Exception as error:
                outcome["error"] = error
                return 1, str(error)
            return code, ""

        with patch.object(ui, "_review", return_value=True), \
                patch.object(ui, "_system", side_effect=run_worker), \
                patch.object(ui, "_refresh"):
            ui._config_review()
        return outcome

    def test_projects_restores_linux_systemd_runtime(self):
        self.manager.projects = Mock(return_value=0)
        with patch.object(sys, "argv", ["renorm", "projects"]), patch.dict(
                os.environ, {"RENORM_SYSTEMD_RUNTIME_DIR": "/run/user/1234",
                             "XDG_RUNTIME_DIR": "/tmp/private"}):
            self.assertEqual(self.app.main(), 0)
            self.assertEqual(os.environ["XDG_RUNTIME_DIR"], "/run/user/1234")
        self.manager.projects.assert_called_once_with()

    def test_systemd_runtime_is_only_restored_from_workspace_shells(self):
        with patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/tmp/private"}, clear=False):
            os.environ.pop("RENORM_SYSTEMD_RUNTIME_DIR", None)
            self.app.restore_systemd_runtime()
            self.assertEqual(os.environ["XDG_RUNTIME_DIR"], "/tmp/private")

    def test_browse_explains_how_to_load_shell_integration(self):
        with TemporaryDirectory() as directory:
            def fake_run(argv, **kwargs):
                Path(argv[4]).write_bytes(b"cd\0" + os.fsencode(directory) + b"\0")
                return SimpleNamespace(returncode=0)

            output, error = io.StringIO(), io.StringIO()
            with patch("os.isatty", return_value=True), \
                    patch.object(self.app.sp, "run", side_effect=fake_run), \
                    redirect_stdout(output), redirect_stderr(error):
                self.assertEqual(self.app.browse(directory), 0)
        self.assertEqual(output.getvalue().strip(), directory)
        self.assertIn("load it to use 'rb'", error.getvalue())

    def test_manager_pane_requires_the_exact_internal_argument(self):
        panes = [
            {"id": 1, "terminal_command": str(ROOT / "bin/renorm") + " _manager",
             "is_plugin": False, "exited": False},
            {"id": 2, "terminal_command": str(ROOT / "bin/renorm") + " _manager-open",
             "is_plugin": False, "exited": False},
            {"id": 3, "terminal_command": "/tmp/renorm _manager/other",
             "is_plugin": False, "exited": False},
            {"id": 4, "terminal_command": str(ROOT / "bin/renorm") + " _manager",
             "is_plugin": False, "exited": True},
        ]
        found = renorm_manager.internal_pane(panes, argument=renorm_manager.MANAGER_ARGUMENT)
        self.assertEqual(renorm_manager.pane_id(found), "terminal_1")
        self.assertEqual(
            renorm_manager.pane_id(renorm_manager.internal_pane(
                panes, {"pane": "terminal_1"}, renorm_manager.MANAGER_ARGUMENT)),
            "terminal_1")

    def test_open_workspace_reuses_and_focuses_an_existing_manager(self):
        self.manager.panes_value = [{
            "id": 5, "pane_id": "terminal_5", "is_plugin": False, "exited": False,
            "terminal_command": str(ROOT / "bin/renorm") + " _manager",
        }]
        with patch.dict(os.environ, {"ZELLIJ_ORIGIN_PANE_ID": "terminal_1",
                                     "ZELLIJ_PANE_ID": "1"}, clear=False):
            self.assertEqual(renorm_manager.open_workspace(self.app), 0)
        self.assertEqual(self.manager.created, 0)
        self.assertTrue(self.manager.focused)

    def test_internal_pane_argument_is_independent(self):
        panes = [
            {"id": 1, "terminal_command": str(ROOT / "bin/renorm") + " _manager",
             "is_plugin": False, "exited": False},
            {"id": 2, "terminal_command": str(ROOT / "bin/renorm") + " _settings",
             "is_plugin": False, "exited": False},
        ]
        self.assertEqual(
            renorm_manager.pane_id(renorm_manager.internal_pane(
                panes, argument=renorm_settings_ui.SETTINGS_ARGUMENT)), "terminal_2")
        self.assertEqual(
            renorm_manager.pane_id(renorm_manager.internal_pane(
                panes, argument=renorm_manager.MANAGER_ARGUMENT)), "terminal_1")

    def test_settings_pane_uses_its_own_namespace(self):
        self.manager.origin_value = "renormterm-abcdef012345"
        with patch.dict(os.environ, {"ZELLIJ_ORIGIN_PANE_ID": "terminal_1",
                                     "ZELLIJ_PANE_ID": "1"}, clear=False):
            renorm_settings_ui.open_settings(self.app)
            self.assertEqual(self.manager.created, 1)
            self.manager.focused = False
            renorm_settings_ui.open_settings(self.app)
        self.assertEqual(self.manager.created, 1)
        self.assertTrue(self.manager.focused)
        self.assertFalse(renorm_manager.record_path(
            self.app, "renormterm-abcdef012345", "manager").exists())

    def test_open_workspace_creates_once_then_reuses(self):
        with patch.dict(os.environ, {"ZELLIJ_ORIGIN_PANE_ID": "terminal_1",
                                     "ZELLIJ_PANE_ID": "1"}, clear=False):
            self.assertEqual(renorm_manager.open_workspace(self.app), 0)
            self.assertEqual(self.manager.created, 1)
            self.manager.focused = False
            self.assertEqual(renorm_manager.open_workspace(self.app), 0)
        self.assertEqual(self.manager.created, 1)
        self.assertTrue(self.manager.focused)

    def test_stale_instance_record_is_cleared(self):
        renorm_manager.write_record(self.app, "renormterm-abcdef012345", "terminal_9")
        record = renorm_manager.record_path(self.app, "renormterm-abcdef012345")
        data = json.loads(record.read_text())
        data["pid"] = 99999999
        record.write_text(json.dumps(data))
        self.assertIsNone(renorm_manager.stale_record(self.app, "renormterm-abcdef012345"))
        self.assertFalse(record.exists())

    def test_plan_file_is_private_and_removed_after_load(self):
        value = {"version": 1, "kind": "repair", "request": {"kind": "repair", "names": ["x"]},
                 "expect": "0" * 64}
        path = renorm_manager.write_plan(self.app, value)
        try:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(renorm_manager.load_plan(self.app, path)["kind"], "repair")
            self.assertFalse(path.exists())
        finally:
            path.unlink(missing_ok=True)

    def test_plan_file_outside_state_is_rejected(self):
        outside = self.base / "outside.json"
        outside.write_text("{}")
        with self.assertRaises(RuntimeError):
            renorm_manager.load_plan(self.app, outside)

    def test_config_apply_rejects_a_changed_snapshot(self):
        config = self.catalog.default_config()
        config["features"]["git"] = not renorm_config.load(
            self.app, self.catalog)["features"]["git"]
        config["preset"] = "custom"
        base = renorm_config.snapshot(self.app)
        plan = {"version": 1, "kind": "config", "base": renorm_manager.snapshot_digest(base),
                "config": config, "prune_unused_private": False,
                "output": "reviewed", "digest": "0" * 64}
        changed = self.catalog.default_config()
        changed["features"]["pdf_preview"] = False
        renorm_config.save(self.app, changed)
        with self.assertRaises(renorm_manager.ConfigChanged):
            renorm_manager.apply_config_plan(self.app, plan)

    def test_config_apply_rejects_a_changed_install_plan(self):
        config = self.catalog.default_config()
        config["preset"] = "recommended"
        base = renorm_config.snapshot(self.app)
        plan = {"version": 1, "kind": "config", "base": renorm_manager.snapshot_digest(base),
                "config": config, "prune_unused_private": False,
                "output": "reviewed", "digest": "0" * 64}
        real = renorm_maintenance.install
        calls = []

        def tracked(app, options):
            calls.append(options.dry_run)
            if options.dry_run:
                return real(app, options)
            raise AssertionError("unreviewed operation executed")

        with patch.object(renorm_maintenance, "install", side_effect=tracked), \
                patch.object(renorm_manager, "capture_install", return_value="different plan"):
            with self.assertRaises(renorm_manager.PlanChanged):
                renorm_manager.apply_config_plan(self.app, plan)
        self.assertEqual(calls, [])

    def test_package_uninstall_plans_the_reviewed_installation(self):
        installation = {"source": "private", "backend": "Mason",
                        "installation": "/runtime/mason/packages/texlab"}
        with patch.object(renorm_maintenance, "plan_package_uninstall",
                          return_value={"kind": "package-uninstall"}) as plan:
            value = renorm_manager.build_operation_plan(self.app, {
                "kind": "package-uninstall", "name": "texlab",
                "installation": installation})
        self.assertEqual(value, {"kind": "package-uninstall"})
        plan.assert_called_once_with(self.app, "texlab", config=None,
                                     installation=installation)

    def test_install_request_plans_a_missing_package(self):
        with patch.object(renorm_maintenance, "plan_package_repair",
                          return_value={"kind": "repair"}) as plan:
            value = renorm_manager.build_operation_plan(
                self.app, {"kind": "repair", "names": ["texlab"], "install": True})
        self.assertEqual(value, {"kind": "repair"})
        plan.assert_called_once_with(self.app, ["texlab"], config=None,
                                     install_missing=True, activate=False)

    def test_relocation_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "Unknown Manager operation"):
            renorm_manager.build_operation_plan(self.app, {
                "kind": "relocation", "names": ["typst"]})

    def test_config_apply_passes_snapshot_to_install(self):
        config = self.catalog.default_config()
        config["features"]["pdf_preview"] = not config["features"]["pdf_preview"]
        config["preset"] = "custom"
        base = renorm_config.snapshot(self.app)
        captured = {}

        def install(_app, options):
            captured["options"] = options

        plan = {"version": 1, "kind": "config", "base": renorm_manager.snapshot_digest(base),
                "config": config, "output": "reviewed", "digest": None}
        with patch.object(renorm_manager, "capture_install", return_value="reviewed"), \
                patch.object(renorm_maintenance, "install", side_effect=install):
            plan.update(renorm_manager.config_plan(self.app, config))
            renorm_manager.apply_config_plan(self.app, plan)
        options = captured["options"]
        self.assertEqual(options.expected_config, base)
        self.assertFalse(options.prune_unused_private)
        self.assertTrue(options.full_scan)
        self.assertTrue(options.yes)
        self.assertEqual(options.config_data["features"]["pdf_preview"],
                         config["features"]["pdf_preview"])

    def test_node_npm_policy_override_survives_review_and_apply(self):
        config = self.catalog.default_config()
        config["preset"] = "custom"
        for values in config["languages"].values():
            for role in values:
                values[role] = False
        config["languages"]["python"]["lsp"] = True
        config["dependencies"]["overrides"].update({"node": "shared", "npm": "shared"})
        plan = renorm_manager.config_plan(self.app, config)
        self.assertNotIn("Unknown dependencies", plan["output"])
        self.assertNotIn("node: install a compatible", " ".join(plan["blockers"]))
        base = renorm_config.snapshot(self.app)
        value = {"version": 1, "kind": "config",
                 "base": renorm_manager.snapshot_digest(base),
                 "config": config, "prune_unused_private": False,
                 "output": plan["output"], "digest": plan["digest"]}
        captured = {}
        real = renorm_maintenance.install

        def install(app, options):
            if options.dry_run:
                return real(app, options)
            captured["options"] = options

        with patch.object(renorm_maintenance, "install", side_effect=install):
            renorm_manager.apply_config_plan(self.app, value)
        self.assertEqual(captured["options"].config_data["dependencies"]["overrides"],
                         {"node": "shared", "npm": "shared"})

    def test_manager_review_apply_persists_explicit_default_without_binding_change(self):
        from renorm_manager_ui import ManagerUI
        runtime = self.app.RUNTIME_DATA
        private = self.tool(runtime / "tools/pandoc/pandoc", "pandoc 3.14")
        deps = renorm_deps.Dependencies(self.app)
        selection = {
            "schema": 3,
            "selected": {"pandoc": "tools/pandoc/pandoc"},
            "verified": {"pandoc": renorm_deps.signature(private)},
            "releases": {"pandoc": deps.releases["pandoc"]["sha256"]},
        }
        renorm_deps.write_selection(runtime, selection["selected"], selection)
        before_wrapper = (runtime / "commands/pandoc").read_text()
        ui = ManagerUI(self.app)
        ui.session = None
        self.assertNotIn("pandoc", ui.base_config["dependencies"]["overrides"])
        ui._stage_policy("pandoc", "private")
        self.assertEqual(ui.stage["dependencies"]["overrides"].get("pandoc"), "private")
        self.assertEqual(ui._pending_changes(), 1)
        self.assertEqual(ui._config_diff()["policies"],
                         [("pandoc", "inherited (private)", "private")])
        with patch.object(renorm_maintenance, "activity",
                          side_effect=AssertionError("semantic-only change checked activity")):
            outcome = self.review_manager_config(ui)
        self.assertNotIn("error", outcome)
        self.assertEqual(renorm_config.load(self.app, self.catalog)
                         ["dependencies"]["overrides"].get("pandoc"), "private")
        saved = json.loads((runtime / "dependencies.json").read_text())
        self.assertEqual(saved["selected"], selection["selected"])
        self.assertEqual(saved["releases"], selection["releases"])
        self.assertEqual((runtime / "commands/pandoc").read_text(), before_wrapper)
        self.assertEqual(ui._pending_changes(), 0)
        self.assertEqual(ui._config_diff()["policies"], [])
        restarted = ManagerUI(self.app)
        restarted.session = None
        self.assertEqual(restarted.base_config["dependencies"]["overrides"].get("pandoc"),
                         "private")
        restarted._stage_policy("pandoc", "private")
        self.assertIn("unchanged", restarted.notice)
        self.assertEqual(restarted._pending_changes(), 0)

    def test_manager_review_apply_private_to_shared_keeps_external_and_private_copy(self):
        from renorm_manager_ui import ManagerUI
        config = renorm_config.load(self.app, self.catalog)
        config["dependencies"]["overrides"]["pandoc"] = "private"
        renorm_config.save(self.app, config)
        runtime = self.app.RUNTIME_DATA
        private = self.tool(runtime / "tools/pandoc/pandoc", "pandoc 3.14")
        shared = self.tool(self.app.ENTRY.parent / "pandoc", "pandoc 3.14")
        shared_before = shared.read_bytes()
        deps = renorm_deps.Dependencies(self.app)
        selection = {
            "schema": 3,
            "selected": {"pandoc": "tools/pandoc/pandoc"},
            "verified": {"pandoc": renorm_deps.signature(private)},
            "releases": {"pandoc": deps.releases["pandoc"]["sha256"]},
        }
        renorm_deps.write_selection(runtime, selection["selected"], selection)
        ui = ManagerUI(self.app)
        ui.session = None
        ui._stage_policy("pandoc", "shared")
        self.assertEqual(ui.stage["dependencies"]["overrides"].get("pandoc"), "shared")
        self.assertEqual(ui._config_diff()["policies"], [("pandoc", "private", "shared")])
        outcome = self.review_manager_config(ui)
        self.assertNotIn("error", outcome)
        self.assertEqual(renorm_config.load(self.app, self.catalog)
                         ["dependencies"]["overrides"].get("pandoc"), "shared")
        saved = json.loads((runtime / "dependencies.json").read_text())
        self.assertEqual(saved["selected"].get("pandoc"), str(shared))
        self.assertTrue(renorm_deps.command_matches(runtime, "pandoc", str(shared)))
        self.assertTrue(private.is_file())
        self.assertEqual(shared.read_bytes(), shared_before)
        self.assertEqual(ui._pending_changes(), 0)

    def test_manager_review_apply_shared_to_private_reuses_current_pin_private(self):
        from renorm_manager_ui import ManagerUI
        config = renorm_config.load(self.app, self.catalog)
        config["dependencies"]["overrides"]["pandoc"] = "shared"
        renorm_config.save(self.app, config)
        runtime = self.app.RUNTIME_DATA
        private = self.tool(runtime / "tools/pandoc/pandoc", "pandoc 3.14")
        shared = self.tool(self.app.ENTRY.parent / "pandoc", "pandoc 3.14")
        shared_before = shared.read_bytes()
        deps = renorm_deps.Dependencies(self.app)
        selection = {
            "schema": 3,
            "selected": {"pandoc": str(shared)},
            "verified": {"pandoc": renorm_deps.signature(private)},
            "releases": {"pandoc": deps.releases["pandoc"]["sha256"]},
        }
        renorm_deps.write_selection(runtime, selection["selected"], selection)
        ui = ManagerUI(self.app)
        ui.session = None
        ui._stage_policy("pandoc", "private")
        self.assertEqual(ui.stage["dependencies"]["overrides"].get("pandoc"), "private")
        self.assertEqual(ui._config_diff()["policies"], [("pandoc", "shared", "private")])
        plan, error = ui._config_plan()
        self.assertIsNone(error)
        self.assertEqual(plan["providers"].get("pandoc"), "private")
        self.assertEqual(plan["paths"].get("pandoc"), "tools/pandoc/pandoc")
        self.assertNotIn("Plan pandoc:", plan["output"])
        with patch.object(renorm_deps.Dependencies, "unpack",
                          side_effect=AssertionError("current-pin private copy was replaced")):
            outcome = self.review_manager_config(ui)
        self.assertNotIn("error", outcome)
        self.assertEqual(renorm_config.load(self.app, self.catalog)
                         ["dependencies"]["overrides"].get("pandoc"), "private")
        saved = json.loads((runtime / "dependencies.json").read_text())
        self.assertEqual(saved["selected"].get("pandoc"), "tools/pandoc/pandoc")
        self.assertEqual(saved["releases"].get("pandoc"), deps.releases["pandoc"]["sha256"])
        self.assertTrue(renorm_deps.command_matches(runtime, "pandoc", str(private)))
        self.assertEqual(shared.read_bytes(), shared_before)

    def test_manager_review_apply_refreshes_stale_private_pin_during_provider_switch(self):
        from renorm_manager_ui import ManagerUI
        config = renorm_config.load(self.app, self.catalog)
        config["dependencies"]["overrides"]["pandoc"] = "shared"
        renorm_config.save(self.app, config)
        runtime = self.app.RUNTIME_DATA
        old_private = self.tool(runtime / "tools/pandoc/pandoc", "pandoc 3.13-old")
        shared = self.tool(self.app.ENTRY.parent / "pandoc", "pandoc 3.14")
        shared_before = shared.read_bytes()
        deps = renorm_deps.Dependencies(self.app)
        pin = deps.releases["pandoc"]["sha256"]
        selection = {
            "schema": 3,
            "selected": {"pandoc": str(shared)},
            "verified": {"pandoc": renorm_deps.signature(old_private)},
            "releases": {"pandoc": "0" * 64},
        }
        renorm_deps.write_selection(runtime, selection["selected"], selection)

        def unpack(_deps, name, target, archive=None):
            self.assertEqual(name, "pandoc")
            target.mkdir()
            return self.tool(target / "pandoc", "pandoc 3.14-refreshed")

        ui = ManagerUI(self.app)
        ui.session = None
        ui._stage_policy("pandoc", "private")
        plan, error = ui._config_plan()
        self.assertIsNone(error)
        self.assertEqual(plan["blockers"], [])
        self.assertEqual(plan["providers"].get("pandoc"), "private")
        self.assertEqual(plan["paths"].get("pandoc"), "tools/pandoc/pandoc")
        self.assertIn("Plan pandoc: private release", plan["output"])
        with patch.object(renorm_deps.Dependencies, "unpack", unpack):
            outcome = self.review_manager_config(ui)
        self.assertNotIn("error", outcome)
        self.assertEqual(renorm_config.load(self.app, self.catalog)
                         ["dependencies"]["overrides"].get("pandoc"), "private")
        saved = json.loads((runtime / "dependencies.json").read_text())
        self.assertEqual(saved["selected"].get("pandoc"), "tools/pandoc/pandoc")
        self.assertEqual(saved["releases"].get("pandoc"), pin)
        self.assertIn("pandoc 3.14-refreshed", (runtime / "tools/pandoc/pandoc").read_text())
        self.assertTrue(renorm_deps.signature_matches(
            runtime / "tools/pandoc/pandoc", saved["verified"]["pandoc"]))
        self.assertTrue(renorm_deps.command_matches(
            runtime, "pandoc", str(runtime / "tools/pandoc/pandoc")))
        self.assertEqual(shared.read_bytes(), shared_before)
        self.assertEqual(list(self.app.DATA.glob(".candidate-*")), [])

    def test_manager_refresh_failure_preserves_shared_binding_and_old_private_copy(self):
        from renorm_manager_ui import ManagerUI
        config = renorm_config.load(self.app, self.catalog)
        config["dependencies"]["overrides"]["pandoc"] = "shared"
        renorm_config.save(self.app, config)
        runtime = self.app.RUNTIME_DATA
        old_private = self.tool(runtime / "tools/pandoc/pandoc", "pandoc 3.13-old")
        old_contents = old_private.read_text()
        shared = self.tool(self.app.ENTRY.parent / "pandoc", "pandoc 3.14")
        deps = renorm_deps.Dependencies(self.app)
        selection = {
            "schema": 3,
            "selected": {"pandoc": str(shared)},
            "verified": {"pandoc": renorm_deps.signature(old_private)},
            "releases": {"pandoc": "0" * 64},
        }
        renorm_deps.write_selection(runtime, selection["selected"], selection)
        before_receipt = (runtime / "dependencies.json").read_bytes()
        ui = ManagerUI(self.app)
        ui.session = None
        ui._stage_policy("pandoc", "private")
        with patch.object(renorm_deps.Dependencies, "unpack",
                          side_effect=RuntimeError("injected archive failure")):
            outcome = self.review_manager_config(ui)
        self.assertIn("injected archive failure", str(outcome.get("error")))
        self.assertEqual(renorm_config.load(self.app, self.catalog)
                         ["dependencies"]["overrides"].get("pandoc"), "shared")
        self.assertEqual((runtime / "dependencies.json").read_bytes(), before_receipt)
        self.assertTrue(renorm_deps.command_matches(runtime, "pandoc", str(shared)))
        self.assertEqual(old_private.read_text(), old_contents)
        self.assertEqual(list(self.app.DATA.glob(".candidate-*")), [])

    def test_manager_config_apply_rolls_back_after_manifest_failure(self):
        config = self.catalog.default_config()
        config["preset"] = "custom"
        config["features"]["pdf_preview"] = True
        previous = renorm_config.snapshot(self.app)
        plan = {"version": 1, "kind": "config",
                "base": renorm_manager.snapshot_digest(previous),
                "config": config, "prune_unused_private": False,
                "output": "reviewed",
                "digest": None}

        class Deps:
            records = {"mason": {}}

            @staticmethod
            def mason_receipts():
                return {}

            @staticmethod
            def sync_mason_records(*_args, **_kwargs):
                raise RuntimeError("manifest commit failed")

        with patch.object(renorm_manager, "capture_install", return_value="reviewed"), \
                patch.object(self.app, "dependency_plan",
                             return_value=(Deps(), {}, {},
                                           {"default": "auto", "overrides": {}})), \
                patch.object(self.app, "setup_runtime", return_value=None):
            plan.update(renorm_manager.config_plan(self.app, config))
            with self.assertRaisesRegex(RuntimeError, "manifest commit failed"):
                renorm_manager.apply_config_plan(self.app, plan)
        self.assertEqual(renorm_config.snapshot(self.app), previous)

    def test_config_apply_records_python_selection_atomically(self):
        config = self.catalog.default_config()
        config["python"] = {"mode": "explicit", "path": sys.executable}
        base = renorm_config.snapshot(self.app)
        plan = {"version": 1, "kind": "config",
                "base": renorm_manager.snapshot_digest(base),
                "config": config, "prune_unused_private": False,
                "output": "reviewed",
                "digest": None}
        captured = {}
        validation = {"interpreter": {"path": sys.executable}}

        def install(options):
            captured["options"] = options

        with patch.object(renorm_manager, "capture_install", return_value="reviewed"), \
                patch.object(renorm_maintenance, "set_python",
                             return_value=validation) as set_python, \
                patch.object(self.app, "install", side_effect=install):
            plan.update(renorm_manager.config_plan(self.app, config))
            renorm_manager.apply_config_plan(self.app, plan)
        self.assertEqual(captured["options"].python_record, sys.executable)
        self.assertEqual(set_python.call_count, 2)
        self.assertTrue(set_python.call_args.kwargs.get("dry_run"))


    def test_config_noop_skips_installer(self):
        config = renorm_config.load(self.app, self.catalog)
        with patch.object(self.app, "install") as install:
            plan = renorm_manager.config_plan(self.app, config)
            value = dict(plan, config=config, base=renorm_manager.snapshot_digest(
                renorm_config.snapshot(self.app)))
            self.assertEqual(renorm_manager.apply_config_plan(self.app, value), 0)
            install.assert_not_called()

    def test_structured_digest_ignores_output_and_checks_selected_path(self):
        config = self.catalog.default_config()
        config["preset"] = "full"
        expected = "tools/typst/typst"

        def capture(_app, options):
            options.plan_paths = {"typst": expected}
            return f"probe in /tmp/{id(options)}"

        with patch.object(renorm_manager, "capture_install", side_effect=capture):
            plan = renorm_manager.config_plan(self.app, config)
            value = dict(plan, config=config, base=renorm_manager.snapshot_digest(
                renorm_config.snapshot(self.app)))
            self.assertEqual(renorm_manager.apply_config_plan(self.app, value, dry_run=True), 0)
            expected = "/other/typst"
            with self.assertRaises(renorm_manager.PlanChanged):
                renorm_manager.apply_config_plan(self.app, value, dry_run=True)

    def test_scope_distinguishes_policy_and_closes_runtime_dependents(self):
        base = {"dependencies": {"overrides": {}},
                "tools": {"node", "npm"}}
        catalog = SimpleNamespace()
        deps = SimpleNamespace(app=self.app, catalog=catalog,
                               names={"node", "npm"},
                               brew={"node": "node", "npm": "node"},
                               packages={"node": "node", "npm": "node"},
                               mason={"lsp": {"runtime": ["node"]}},
                               default_policy=lambda name: "shared")
        with patch.object(renorm_config, "load", return_value=base):
            explicit = {"dependencies": {"overrides": {"node": "private"}},
                        "tools": {"node", "npm"}}
            self.assertEqual(self.app.config_dependency_scope(deps, explicit, {"selected": {}}, []),
                             {"lsp", "node", "npm"})
            added = {"dependencies": {"overrides": {}},
                     "tools": {"node", "npm", "lsp"}}
            self.assertEqual(self.app.config_dependency_scope(
                deps, added, {"selected": {}}, [], extra={"lsp"}),
                {"lsp", "node", "npm"})

    def test_scoped_clangd_switch_preserves_copies_and_skips_sync(self):
        from shutil import which
        if not all(which(tool) for tool in ("cc", "c++")):
            self.skipTest("clangd compatibility checks need C and C++ compiler commands")
        config = self.catalog.default_config()
        config["preset"] = "custom"
        for values in config["languages"].values():
            for role in values:
                values[role] = False
        config["languages"]["c"]["lsp"] = True
        config["dependencies"]["overrides"]["clangd"] = "private"
        renorm_config.save(self.app, config)
        runtime = self.app.RUNTIME_DATA
        private = runtime / "mason/packages/clangd/nested/bin/clangd"
        private.parent.mkdir(parents=True)
        private.write_text("#!/bin/sh\necho clangd version 23.1.0\n")
        private.chmod(0o755)
        mason_bin = runtime / "mason/bin"
        mason_bin.mkdir(parents=True)
        (mason_bin / "clangd").symlink_to("../packages/clangd/nested/bin/clangd")
        receipt = private.parents[2] / "mason-receipt.json"
        receipt.write_text(json.dumps({"source": {"id": "pkg:test/clangd@23.1.0"},
                                       "links": {"bin": {"clangd": "nested/bin/clangd"}}}))
        external = self.base / "external/clangd"
        external.parent.mkdir()
        external.write_text("#!/bin/sh\ncase \"$1\" in\n"
                            "--version) echo clangd version 21.0.0;;\n"
                            "*) echo 'All checks completed, 0 errors';;\nesac\n")
        external.chmod(0o755)
        selection = {"schema": 3, "selected": {"rg": "/missing/untouched/rg"},
                     "verified": {"rg": {"pending": True}}, "releases": {}}
        renorm_deps.write_selection(runtime, selection["selected"], selection,
                                    aliases={"clangd": "mason/bin/clangd"})
        untouched_wrapper = runtime / "commands/rg"
        untouched_wrapper.write_text("#!/bin/sh\nexit 13\n")
        (runtime / "mason-selected.txt").write_text("clangd\n")
        (runtime / ".locks").write_text(self.app.lock_hash(["clangd"]))
        target = json.loads(json.dumps(config))
        target["dependencies"]["overrides"]["clangd"] = "shared"
        with patch.object(renorm_deps.Dependencies, "_clangd_paths", return_value=[external]), \
                patch.object(self.app, "install_lazy") as lazy, \
                patch.object(self.app, "editor_check") as editor:
            plan = renorm_manager.config_plan(self.app, target)
            self.assertEqual(plan["blockers"], [])
            self.assertEqual(plan["paths"], {"clangd": str(external)})
            value = dict(plan, config=target, base=renorm_manager.snapshot_digest(
                renorm_config.snapshot(self.app)))
            self.assertEqual(renorm_manager.apply_config_plan(self.app, value), 0)
        lazy.assert_not_called()
        editor.assert_not_called()
        self.assertTrue(private.is_file() and external.is_file())
        self.assertFalse((runtime / "mason-selected.txt").read_text())
        self.assertEqual((runtime / ".locks").read_text(), self.app.lock_hash([]))
        self.assertTrue(renorm_deps.command_matches(runtime, "clangd", str(external)))
        saved = json.loads((runtime / "dependencies.json").read_text())
        self.assertEqual(saved["selected"]["rg"], selection["selected"]["rg"])
        # External evidence lives in the probe cache, not Private provenance.
        self.assertNotIn("rg", saved["verified"])
        self.assertEqual(untouched_wrapper.read_text(), "#!/bin/sh\nexit 13\n")

    def test_scoped_mason_install_keeps_unrelated_stale_lock(self):
        self._scoped_mason_apply(repair=False)

    def test_scoped_mason_repair_preserves_another_packages_dangling_link(self):
        self._scoped_mason_apply(repair=True)

    def _scoped_mason_apply(self, repair):
        config = self.catalog.default_config()
        config["preset"] = "custom"
        for values in config["languages"].values():
            for role in values:
                values[role] = False
        renorm_config.save(self.app, config)
        runtime = self.app.RUNTIME_DATA
        runtime.mkdir(parents=True)
        renorm_deps.write_selection(runtime, {},
                                    {"schema": 3, "selected": {}, "verified": {}, "releases": {}})
        (runtime / "mason-selected.txt").write_text("")
        (runtime / ".locks").write_text("stale")
        unrelated = runtime / "mason/bin/unrelated"
        if repair:
            (runtime / "mason-selected.txt").write_text("clangd\n")
            package = runtime / "mason/packages/clangd"
            package.mkdir(parents=True, exist_ok=True)
            (package / "mason-receipt.json").write_text(
                json.dumps({"source": {"id": "pkg:test/clangd@22.0.0"}}))
            unrelated.parent.mkdir()
            unrelated.symlink_to("../packages/unrelated/unrelated")
            (unrelated.parent / "clangd").symlink_to("../packages/clangd/clangd")
            renorm_deps.Dependencies(self.app).sync_mason_records(["clangd"])
        target = json.loads(json.dumps(config))
        target["languages"]["c"]["lsp"] = True
        target["dependencies"]["overrides"]["clangd"] = "private"

        def mason_install(stage, *, mason_names):
            self.assertEqual(mason_names, {"clangd"})
            package = stage / "mason/packages/clangd"
            package.mkdir(parents=True, exist_ok=True)
            (package / "mason-receipt.json").write_text(
                json.dumps({"source": {"id": "pkg:test/clangd@23.1.0"}}))
            binary = package / "clangd"
            binary.write_text("#!/bin/sh\necho clangd version 23.1.0\n")
            binary.chmod(0o755)
            links = stage / "mason/bin"
            links.mkdir(exist_ok=True)
            link = links / "clangd"
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to("../packages/clangd/clangd")

        with patch.object(self.app, "editor_check", side_effect=mason_install) as editor, \
                patch.object(self.app, "install_lazy") as lazy:
            plan = renorm_maintenance.plan_package_repair(
                self.app, ["clangd"], config=target,
                install_missing=not repair)
            self.assertEqual(plan["errors"], [])
            self.assertEqual(plan["install_signature"]["paths"],
                             {"clangd": "mason/bin/clangd"})
            renorm_maintenance.apply_package_repair(self.app, plan)
        lazy.assert_not_called()
        self.assertEqual(editor.call_count, 1)
        self.assertEqual((runtime / ".locks").read_text(), "stale")
        self.assertEqual((runtime / "mason-selected.txt").read_text(), "clangd\n")
        self.assertTrue(renorm_deps.Dependencies(self.app).mason_owned("clangd"))
        if repair:
            self.assertTrue(unrelated.is_symlink())

    def test_reviewed_operation_digest_is_enforced(self):
        request = {"kind": "clean", "paths": ["/tmp/example"]}
        with patch.object(renorm_manager, "build_operation_plan",
                          return_value={"kind": "clean", "items": []}):
            with self.assertRaises(renorm_manager.PlanChanged):
                renorm_manager.apply_request(
                    self.app, {"request": request, "expect": "0" * 64})

    def test_clean_selection_rejects_blocked_and_missing_items(self):
        plan = {"items": [
            {"category": "cache", "path": "/tmp/a", "size": 1, "blocked": None},
            {"category": "private", "path": "/tmp/b", "size": 2, "blocked": "running"},
        ], "notices": [], "total": 3}
        with self.assertRaises(RuntimeError):
            renorm_maintenance.select_clean(plan, ["/tmp/b"])
        with self.assertRaises(RuntimeError):
            renorm_maintenance.select_clean(plan, ["/tmp/missing"])
        selected = renorm_maintenance.select_clean(plan, ["/tmp/a"])
        self.assertEqual([item["path"] for item in selected["items"]], ["/tmp/a"])

    def test_reviewed_package_repair_digest_is_revalidated(self):
        request = {"kind": "repair", "names": ["typst"]}
        with patch.object(renorm_manager, "build_operation_plan",
                          return_value={"kind": "repair", "items": []}):
            with self.assertRaises(renorm_manager.PlanChanged):
                renorm_manager.apply_request(
                    self.app, {"request": request, "expect": "0" * 64})

    def test_manager_does_not_expose_partial_uninstall(self):
        external = renorm_maintenance.plan_uninstall(self.app)
        self.assertIn("items", external)
        for category in ("runtime", "config", "application"):
            with self.subTest(category=category):
                with self.assertRaisesRegex(RuntimeError, "Unknown Manager operation"):
                    renorm_manager.build_operation_plan(
                        self.app, {"kind": "uninstall", "remove": [category]})


    def test_table_layout_hides_low_priority_columns_without_misalignment(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        columns = [("Tool", 20, 5), ("Policy", 10, 5), ("Source", 12, 5),
                   ("Version", 18, 5), ("Backend", 16, 3)]
        active, starts = ui._table_layout(columns, 60)
        self.assertEqual([title for title, _size, _priority in active],
                         ["Tool", "Policy", "Source"])
        self.assertEqual(starts, [0, 22, 34])
        active, _starts = ui._table_layout(columns, 100)
        self.assertEqual(len(active), 5)

    def test_install_plan_parser_separates_installs_removals_and_keeps(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        output = """Reuse: fd, rg, git
Plan termpdf: private release https://example/termpdf
Plan pyright: private Mason package
Remove unrecorded private tools: gh, lazygit
Retained unrecorded managed Mason packages: marksman
Keep manually installed Mason packages: ruff
"""
        installs, reuse, remove, keep, notes = ui._parse_install_plan(output)
        self.assertEqual([item[0] for item in installs], ["termpdf", "pyright"])
        self.assertEqual(reuse, ["fd", "rg", "git"])
        self.assertEqual(remove, [("Private", "gh, lazygit")])
        self.assertEqual(keep, [("Mason", "marksman"), ("Manual", "ruff")])

    def test_word_wrap_keeps_words_together(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        self.assertEqual(ui._word_wrap("Apply changes before closing Manager?", 30),
                         ["Apply changes before closing", "Manager?"])


    def test_mouse_navigation_and_content_hit_testing(self):
        from renorm_manager_ui import ManagerUI
        from unittest.mock import patch
        import curses
        ui = ManagerUI(self.app)
        ui.session = None
        ui._screen = SimpleNamespace(getmaxyx=lambda: (35, 120))
        ui._nav_positions = {5: 2}
        with patch.object(curses, "getmouse", return_value=(0, 4, 5, 0, curses.BUTTON1_PRESSED)):
            ui._mouse()
        self.assertEqual(ui.section, ("packages", "all"))
        self.assertEqual(ui.focus, "content")
        ui.section = ("packages", "all")
        ui._row_positions = {10: 1}
        ui.views[("packages", "all")] = {"index": 0, "offset": 0}
        with patch.object(curses, "getmouse", return_value=(0, 30, 10, 0, curses.BUTTON1_PRESSED)):
            ui._mouse()
        self.assertEqual(ui.focus, "content")
        self.assertEqual(ui.views[("packages", "all")]["index"], 1)
        ui.focus = "content"
        ui._row_positions = {8: 1}
        with patch.object(curses, "getmouse", return_value=(0, 4, 8, 0, curses.BUTTON4_PRESSED)):
            ui._mouse()
        self.assertEqual(ui.focus, "nav")

    def test_update_reasons_distinguish_pin_version_and_redeploy(self):
        deps = SimpleNamespace(
            releases={"tool": {"sha256": "new-pin", "url": "https://example/v1.2.3/tool"}},
            records={}, saved=lambda: {"releases": {"tool": "new-pin"}})
        self.assertEqual(renorm_maintenance.update_reason(
            self.app, "tool", deps=deps, installed="1.2.3"), "Redeploy (same pin)")
        deps.saved = lambda: {"releases": {"tool": "old-pin"}}
        self.assertEqual(renorm_maintenance.update_reason(
            self.app, "tool", deps=deps, installed="1.2.3"), "Archive pin changed")
        deps.saved = lambda: {"releases": {}}
        self.assertEqual(renorm_maintenance.update_reason(
            self.app, "tool", deps=deps, installed="1.2.3"), "Missing pin: redeploy")
        deps.saved = lambda: {"releases": {"tool": "new-pin"}}
        self.assertEqual(renorm_maintenance.update_reason(
            self.app, "tool", deps=deps, installed="1.0.0"), "Version change")

    def test_change_labels_use_review_reason_categories(self):
        cases = {
            "Version change": "Version update",
            "Archive pin changed": "Archive refresh",
            "Missing pin: redeploy": "Redeploy",
            "Content changed: redeploy": "Modified content",
            "Version unknown: redeploy": "Version unknown",
        }
        for reason, label in cases.items():
            self.assertEqual(renorm_maintenance.update_change_label(reason), label)

    def test_installation_page_consolidates_upgrade_and_uninstall(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("maintenance", "application")
        ui.deployment = {"owner": "renormterm", "root": "/app"}
        blocks = ui._maintenance_application_blocks()
        details = next(block for block in blocks if block.get("type") == "kv_grid")
        pairs = dict(details["groups"][0]["pairs"])
        self.assertEqual(set(pairs), {"Version", "Revision", "Ownership", "Root"})
        self.assertNotIn("Previous", pairs)
        sections = [block.get("text") for block in blocks
                    if block.get("type") == "section"]
        self.assertEqual(sections, ["Application Lifecycle"])
        text_blocks = [block.get("text", "") for block in blocks
                       if block.get("type") == "text"]
        titles = [block.get("text") for block in blocks
                  if block.get("type") == "text" and block.get("role") == "title"]
        self.assertEqual(titles, ["Upgrade", "Uninstall"])
        for command in (
            "renorm manage upgrade",
            "renorm manage upgrade --version VERSION",
            "renorm manage upgrade --archive PATH",
            "renorm manage uninstall",
            "renorm manage uninstall --keep-config",
        ):
            self.assertIn("  " + command, text_blocks)
        all_text = "\n".join(block.get("text", "") for block in blocks)
        self.assertNotIn("rollback", all_text.lower())
        self.assertNotIn("roll back", all_text.lower())
        notes = [block.get("text", "") for block in blocks
                 if block.get("type") == "note"]
        self.assertEqual(sum("external terminal" in note for note in notes), 1)
        self.assertEqual(sum("persistent terminals" in note for note in notes), 1)
        self.assertTrue(any("upgrades and downgrades" in note and "--dry-run" in note
                            for note in notes))
        self.assertTrue(any("Default uninstall" in note
                            and "RenormTerm-managed configuration" in note
                            and "unknown user files are retained" in note
                            and "--keep-config preserves user configuration" in note
                            for note in notes))
        self.assertFalse(any(block.get("payload") for block in blocks))
        self.assertFalse(any(block.get("type") == "action" for block in blocks))

    def test_installation_tab_label_and_description(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        tabs = ui._secondary_tabs("maintenance")
        self.assertEqual(tabs[-1], ("application", "Installation"))
        self.assertEqual([label for _sub, label in tabs],
                         ["Diagnostics", "Find Duplicates", "Clean Up", "Installation"])
        ui.section = ("maintenance", "application")
        self.assertIn("installation", ui._section_description().lower())
        self.assertNotIn("rollback", ui._section_description().lower())

        ui.section = ("overview", None)
        ui._status = lambda: {"python": {}, "missing": [], "validation": {"status": "ok"}}
        with patch.object(ui, "_storage_blocks", return_value=[]), \
                patch.object(ui, "_attention_blocks", return_value=[]):
            overview = ui._overview_blocks()
        self.assertFalse(any("Previous" in str(block) for block in overview))

    def test_diagnostics_uses_authoritative_status_and_lock_guidance(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        library = "fixture-library"
        ui._deps().libraries = {library: "/nonexistent/libfixture.so"}
        ui._status = lambda: {
            "configuration": {"source": "saved"},
            "python": {"effective": {"compatible": True, "version": "3.12.16"}},
            "missing": ["git", "pandoc", library],
            "missing_mason": [],
            "tools": [{"name": "clangd", "status": "incompatible",
                       "error": "no compatible clangd"}],
            "mason": {"required_detail": []},
        }
        ui._diagnostics = (0, "Runtime lock: differs from application\n")
        blocks = ui._maintenance_diagnostics_blocks()
        text = " ".join(block.get("text", "") for block in blocks)
        rows = [block["cells"] for block in blocks if block.get("type") == "table_row"]
        core = next(row for row in rows if row[0] == "Core dependencies")
        self.assertEqual(core[1], "× Failed")
        self.assertIn("git", core[2])
        self.assertIn(library, core[2])
        self.assertNotIn("pandoc", " ".join(row[2] for row in rows))
        providers = next(row for row in rows if row[0] == "Package providers")
        self.assertIn("clangd", providers[2])
        lock = next(row for row in rows if row[0] == "Runtime lock")
        self.assertIn("renorm manage install", lock[2])
        self.assertNotIn("Optional dependencies", " ".join(text for text in
                                                           [row[0] for row in rows]))
        self.assertNotIn("Optional dependencies", text)

    def test_application_footer_hints_match_static_page_and_hidden_review_button(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("maintenance", "application")
        ui.focus = "content"
        ui.deployment = {"owner": "renormterm", "root": "/app"}
        blocks = ui._maintenance_application_blocks()
        shown = []
        ui._put = lambda y, x, text, role="body": shown.append(text)
        ui._draw_footer(20, 120, blocks)
        wide = shown[-1]
        self.assertIn("↑↓ Scroll", wide)
        self.assertIn("Tab/Shift-Tab Section", wide)
        self.assertIn("Esc Nav", wide)
        self.assertNotIn("Enter Select", wide)
        self.assertNotIn("a Apply", wide)
        ui._draw_footer(20, 80, blocks)
        narrow = shown[-1]
        self.assertEqual(narrow, "↑↓ Scroll  Tab  Esc Nav  q")
        self.assertNotIn("a Apply", narrow)
        ui._review_action_hit = None
        shown.clear()
        ui._draw_review_action(2, 120)
        self.assertIsNone(ui._review_action_hit)
        self.assertEqual(shown, [])
        ui.section = ("maintenance", "diagnostics")
        ui._draw_footer(20, 120, blocks)
        self.assertIn("a Review & Apply", shown[-1])

    def test_run_diagnostics_does_not_call_removed_plan_update(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        with patch.object(self.app, "doctor", return_value=0):
            ui._run_diagnostics()
        self.assertEqual(ui._diagnostics, (0, ""))
        self.assertFalse(hasattr(renorm_maintenance, "plan_update"))

    def test_private_policy_for_an_absent_package_does_not_install_it(self):
        config = self.catalog.default_config()
        config["preset"] = "custom"
        config["dependencies"]["overrides"]["node"] = "private"
        plan = renorm_manager.config_plan(self.app, config)
        self.assertTrue(any("node" in item for item in plan["blockers"]))
        self.assertNotIn("node", plan["paths"])

    def test_unsupported_historical_policy_is_not_cycled_back_into_options(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._policy_capabilities = lambda name: {
            "auto": True, "shared": True, "private": False,
            "shared_backend": True, "private_backend": False,
            "shared_existing": True, "private_existing": False, "release": False,
            "brew": False, "apt": True, "mason": False,
            "brew_available": False, "apt_available": True}
        ui.stage["dependencies"]["overrides"]["node"] = "private"
        ui._cycle_policy("node")
        self.assertEqual(ui._deps().configured_policy(ui.stage, "node"), "shared")
        self.assertEqual(ui.stage["dependencies"]["overrides"].get("node"), "shared")

    def test_legacy_invalid_private_policies_can_be_fixed_centrally(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        capabilities = {
            "auto": True, "shared": True, "private": False,
            "shared_backend": True, "private_backend": False,
            "shared_existing": True, "private_existing": False, "release": False,
            "brew": False, "apt": True, "mason": False,
            "brew_available": False, "apt_available": True}

        ui._required = lambda config: {"node"}
        ui._deps = lambda: SimpleNamespace(
            names={"node"}, mason={},
            policy_capabilities=lambda name: capabilities)
        self.assertEqual(ui._policy_suggestions(ui.stage)["items"], [])
        self.assertNotIn("default", ui.stage["dependencies"])
        ui.stage["dependencies"]["overrides"]["node"] = "private"
        suggestions = ui._policy_suggestions(ui.stage)
        self.assertEqual(suggestions["overrides"], {"node": None})
        ui._fix_policies()
        self.assertNotIn("node", ui.stage["dependencies"]["overrides"])

    def test_fix_policies_preserves_other_staged_changes(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._required = lambda config: {"chktex", "texlab", "tex-fmt"}
        ui._deps = lambda: SimpleNamespace(
            names={"chktex"}, mason={},
            policy_capabilities=lambda name: {
                "auto": True, "shared": True, "private": False,
                "shared_backend": True, "private_backend": False,
                "shared_existing": True, "private_existing": False, "release": False,
                "brew": False, "apt": False, "mason": False,
                "brew_available": False, "apt_available": False})
        ui.stage["languages"]["latex"] = {"lsp": True, "formatter": True, "linter": True}
        ui.stage["features"]["git"] = not ui.base_config["features"]["git"]
        ui.stage["dependencies"]["overrides"]["chktex"] = "private"
        ui._fix_policies()
        self.assertNotIn("chktex", ui.stage["dependencies"]["overrides"])
        self.assertEqual(ui.stage["languages"]["latex"],
                         {"lsp": True, "formatter": True, "linter": True})
        self.assertNotEqual(ui.stage["features"]["git"], ui.base_config["features"]["git"])

    def test_refresh_reloads_dependencies_and_package_observations(self):
        search_path = patch.object(renorm_deps.Dependencies, "public_path",
                                   return_value=[self.app.ENTRY.parent])
        search_path.start()
        self.addCleanup(search_path.stop)
        apt = patch.object(renorm_deps.Dependencies, "apt_available", return_value=False)
        apt.start()
        self.addCleanup(apt.stop)
        ui = renorm_manager_ui.ManagerUI(self.app)
        deps = ui._deps()
        before = ui._inventory()
        self.assertFalse(before["by_name"]["typst"]["installed"])
        self.assertIs(ui._inventory(), before)

        path = self.app.RUNTIME_DATA / "tools/typst/typst"
        path.parent.mkdir(parents=True)
        path.write_text("#!/bin/sh\nprintf '%s\\n' 'typst 0.16.0 --root'\n")
        path.chmod(0o755)
        (self.app.RUNTIME_DATA / "dependencies.json").write_text(json.dumps({
            "schema": 3, "selected": {"typst": "tools/typst/typst"},
            "releases": {"typst": deps.releases["typst"]["sha256"]},
            "verified": {"typst": renorm_deps.signature(path)}}))
        new_records = dict(deps.records, brew={"typst": "0.16.0"})
        deps.receipt.write_text(json.dumps(new_records))
        with patch.object(renorm_deps.Dependencies, "verify"):
            renorm_deps.Dependencies(self.app).candidate_evidence("typst", path, probe=True)

        ui._refresh()
        self.assertIsNot(ui._deps(), deps)
        self.assertEqual(ui._deps().records["brew"], new_records["brew"])
        item = ui._inventory()["by_name"]["typst"]
        self.assertTrue(item["installed"], item)
        self.assertEqual(item["provider"], "private")
        self.assertEqual(item["source"], "private")
        self.assertEqual(item["version"], "typst 0.16.0 --root")

    def test_workspace_start_blocks_interrupted_package_before_zellij(self):
        from renorm_manage import Manager
        manager = Manager(self.app)
        journal = self.app.STATE / renorm_maintenance.PACKAGE_JOURNAL
        journal.write_text("{not valid json")
        with patch.object(self.app, "zellij",
                          side_effect=AssertionError("Zellij reached before recovery")), \
                patch("renorm_manage.sp.run",
                      side_effect=AssertionError("workspace process started before recovery")), \
                patch.object(manager, "panes",
                             side_effect=AssertionError("pane query reached before recovery")), \
                patch("renorm_manage.dependency_preflight",
                      side_effect=AssertionError("preflight reached before recovery")):
            with self.assertRaisesRegex(
                    RuntimeError, "interrupted package transaction.*unreadable"):
                manager.ensure_ui("renormterm-abcdef012345")
        self.assertEqual(journal.read_text(), "{not valid json")
        with patch.object(renorm_maintenance, "_recover_package_transaction",
                          side_effect=AssertionError("recovery inside workspace lock")):
            with self.assertRaisesRegex(RuntimeError, "interrupted package transaction"):
                with __import__("renorm_managed").workspace_start(self.app):
                    self.fail("workspace admitted with corrupt journal")

    def test_workspace_preflight_releases_lock_before_recovery(self):
        from contextlib import contextmanager
        from renorm_manage import Manager
        states = []

        @contextmanager
        def workspace_start(_app):
            states.append("enter")
            try:
                yield
            finally:
                states.append("exit")

        def preflight(_app, command="workspace", *, recover=True):
            self.assertEqual(command, "workspace")
            if recover:
                self.assertEqual(states[-1], "exit")
                raise RuntimeError("recovery")
            raise RuntimeError("missing")

        with patch("renorm_manage.renorm_managed.workspace_start", workspace_start), \
                patch("renorm_manage.dependency_preflight", preflight):
            with self.assertRaisesRegex(RuntimeError, "recovery"):
                Manager(self.app).ensure_ui("missing")

    def test_workspace_open_preflights_before_project_discovery(self):
        from renorm_manage import Manager
        calls = []
        manager = Manager(self.app)

        def preflight(_app, command="workspace", *, recover=True):
            calls.append("preflight")
            self.assertEqual(command, "workspace")

        with patch("renorm_manage.dependency_preflight", preflight), \
                patch.object(manager, "project_for",
                             side_effect=lambda *_a, **_k: calls.append("project") or "project"), \
                patch.object(manager, "origin", return_value=None), \
                patch.object(manager, "frontend", return_value=0), \
                patch.dict(os.environ, {"ZELLIJ": "", "TMUX": ""}, clear=False):
            self.assertEqual(manager.open(self.base / "project"), 0)
        self.assertEqual(calls, ["preflight", "project"])

        manager = Manager(self.app)
        with patch("renorm_manage.dependency_preflight",
                   side_effect=RuntimeError("blocked")), \
                patch.object(manager, "project_for") as project_for:
            with self.assertRaisesRegex(RuntimeError, "blocked"):
                manager.open(self.base / "project")
        project_for.assert_not_called()

    def test_startup_summary_runs_only_after_workspace_creation(self):
        from contextlib import contextmanager
        from renorm_manage import Manager
        editor = {"terminal_command": str(ROOT / "bin/renorm") + " _edit",
                  "pane_command": "nvim", "exited": False}
        state = {"panes": [editor], "summary": Mock()}

        @contextmanager
        def locked(_self, write=False):
            yield {"workspaces": {"project": {"path": str(self.base)}}}

        @contextmanager
        def workspace_start(_app):
            yield

        def zellij(*args, **_kwargs):
            if args[0] == "attach":
                return ["/bin/true"], {}
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        manager = Manager(self.app)
        with patch("renorm_manage.renorm_managed.workspace_start", workspace_start), \
                patch("renorm_manage.dependency_preflight", return_value={}), \
                patch.object(Manager, "locked", locked), \
                patch.object(Manager, "write_index"), \
                patch.object(Manager, "zellij", side_effect=zellij), \
                patch.object(self.app, "zellij", side_effect=zellij), \
                patch.object(Manager, "scoped", return_value=["/bin/true"]), \
                patch.object(Manager, "scope", return_value=set()), \
                patch.object(Manager, "panes", side_effect=lambda _name: state["panes"]), \
                patch.object(Manager, "print_startup_summary", state["summary"]), \
                patch("renorm_manage.sp.run",
                      return_value=SimpleNamespace(returncode=0, stdout="", stderr=b"")):
            manager.ensure_ui("project")
        self.assertEqual(state["summary"].call_count, 0)

        state["panes"] = []
        with patch("renorm_manage.renorm_managed.workspace_start", workspace_start), \
                patch("renorm_manage.dependency_preflight", return_value={}), \
                patch.object(Manager, "locked", locked), \
                patch.object(Manager, "write_index"), \
                patch.object(Manager, "zellij", side_effect=zellij), \
                patch.object(self.app, "zellij", side_effect=zellij), \
                patch.object(Manager, "scoped", return_value=["/bin/true"]), \
                patch.object(Manager, "scope", return_value=set()), \
                patch.object(Manager, "panes",
                             side_effect=[[], [editor]]), \
                patch.object(Manager, "print_startup_summary", state["summary"]), \
                patch("renorm_manage.sp.run",
                      return_value=SimpleNamespace(returncode=0, stdout="", stderr=b"")):
            manager.ensure_ui("project")
        state["summary"].assert_called_once()

    def test_feature_only_apply_does_not_provision_dependencies(self):
        config = renorm_config.load(self.app, self.catalog)
        config["features"]["document_preview"] = False
        renorm_config.save(self.app, config)
        staged = json.loads(json.dumps(config))
        staged["features"]["document_preview"] = True
        plan = renorm_manager.config_plan(self.app, staged)
        self.assertFalse(plan["blockers"])
        for name in ("pandoc", "termpdf", "typst"):
            self.assertNotIn(name, plan["paths"])
        self.assertNotIn("Plan pandoc", plan["output"])

    def test_feature_only_review_and_apply_ignore_an_unrelated_stale_binding(self):
        config = renorm_config.load(self.app, self.catalog)
        config["features"]["document_preview"] = False
        renorm_config.save(self.app, config)
        staged = json.loads(json.dumps(config))
        staged["features"]["document_preview"] = True
        runtime = self.app.RUNTIME_DATA
        runtime.mkdir(parents=True, exist_ok=True)
        (runtime / "dependencies.json").write_text(json.dumps({
            "schema": 3, "selected": {"nvim": "tools/nvim/nvim"},
            "verified": {}, "releases": {}}))
        wrapper = runtime / "commands/nvim"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(renorm_deps.command_script("nvim", "/stale/nvim"))
        wrapper.chmod(0o755)
        original = wrapper.read_text()
        current = {"application_owner": "checkout", "links": {}, "python": sys.executable}
        with patch.object(self.app, "manifest", return_value=current), \
                patch.object(renorm_deployment, "inspect", return_value={
                    "root": str(ROOT), "owner": "checkout", "artifact": None,
                    "artifact_id": None, "registered": False}), \
                patch.object(renorm_deployment, "check_install"), \
                patch.object(renorm_deployment, "revision_info", return_value={
                    "revision": "test", "version": "test", "summary": "test",
                    "dirty": False, "provenance": "checkout"}), \
                patch.object(renorm_maintenance, "activity",
                             side_effect=AssertionError("dependencies were replanned")), \
                patch.object(self.app, "editor_check"):
            plan = renorm_manager.config_plan(self.app, staged)
            self.assertFalse(plan["blockers"])
            self.assertNotIn("Plan nvim", plan["output"])
            plan["config"] = staged
            plan["base"] = renorm_manager.snapshot_digest(
                renorm_config.snapshot(self.app))
            self.assertEqual(renorm_manager.apply_config_plan(self.app, plan), 0)
        self.assertTrue(renorm_config.load(
            self.app, self.catalog)["features"]["document_preview"])
        self.assertEqual(wrapper.read_text(), original)

    def test_unused_shared_candidate_drift_requires_review(self):
        config = renorm_config.load(self.app, self.catalog)
        config["dependencies"]["overrides"].pop("gh", None)
        renorm_config.save(self.app, config)
        staged = json.loads(json.dumps(config))
        staged["dependencies"]["overrides"]["gh"] = "shared"
        shared = self.tool(self.app.ENTRY.parent / "gh", "gh 2.106.0")
        with patch.dict(os.environ, {"PATH": f"{self.app.ENTRY.parent}:/usr/bin:/bin"}):
            plan = renorm_manager.config_plan(self.app, staged)
            plan["config"] = staged
            plan["base"] = renorm_manager.snapshot_digest(renorm_config.snapshot(self.app))
            self.assertFalse(plan["blockers"])
            self.assertEqual(plan["providers"].get("gh"), "shared", plan)
            shared.write_text(shared.read_text() + "# drifted\n")
            shared.chmod(0o755)
            real = renorm_maintenance.install
            calls = []

            def tracked(app, options):
                calls.append(options.dry_run)
                return real(app, options)

            with patch.object(renorm_maintenance, "install", side_effect=tracked), \
                    self.assertRaises(renorm_manager.PlanChanged):
                renorm_manager.apply_config_plan(self.app, plan)
            self.assertEqual(calls, [True])

    def test_python_package_uses_applied_status_when_another_path_is_staged(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        applied = {"mode": "explicit", "path": sys.executable}
        ui.base_config["python"] = applied
        ui.stage["python"] = {"mode": "explicit", "path": "/staged/python"}
        report = {"effective": {"path": sys.executable, "compatible": True}}
        with patch.object(renorm_maintenance, "python_status", return_value=report) as status:
            item = ui._python_package_record()
        status.assert_called_once_with(self.app, ui.base_config)
        self.assertTrue(item["staged_python"])
        self.assertEqual(item["path"], sys.executable)
        self.assertTrue(item["installed"], item)

    def test_packages_show_staged_latex_tools_before_apply(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.base_config["languages"]["latex"] = {
            "lsp": False, "formatter": False, "linter": False}
        ui.stage["preset"] = "full"
        ui.stage["languages"]["latex"] = {"lsp": True, "formatter": True, "linter": True}
        ui.section = ("packages", "language-tools")
        records = {record["name"]: record for record in ui._filtered_packages()}
        for name in ("texlab", "tex-fmt", "chktex"):
            self.assertIn(name, records)
            self.assertTrue(records[name]["staged_required"])
        for name in ("texlab", "tex-fmt"):
            self.assertFalse(records[name]["installed"])
            self.assertFalse(records[name]["missing"])
            self.assertEqual(records[name]["status_label"], "Uninstalled")
        # ChkTeX reflects the real shared MacTeX installation when present.
        chktex = records["chktex"]
        self.assertTrue(any(label.startswith("LaTeX LINTER") for label in chktex["used_by"]))
        if chktex["installed"]:
            self.assertEqual(chktex["source"], "shared")
        else:
            self.assertEqual(chktex["status_label"], "Uninstalled")
        self.assertEqual(ui._config_diff()["components"],
                         [("LaTeX LSP", True), ("LaTeX FORMATTER", True),
                          ("LaTeX LINTER", True)])
        ui.section = ("packages", "optional")
        optional = {record["name"] for record in ui._filtered_packages()}
        self.assertNotIn("chktex", optional)

    def test_staged_inventory_keeps_previous_rows_while_checking(self):
        from renorm_manager_ui import ManagerUI, QueryPending
        ui = ManagerUI(self.app)
        ui.session = None
        ui._async_reads = True
        ui.section = ("packages", "all")
        ui.status = {"python": {"effective": {}, "candidates": []}}
        record = self.package_record()
        ui._inventory_cache = {"by_name": {"texlab": record}, "packages": [record]}
        ui._inventory_key = ("old-stage", "old-base")
        with patch.object(ui, "_read_query", side_effect=QueryPending):
            blocks = ui._package_blocks()
        self.assertIn("Checking package state…",
                      "\n".join(block.get("text", "") for block in blocks))
        self.assertTrue(any((block.get("payload") or {}).get("name") == "texlab"
                            for block in blocks))
        self.assertTrue(ui._page_pending)

    def test_packages_filter_by_category_status_and_search(self):
        from renorm_manager_ui import ManagerUI

        def record(name, label, category, status="not-installed", installed=False,
                   unused=False, text=""):
            return {"name": name, "label": label, "category": category,
                    "provider": "private", "provider_status": "compatible" if installed else "uninstalled",
                    "status": status, "status_label": status.replace("-", " ").title(),
                    "installed": installed, "unused": unused, "needs_attention": False,
                    "search_text": f"{name} {label} {text}".lower()}

        ui = ManagerUI(self.app)
        ui.session = None
        ui._package_records = lambda: [
            record("pandoc", "Pandoc", "optional", "unused", True, unused=True,
                   text="Document Preview"),
            record("pyright", "Pyright", "language-tools", "installed", installed=True,
                   text="Python Language Server"),
            record("feroxbuster", "Feroxbuster", "optional", "uninstalled"),
        ]
        ui.section = ("packages", "optional")
        self.assertEqual([item["name"] for item in ui._filtered_packages()],
                         ["pandoc", "feroxbuster"])
        ui.section = ("packages", "language-tools")
        self.assertEqual([item["name"] for item in ui._filtered_packages()], ["pyright"])
        ui.section = ("packages", "all")
        ui._package_search = "python server"
        self.assertEqual([item["name"] for item in ui._filtered_packages()], ["pyright"])
        ui._package_search = ""
        ui._package_status = "unused"
        self.assertEqual([item["name"] for item in ui._filtered_packages()], ["pandoc"])
        ui._package_status = "not-installed"
        self.assertEqual([item["name"] for item in ui._filtered_packages()], ["feroxbuster"])

    def test_duplicate_candidate_evidence_and_cache_invalidation(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        deps = renorm_deps.Dependencies(self.app)
        good = self.base / "shared/nvim"
        good.parent.mkdir(parents=True)
        good.write_text("#!/bin/sh\ncase \"$1\" in --version) echo 'NVIM v0.13.0';; *) exit 0;; esac\n")
        good.chmod(0o755)
        candidate = {"path": str(good), "source": "shared", "backend": "External",
                     "active": False, "ready": True, "version": "NVIM v0.13.0",
                     "error": ""}
        before = renorm_config.snapshot(self.app)
        result = renorm_validation.probe_candidate(deps, "nvim", good, recheck=True)
        self.assertTrue(result["ok"])
        self.assertEqual(renorm_config.snapshot(self.app), before)
        key = ui._duplicate_candidate_key(deps, "nvim", good)
        ui._duplicate_results[key] = result
        self.assertEqual(ui._duplicate_candidate_status(deps, "nvim", candidate)[0], "Compatible")

        # A changed executable invalidates both the session result and cache.
        good.write_text(good.read_text() + "# changed\n")
        self.assertIsNone(renorm_validation.cached_candidate(deps, "nvim", good))
        self.assertEqual(ui._duplicate_candidate_status(deps, "nvim", candidate)[0], "Not checked")

        bad = self.base / "shared/bad-nvim"
        bad.write_text("#!/bin/sh\ncase \"$1\" in --version) echo 'NVIM v0.13.0';; *) exit 1;; esac\n")
        bad.chmod(0o755)
        failed = renorm_validation.probe_candidate(deps, "nvim", bad, recheck=True)
        self.assertFalse(failed["ok"])
        ui._duplicate_results[ui._duplicate_candidate_key(deps, "nvim", bad)] = failed
        self.assertEqual(ui._duplicate_candidate_status(
            deps, "nvim", {"path": str(bad), "error": ""})[0], "Incompatible")

        unverified = {"path": str(self.base / "shared/unverified"), "unverified": True,
                      "error": "package entry is unverified"}
        self.assertEqual(ui._duplicate_candidate_status(
            deps, "nvim", unverified)[0], "Not checked")

    def test_duplicates_page_distinguishes_active_inactive_and_unverified(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        deps = renorm_deps.Dependencies(self.app)
        good = self.base / "shared/good"
        bad = self.base / "shared/bad"
        good.parent.mkdir(parents=True)
        for path, text in ((good, "good"), (bad, "bad")):
            path.write_text(text)
        candidates = [
            {"name": "nvim", "path": str(good), "source": "shared", "backend": "External",
             "active": True, "version": "NVIM v0.13.0", "ready": True, "error": ""},
            {"name": "nvim", "path": str(bad), "source": "shared", "backend": "External",
             "active": False, "version": "NVIM v0.13.0", "ready": True, "error": ""},
            {"name": "nvim", "path": str(self.base / "shared/missing"),
             "source": "private", "backend": "Mason", "active": False,
             "version": "unknown", "ready": False, "unverified": True,
             "error": "package entry is unverified"},
        ]
        ui._inventory = lambda: {"duplicates": [{"name": "nvim", "candidates": candidates}]}
        ui._duplicate_results[ui._duplicate_candidate_key(deps, "nvim", good)] = {
            "ok": True, "error": ""}
        ui._duplicate_results[ui._duplicate_candidate_key(deps, "nvim", bad)] = {
            "ok": False, "error": "behavioral check failed"}
        blocks = ui._maintenance_duplicates_blocks()
        rows = [row for row in blocks if row.get("type") == "table_row"]
        cells = [row["cells"] for row in rows]
        self.assertEqual(cells[0][0], "nvim")
        self.assertEqual(cells[1][0], "")
        self.assertEqual(cells[2][0], "")
        self.assertIsNotNone(rows[0].get("payload"))
        self.assertIsNone(rows[1].get("payload"))
        self.assertIsNone(rows[2].get("payload"))
        self.assertEqual(cells[0][3], "Active")
        self.assertEqual(cells[0][4], "Compatible")
        self.assertEqual(cells[1][3], "Inactive")
        self.assertEqual(cells[1][4], "Incompatible")
        self.assertEqual(ui._duplicate_candidate_status(
            deps, "nvim", candidates[1]),
            ("Incompatible", "behavioral check failed"))
        self.assertEqual(cells[2][4], "Not checked")

    def test_inventory_shows_incompatible_shared_nvim_with_active_private(self):
        from renorm_manager_ui import ManagerUI
        config = self.catalog.default_config()
        config["dependencies"]["overrides"]["nvim"] = "private"
        renorm_config.save(self.app, config)
        runtime = self.app.RUNTIME_DATA
        runtime.mkdir(parents=True, exist_ok=True)
        deps = renorm_deps.Dependencies(self.app)
        private = runtime / "tools/nvim" / deps.release_entry("nvim")
        private.parent.mkdir(parents=True)
        private.write_text("#!/bin/sh\nprintf '%s\\n' 'NVIM v0.13.0'\n")
        private.chmod(0o755)
        shared = self.app.ENTRY.parent / "nvim"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text("#!/bin/sh\nprintf '%s\\n' 'NVIM v0.11.6'\n")
        shared.chmod(0o755)
        (runtime / "dependencies.json").write_text(json.dumps({
            "schema": 3,
            "selected": {"nvim": str(private.relative_to(runtime))},
            "verified": {"nvim": renorm_deps.signature(private)},
            "releases": {"nvim": deps.releases["nvim"]["sha256"]},
        }))
        deps.ensure_command("nvim", private)
        deps.candidate_evidence("nvim", private, probe=True)
        deps.candidate_evidence("nvim", shared, probe=True)
        ui = ManagerUI(self.app)
        ui.session = None
        record = ui._inventory()["by_name"]["nvim"]
        candidates = {Path(item["path"]): item for item in record["candidates"]}
        self.assertTrue(candidates[private]["active"])
        self.assertTrue(candidates[private]["ready"])
        self.assertFalse(candidates[shared]["active"])
        self.assertFalse(candidates[shared]["ready"])
        self.assertIn("requires >= 0.13.0", candidates[shared]["error"])
        self.assertTrue(record["installed"])
        self.assertFalse(record["damaged"])
        self.assertEqual(record["status_label"], "Compatible")

        ui._open_detail({"kind": "package", "name": "nvim"})
        detail = "\n".join(block.get("text", "")
                           for block in ui._detail_blocks())
        self.assertIn("Installed Providers", detail)
        self.assertIn("0.13.0", detail)
        self.assertIn("0.11.6", detail)
        self.assertIn("Incompatible", detail)

        action = next(block for block in ui._detail_blocks()
                      if block.get("label") == "Validate providers")
        ui._run_action(action["payload"])
        deadline = time.monotonic() + 15
        while ui._duplicate_pending and time.monotonic() < deadline:
            ui._drain_duplicate_events()
            ui._schedule_duplicate_validation()
            time.sleep(.05)
        ui._drain_duplicate_events()
        self.assertFalse(ui._duplicate_pending)
        self.assertIn("Candidate validation finished", ui.notice)
        self.assertGreaterEqual(len(ui._duplicate_results), 2)

        ui.section = ("maintenance", "duplicates")
        blocks = ui._maintenance_duplicates_blocks()
        cells = [row["cells"] for row in blocks if row.get("type") == "table_row"]
        self.assertTrue(any(row[3] == "Inactive" and row[4] == "Incompatible"
                            for row in cells))

    def test_inventory_shows_incompatible_shared_mason_candidate(self):
        from renorm_manager_ui import ManagerUI
        config = self.catalog.default_config()
        config["preset"] = "custom"
        for values in config["languages"].values():
            for role in values:
                values[role] = False
        config["languages"]["c"]["lsp"] = True
        renorm_config.save(self.app, config)
        runtime = self.app.RUNTIME_DATA
        package = runtime / "mason/packages/clangd"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/clangd/clangd@23.1.0"}}))
        private = package / "clangd"
        private.write_text("#!/bin/sh\nprintf '%s\\n' 'clangd version 23.1.0'\n")
        private.chmod(0o755)
        link = runtime / "mason/bin/clangd"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to("../packages/clangd/clangd")
        deps = renorm_deps.Dependencies(self.app)
        deps.sync_mason_records(["clangd"], before={})
        (runtime / "mason-selected.txt").write_text("clangd\n")
        (runtime / "dependencies.json").write_text(json.dumps({
            "schema": 3, "selected": {"clangd": "mason/bin/clangd"},
            "verified": {}, "releases": {}}))
        (runtime / "commands").mkdir(parents=True, exist_ok=True)
        (runtime / "commands/clangd").write_text(
            renorm_deps.command_script("clangd", "mason/bin/clangd"))
        (runtime / "commands/clangd").chmod(0o755)
        shared = self.app.ENTRY.parent / "clangd"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text("#!/bin/sh\nprintf '%s\\n' 'clangd version 20.0.0'\n")
        shared.chmod(0o755)

        deps.candidate_evidence("clangd", link, probe=True)
        deps.candidate_evidence("clangd", shared, probe=True)
        ui = ManagerUI(self.app)
        ui.session = None
        record = ui._inventory()["by_name"]["clangd"]
        self.assertTrue(any(item["source"] == "private" and item["active"]
                            and item["ready"] for item in record["candidates"]), record)
        shared_candidate = next(item for item in record["candidates"]
                                if Path(item["path"]) == shared)
        self.assertFalse(shared_candidate["active"])
        self.assertFalse(shared_candidate["ready"])
        self.assertIn("incompatible", shared_candidate["error"].lower())
        self.assertTrue(record["installed"])
        self.assertFalse(record["damaged"])

    def test_dependency_preflight_reports_noninteractive_failure(self):
        import renorm_manage
        with patch.object(self.app, "startup_validation",
                          side_effect=RuntimeError("nvim is unavailable")), \
                patch.object(sys.stdin, "isatty", return_value=False), \
                patch.object(sys.stdout, "isatty", return_value=False):
            with self.assertRaisesRegex(
                    RuntimeError, "Workspace dependencies are unavailable: nvim is unavailable"):
                renorm_manage.dependency_preflight(self.app)

    def test_policy_options_follow_unified_backend_capabilities(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        self.assertIn("shared", ui._policy_options("tmux"))
        self.assertNotIn("private", ui._policy_options("tmux"))
        zellij = ui._policy_options("zellij")
        self.assertIn("private", zellij)
        self.assertIn("shared", zellij)
        self.assertIn("private", ui._policy_options("pyright"))
        self.assertIn("shared", ui._policy_options("pyright"))

    def test_timed_out_query_blocks_another_worker_until_it_finishes(self):
        from renorm_manager_ui import ManagerUI, QueryPending
        ui = ManagerUI(self.app)
        ui.session = None
        pending = Future()
        ui._render_read = True
        ui._query = (ui._query_generation, "probe", pending)
        ui._query_started = time.monotonic() - (ui.QUERY_TIMEOUT + 1)
        with self.assertRaisesRegex(RuntimeError, "operation timed out"):
            ui._read_query("probe", lambda: 1)
        self.assertIs(ui._abandoned_query, pending)
        with self.assertRaises(QueryPending):
            ui._read_query("next", lambda: 2)
        pending.set_result(1)
        self.assertIsNone(ui._abandoned_query)

    def test_manager_query_timeout_is_bounded_and_recoverable(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        future = Future()
        ui._render_read = True
        ui._query = (ui._query_generation, "probe", future)
        ui._query_started = time.monotonic() - (ui.QUERY_TIMEOUT + 1)
        with self.assertRaisesRegex(RuntimeError, "operation timed out"):
            ui._read_query("probe", lambda: 1)
        self.assertIsNone(ui._query)
        self.assertGreater(ui._query_after, time.monotonic())

    def test_query_timeout_fires_on_input_timeout_without_keys(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        pending = Future()
        ui._draw = lambda *args, **kwargs: None
        ui._screen = FakeScreen()
        ui._mouse_input = ScriptedMouse([-1, "stop"])
        ui._query = (ui._query_generation, "probe", pending)
        ui._query_started = time.monotonic() - (ui.QUERY_TIMEOUT + 1)
        with self.assertRaises(SystemExit):
            ui._event_loop(ui._screen)
        self.assertIsNone(ui._query)
        self.assertIs(ui._abandoned_query, pending)
        self.assertEqual(ui._query_timeout_key, "probe")
        self.assertIn("timed out", ui.notice)
        self.assertEqual(ui._mouse_input.timeouts[0], 50)

    def test_abandoned_query_wakes_the_loop_once_then_allows_one_worker(self):
        from renorm_manager_ui import ManagerUI, QueryPending
        ui = ManagerUI(self.app)
        ui.session = None
        ui._draw = lambda *args, **kwargs: None
        ui._screen = FakeScreen()
        pending = Future()
        ui._abandoned_query = pending
        pending.add_done_callback(ui._query_finished)
        ui._query_timeout_key = "probe"

        class Mouse(ScriptedMouse):
            def read(self, timeout=-1):
                self.timeouts.append(timeout)
                if len(self.timeouts) == 1:
                    pending.set_result("late")
                    return -1
                raise SystemExit

        ui._mouse_input = Mouse([])
        with self.assertRaises(SystemExit):
            ui._event_loop(ui._screen)
        self.assertIsNone(ui._abandoned_query)
        self.assertFalse(ui._query_wake)
        self.assertIsNone(ui._query)
        self.assertEqual(ui._mouse_input.timeouts[0], 50)

        ui._render_read = True
        with self.assertRaises(QueryPending):
            ui._read_query("other", lambda: "fresh")
        self.assertIsNotNone(ui._query)
        self.assertEqual(len(ui._query), 3)

    def test_draw_does_not_reset_duplicate_validation_state(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.styles = {name: 0 for name in (
            "body", "title", "hint", "error", "border", "selected",
            "selected_warning", "warning", "success", "selected_title")}
        ui._screen = FakeScreen()
        results = {"candidate": {"ok": True, "error": ""}}
        ui._duplicate_results = dict(results)
        ui._duplicate_pending = True
        ui._duplicate_request = 7
        ui._draw("Loading…")
        self.assertEqual(ui._duplicate_results, results)
        self.assertTrue(ui._duplicate_pending)
        self.assertEqual(ui._duplicate_request, 7)

    def _duplicate_candidates(self, names):
        folder = self.base / "shared"
        folder.mkdir(parents=True, exist_ok=True)
        candidates = []
        for name in names:
            path = folder / name
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
            candidates.append((name, str(path)))
        return candidates

    @staticmethod
    def _manager_threads():
        return [thread for thread in threading.enumerate()
                if thread.name == "manager-query"]

    def _wait_duplicate_worker(self, ui, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if ui._query and ui._query[2].done():
                ui._drain_duplicate_events()
                return
            if ui._query is None and not ui._duplicate_pending:
                # Cancellation releases the query slot while the current probe
                # finishes in the background.
                self._wait_manager_threads(timeout=max(0.1, deadline - time.monotonic()))
                return
            time.sleep(0.01)
        self.fail("duplicate validation worker did not finish")

    def _wait_manager_threads(self, timeout=2):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self._manager_threads():
                return
            time.sleep(0.01)
        self.fail("duplicate validation worker thread leaked")

    def test_duplicate_validation_checks_every_candidate_and_rechecks_on_retry(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        candidates = self._duplicate_candidates(["nvim", "rg", "tmux", "fd", "typst"])
        ui._inventory = lambda: {"duplicates": [
            {"name": name, "candidates": [{
                "path": path, "source": "shared", "backend": "External",
                "active": False, "version": "v", "error": ""}]}
            for name, path in candidates]}
        calls = []

        def probe(deps, name, path, *, recheck=False):
            calls.append((name, str(path)))
            time.sleep(0.08)
            return {"ok": True, "version": "v", "error": "", "cached": False}

        with patch.object(renorm_validation, "probe_candidate", side_effect=probe):
            blocks = ui._maintenance_duplicates_blocks()
            action = next(block for block in blocks
                          if block.get("label") == "Validate candidates")
            ui._run_action(action["payload"])
            self.assertTrue(ui._duplicate_pending)
            self.assertEqual(len(ui._duplicate_candidates), 5)
            ui._render_read = True
            for _ in range(3):
                blocks = ui._maintenance_duplicates_blocks()
                self.assertTrue(ui._duplicate_pending)
                self.assertTrue(any(block.get("label") == "Cancel validation"
                                    for block in blocks))
            self._wait_duplicate_worker(ui)
            blocks = ui._maintenance_duplicates_blocks()
            self.assertFalse(ui._duplicate_pending)
            cells = [row["cells"] for row in blocks if row.get("type") == "table_row"]
            self.assertEqual([cell[4] for cell in cells], ["Compatible"] * 5)
            self.assertEqual(len(calls), 5)
            self.assertEqual({name for name, _path in calls},
                             {"nvim", "rg", "tmux", "fd", "typst"})

            blocks = ui._maintenance_duplicates_blocks()
            action = next(block for block in blocks
                          if block.get("label") == "Validate candidates")
            ui._run_action(action["payload"])
            self.assertEqual(ui._duplicate_results, {})
            self.assertEqual(len(ui._duplicate_candidates), 5)
            ui._maintenance_duplicates_blocks()
            self._wait_duplicate_worker(ui)
            ui._maintenance_duplicates_blocks()
            self.assertEqual(len(calls), 10)
        self._wait_manager_threads()

    def test_validate_all_checks_supported_inventory_and_refreshes(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        paths = [self.base / "shared/nvim", self.base / "private/nvim"]
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
        missing = self.base / "shared/missing"
        retired = self.base / "shared/retired"
        retired.parent.mkdir(parents=True, exist_ok=True)
        retired.write_text("#!/bin/sh\nexit 0\n")
        retired.chmod(0o755)
        ui._inventory = lambda: {"packages": [
            {"name": "nvim", "supported": True,
             "candidates": [{"path": str(paths[0])}, {"path": str(paths[1])}]},
            {"name": "cc", "supported": True,
             "candidates": [{"path": str(missing)}]},
            {"name": "retired", "supported": False,
             "candidates": [{"path": str(retired)}]},
            {"name": "curl", "supported": True, "candidates": []},
        ]}
        ui._inventory_cache = object()
        ui.status = object()
        ui._rows_cache["stale"] = object()
        calls = []

        def probe(deps, name, path, *, recheck=False):
            calls.append((name, str(path), recheck))
            return {"ok": True, "version": "v", "error": "", "cached": False}

        with patch.object(renorm_validation, "probe_candidate", side_effect=probe):
            blocks = ui._maintenance_diagnostics_blocks()
            labels = [block.get("label") for block in blocks]
            texts = " ".join(block.get("text", "") for block in blocks)
            self.assertIn("Validate Runtime", labels)
            self.assertIn("Validate All Installations", labels)
            self.assertIn(ManagerUI.VALIDATE_RUNTIME, texts)
            self.assertIn(ManagerUI.VALIDATE_ALL, texts)
            action = next(block for block in blocks
                          if block.get("label") == "Validate All Installations")
            ui._run_action(action["payload"])
            self.assertTrue(ui._duplicate_pending)
            self.assertEqual(ui._duplicate_kind, "all")
            self.assertEqual(ui._duplicate_candidates,
                             [("nvim", str(paths[0])), ("nvim", str(paths[1])),
                              ("cc", str(missing))])
            self.assertEqual(ui._duplicate_results, {})
            self.assertIsNone(ui._inventory_cache)
            self.assertIsNone(ui.status)
            self.assertEqual(ui._rows_cache, {})
            progress = " ".join(block.get("text", "")
                                for block in ui._maintenance_diagnostics_blocks())
            labels = [block.get("label")
                      for block in ui._maintenance_diagnostics_blocks()]
            self.assertIn("Validating 0/3 installations", progress)
            self.assertIn("Cancel validation", labels)
            self._wait_duplicate_worker(ui)
            ui._maintenance_diagnostics_blocks()
        self.assertFalse(ui._duplicate_pending)
        self.assertEqual([(name, path) for name, path, _ in calls],
                         [("nvim", str(paths[0])), ("nvim", str(paths[1]))])
        self.assertTrue(all(recheck for _name, _path, recheck in calls))
        self.assertEqual(len(ui._duplicate_results), 3)
        missing_key = ui._duplicate_candidate_key(ui._deps(), "cc", str(missing))
        self.assertIn("missing or not executable",
                      ui._duplicate_results[missing_key]["error"])
        self.assertNotIn(("retired", str(retired)),
                         [(name, path) for name, path, _ in calls])
        self.assertIn("Candidate validation finished: 3/3 checked", ui.notice)
        self._wait_manager_threads()

    def test_validate_all_empty_inventory_and_busy_request(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        available = self.base / "shared/tool"
        available.parent.mkdir(parents=True, exist_ok=True)
        available.write_text("#!/bin/sh\nexit 0\n")
        available.chmod(0o755)
        ui._inventory = lambda: {"packages": [
            {"name": "nvim", "supported": True, "candidates": []},
            {"name": "retired", "supported": False,
             "candidates": [{"path": str(available)}]},
        ]}
        calls = []

        def probe(*_args, **_kwargs):
            calls.append(True)
            return {"ok": True, "version": "v", "error": "", "cached": False}

        with patch.object(renorm_validation, "probe_candidate", side_effect=probe):
            ui._run_action({"action": "maintenance-action", "sub": "validate-all"})
            self.assertFalse(ui._duplicate_pending)
            self.assertEqual(ui.notice, "No candidate installations to validate")
            self.assertEqual(ui._duplicate_results, {})
            self.assertEqual(calls, [])

            ui._duplicate_pending = True
            ui._duplicate_kind = "package"
            ui._duplicate_candidates = [("nvim", str(available))]
            request = ui._duplicate_request
            blocks = ui._maintenance_diagnostics_blocks()
            text = " ".join(block.get("text", "") for block in blocks)
            labels = [block.get("label") for block in blocks]
            self.assertIn("Another candidate validation is running…", text)
            self.assertIn("Cancel validation", labels)
            self.assertFalse("Validate All Installations" in labels)
            ui._run_action({"action": "maintenance-action", "sub": "validate-all"})
            self.assertEqual(ui._duplicate_request, request)
            self.assertIn("already running", ui.notice)
            self.assertEqual(calls, [])

    def test_validate_all_waits_for_pending_inventory(self):
        from renorm_manager_ui import ManagerUI, QueryPending
        ui = ManagerUI(self.app)
        ui.session = None
        path = self.base / "shared/nvim"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
        inventory = {"packages": [{"name": "nvim", "supported": True,
                                   "candidates": [{"path": str(path)}]}]}
        reads = [QueryPending(), inventory]

        def read_inventory():
            item = reads.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        with patch.object(ui, "_inventory", side_effect=read_inventory), \
                patch.object(renorm_validation, "probe_candidate",
                             return_value={"ok": True, "version": "v",
                                           "error": "", "cached": False}):
            ui._run_action({"action": "maintenance-action", "sub": "validate-all"})
            self.assertTrue(ui._validate_all_requested)
            self.assertFalse(ui._duplicate_pending)
            self.assertIn("Loading package inventory", ui.notice)
            ui._maintenance_diagnostics_blocks()
            self.assertFalse(ui._validate_all_requested)
            self.assertTrue(ui._duplicate_pending)
            self.assertEqual(ui._duplicate_kind, "all")
            self.assertEqual(ui._duplicate_candidates, [("nvim", str(path))])
            self._wait_duplicate_worker(ui)
            ui._maintenance_diagnostics_blocks()
        self.assertFalse(ui._duplicate_pending)
        self._wait_manager_threads()

    def test_candidate_validation_entry_points_refuse_while_busy(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        path = self.base / "shared/nvim"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
        ui._duplicate_pending = True
        ui._duplicate_kind = "package"
        ui._duplicate_candidates = [("nvim", str(path))]
        request = ui._duplicate_request
        with patch.object(renorm_validation, "probe_candidate",
                          side_effect=AssertionError("another validation started")):
            ui._maintenance_action("duplicates-validate")
            self.assertTrue(ui._duplicate_pending)
            self.assertEqual(ui._duplicate_request, request)
            self.assertEqual(ui._duplicate_candidates, [("nvim", str(path))])
            self.assertIn("already running", ui.notice)

            ui._validate_package_providers("nvim")
            self.assertTrue(ui._duplicate_pending)
            self.assertEqual(ui._duplicate_request, request)
            self.assertEqual(ui._duplicate_candidates, [("nvim", str(path))])
            self.assertIn("already running", ui.notice)

            ui._run_action({"action": "maintenance-action", "sub": "validate-all"})
            self.assertTrue(ui._duplicate_pending)
            self.assertEqual(ui._duplicate_request, request)
            self.assertEqual(ui._duplicate_candidates, [("nvim", str(path))])
            self.assertIn("already running", ui.notice)

    def test_validate_all_retry_clears_canceled_results(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        paths = [self.base / "shared/one", self.base / "shared/two"]
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
        ui._inventory = lambda: {"packages": [{
            "name": "nvim", "supported": True,
            "candidates": [{"path": str(path)} for path in paths]}]}
        started = threading.Event()
        release = threading.Event()
        calls = []

        def slow_probe(deps, name, path, *, recheck=False):
            calls.append((name, str(path)))
            started.set()
            release.wait(30)
            return {"ok": True, "version": "v", "error": "", "cached": False}

        with patch.object(renorm_validation, "probe_candidate", side_effect=slow_probe):
            ui._run_action({"action": "maintenance-action", "sub": "validate-all"})
            self.assertTrue(started.wait(5))
            first_request = ui._duplicate_request
            ui._maintenance_action("duplicates-cancel")
            self.assertFalse(ui._duplicate_pending)
            self.assertIsNone(ui._query)
            release.set()
            self._wait_manager_threads()
            ui._drain_duplicate_events()
            self.assertFalse(ui._duplicate_pending)
            self.assertEqual(ui._duplicate_results, {})

            started.clear()
            release.clear()
            ui._run_action({"action": "maintenance-action", "sub": "validate-all"})
            self.assertGreater(ui._duplicate_request, first_request)
            self.assertEqual(ui._duplicate_results, {})
            self.assertTrue(started.wait(5))
            release.set()
            self._wait_duplicate_worker(ui)
            ui._maintenance_diagnostics_blocks()
        self.assertFalse(ui._duplicate_pending)
        self.assertEqual(len(ui._duplicate_results), 2)
        self.assertEqual(len(calls), 3)
        self._wait_manager_threads()

    def test_package_details_validate_providers_starts_and_reaches_a_result(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        path = self.base / "shared/nvim"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
        candidate = {"path": str(path), "source": "shared", "backend": "External",
                     "active": True, "version": "NVIM v0.13.0", "error": ""}
        record = self.package_record(
            name="nvim", label="Neovim", installed=True, compatible=True,
            evidence=True, source="shared", backend="External",
            ownership="user", path=str(path), version="NVIM v0.13.0",
            status="installed", status_label="Installed", candidates=[candidate])
        ui._inventory = lambda: {"by_name": {"nvim": record},
                                 "packages": [record], "duplicates": []}
        ui.detail = {"kind": "package", "name": "nvim"}
        blocks = ui._detail_blocks()
        action = next(block for block in blocks
                      if block.get("label") == "Validate providers")
        started = threading.Event()
        calls = []

        def probe(deps, name, candidate_path, *, recheck=False):
            calls.append((name, str(candidate_path)))
            started.set()
            return {"ok": True, "version": "NVIM v0.13.0", "error": "",
                    "cached": False}

        with patch.object(renorm_validation, "probe_candidate", side_effect=probe):
            ui._run_action(action["payload"])
            self.assertTrue(ui._duplicate_pending)
            self.assertIsNotNone(ui._query)
            self.assertEqual(ui._query[1][0], "duplicates-validation")
            self.assertTrue(started.wait(5))
            self._wait_duplicate_worker(ui)
            ui._drain_duplicate_events()

            self.assertFalse(ui._duplicate_pending)
            self.assertIn("Candidate validation finished", ui.notice)
            blocks = ui._detail_blocks()
            rendered = "\n".join(block.get("text", "") for block in blocks)
            self.assertNotIn("Validating", rendered)
            self.assertIn("Compatible", rendered)

            action = next(block for block in blocks
                          if block.get("label") == "Validate providers")
            ui._run_action(action["payload"])
            self.assertIsNotNone(ui._query)
            self._wait_duplicate_worker(ui)
            ui._drain_duplicate_events()

        self.assertFalse(ui._duplicate_pending)
        self.assertEqual(calls, [("nvim", str(path)), ("nvim", str(path))])
        self._wait_manager_threads()

    def test_package_details_validation_failure_and_cancel_clear_pending(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        paths = [self.base / "shared/first", self.base / "shared/second"]
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
        candidates = [{"path": str(path), "source": "shared", "backend": "External",
                       "active": index == 0, "version": "v", "error": ""}
                      for index, path in enumerate(paths)]
        record = self.package_record(
            name="tool", label="Tool", installed=True, compatible=False,
            evidence=True, source="shared", backend="External", ownership="user",
            path=str(paths[0]), version="v", status="installed",
            status_label="Installed", candidates=candidates)
        ui._inventory = lambda: {"by_name": {"tool": record},
                                 "packages": [record], "duplicates": []}
        ui.detail = {"kind": "package", "name": "tool"}

        def failed_probe(deps, name, path, *, recheck=False):
            if str(path) == str(paths[0]):
                raise subprocess.TimeoutExpired("probe", 1)
            return {"ok": True, "version": "v", "error": "", "cached": False}

        with patch.object(renorm_validation, "probe_candidate", side_effect=failed_probe):
            blocks = ui._detail_blocks()
            action = next(block for block in blocks
                          if block.get("label") == "Validate providers")
            ui._run_action(action["payload"])
            self._wait_duplicate_worker(ui)
            ui._drain_duplicate_events()
        self.assertFalse(ui._duplicate_pending)
        rendered = "\n".join(block.get("text", "") for block in ui._detail_blocks())
        self.assertIn("Incompatible", rendered)
        self.assertIn("Candidate validation finished: 2/2 checked", ui.notice)

        started = threading.Event()
        release = threading.Event()

        def slow_probe(deps, name, path, *, recheck=False):
            started.set()
            release.wait(30)
            return {"ok": True, "version": "v", "error": "", "cached": False}

        with patch.object(renorm_validation, "probe_candidate", side_effect=slow_probe):
            action = next(block for block in ui._detail_blocks()
                          if block.get("label") == "Validate providers")
            ui._run_action(action["payload"])
            self.assertTrue(started.wait(5))
            ui._maintenance_action("duplicates-cancel")
            self.assertFalse(ui._duplicate_pending)
            self.assertIsNone(ui._query)
            release.set()
            self._wait_manager_threads()
            ui._drain_duplicate_events()
            self.assertFalse(ui._duplicate_pending)
            self.assertIsNone(ui._query)

    def test_duplicate_validation_continues_after_a_failed_candidate(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        candidates = self._duplicate_candidates(["nvim", "rg", "tmux", "fd"])
        ui._inventory = lambda: {"duplicates": [
            {"name": name, "candidates": [{
                "path": path, "source": "shared", "backend": "External",
                "active": False, "version": "v", "error": ""}]}
            for name, path in candidates]}
        calls = []

        def probe(deps, name, path, *, recheck=False):
            calls.append(name)
            if name == "rg":
                raise RuntimeError("behavior probe failed")
            return {"ok": True, "version": "v", "error": "", "cached": False}

        with patch.object(renorm_validation, "probe_candidate", side_effect=probe):
            ui._maintenance_action("duplicates-validate")
            ui._render_read = True
            ui._maintenance_duplicates_blocks()
            self._wait_duplicate_worker(ui)
            blocks = ui._maintenance_duplicates_blocks()
        self.assertEqual(calls, ["nvim", "rg", "tmux", "fd"])
        cells = [row["cells"] for row in blocks if row.get("type") == "table_row"]
        self.assertEqual([cell[4] for cell in cells],
                         ["Compatible", "Incompatible", "Compatible", "Compatible"])

    def test_duplicate_validation_ignores_the_page_deadline(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        candidates = self._duplicate_candidates(["nvim"])
        ui._inventory = lambda: {"duplicates": [
            {"name": "nvim", "candidates": [{
                "path": candidates[0][1], "source": "shared", "backend": "External",
                "active": False, "version": "v", "error": ""}]}]}

        def slow_probe(deps, name, path, *, recheck=False):
            time.sleep(0.1)
            return {"ok": True, "version": "v", "error": "", "cached": False}

        with patch.object(renorm_validation, "probe_candidate", side_effect=slow_probe):
            ui._maintenance_action("duplicates-validate")
            ui._render_read = True
            ui._maintenance_duplicates_blocks()
            ui.QUERY_TIMEOUT = 0.01
            ui._query_started = time.monotonic() - 1
            self.assertIsNone(ui._query_deadline(("duplicates-validation", 1)))
            self.assertFalse(ui._query_expired())
            self._wait_duplicate_worker(ui)
            blocks = ui._maintenance_duplicates_blocks()
        cells = [row["cells"] for row in blocks if row.get("type") == "table_row"]
        self.assertEqual(cells[0][4], "Compatible")

    def test_duplicate_completion_survives_a_cached_progress_page(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("maintenance", "duplicates")
        ui._async_reads = True
        ui.styles = {name: 0 for name in (
            "body", "title", "hint", "error", "border", "selected",
            "selected_warning", "warning", "success", "selected_title")}
        screen = FakeScreen()
        ui._screen = screen
        candidates = self._duplicate_candidates(["nvim", "rg"])
        ui._inventory = lambda: {"duplicates": [
            {"name": name, "candidates": [{
                "path": path, "source": "shared", "backend": "External",
                "active": False, "version": "v", "error": ""}]}
            for name, path in candidates]}
        second_started = threading.Event()
        release = threading.Event()
        calls = []

        def probe(deps, name, path, *, recheck=False):
            calls.append(name)
            if name == "rg":
                second_started.set()
                release.wait(5)
            return {"ok": True, "version": "v", "error": "", "cached": False}

        with patch.object(renorm_validation, "probe_candidate", side_effect=probe):
            ui._maintenance_action("duplicates-validate")
            ui._section_rows()
            self.assertTrue(second_started.wait(5))
            deadline = time.monotonic() + 2
            while len(ui._duplicate_results) < 1 and time.monotonic() < deadline:
                ui._drain_duplicate_events()
                time.sleep(0.01)
            self.assertEqual(len(ui._duplicate_results), 1)
            blocks = ui._section_rows()
            self.assertTrue(any(block.get("type") == "status"
                                and "Validating" in block.get("text", "")
                                for block in blocks))
            release.set()
            deadline = time.monotonic() + 5
            while not ui._query[2].done() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ui._query[2].done())
            ui._paint(screen)
            self.assertIsNone(ui._query)
            self.assertTrue(ui._query_wake)
            self.assertTrue(ui._duplicate_pending)
            self.assertTrue(ui._drain_duplicate_events())
        self.assertFalse(ui._duplicate_pending)
        self.assertFalse(any(key[:2] == ("maintenance", "duplicates")
                             for key in ui._rows_cache))
        rows = [block for block in ui._section_rows()
                if block.get("type") == "table_row"]
        self.assertEqual([row["cells"][4] for row in rows],
                         ["Compatible", "Compatible"])
        self.assertEqual(calls, ["nvim", "rg"])
        self._wait_manager_threads()

    def test_duplicate_completion_is_consumed_while_viewing_another_page(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("maintenance", "diagnostics")
        candidates = self._duplicate_candidates(["nvim"])
        ui._inventory = lambda: {"duplicates": [
            {"name": "nvim", "candidates": [{
                "path": candidates[0][1], "source": "shared", "backend": "External",
                "active": False, "version": "v", "error": ""}]}]}
        release = threading.Event()
        calls = []

        def probe(deps, name, path, *, recheck=False):
            calls.append(name)
            # Do not cap this wait: under parallel test load the worker can be
            # scheduled late, which made the old 5s cap a timing-sensitive test.
            release.wait(30)
            return {"ok": True, "version": "v", "error": "", "cached": False}

        class WaitMouse:
            def read(self, timeout=-1):
                if not ui._duplicate_pending:
                    raise SystemExit
                return -1

        with patch.object(renorm_validation, "probe_candidate", side_effect=probe):
            ui._maintenance_action("duplicates-validate")
            ui._render_read = True
            ui._maintenance_duplicates_blocks()
            ui._draw = lambda *args, **kwargs: None
            ui._screen = FakeScreen()
            ui._mouse_input = WaitMouse()
            release.set()
            with self.assertRaises(SystemExit):
                ui._event_loop(ui._screen)
        self.assertFalse(ui._duplicate_pending)
        self.assertEqual(len(ui._duplicate_results), 1)
        ui._render_read = True
        blocks = ui._maintenance_duplicates_blocks()
        self.assertFalse(any("Validating" in block.get("text", "")
                             for block in blocks if block.get("type") == "status"))
        rows = [block for block in blocks if block.get("type") == "table_row"]
        self.assertEqual(rows[0]["cells"][4], "Compatible")
        self.assertIsNone(ui._query)
        self.assertEqual(calls, ["nvim"])
        self._wait_manager_threads()

    def test_refresh_and_recheck_keep_a_running_duplicate_worker(self):
        from renorm_manager_ui import ManagerUI, QueryPending
        ui = ManagerUI(self.app)
        ui.session = None
        candidates = self._duplicate_candidates(["nvim"])
        ui._inventory = lambda: {"duplicates": [
            {"name": "nvim", "candidates": [{
                "path": candidates[0][1], "source": "shared", "backend": "External",
                "active": False, "version": "v", "error": ""}]}]}
        release = threading.Event()
        calls = []

        def probe(deps, name, path, *, recheck=False):
            calls.append(name)
            # Do not cap this wait: under parallel test load the worker can be
            # scheduled late, which made the old 5s cap a timing-sensitive test.
            release.wait(30)
            return {"ok": True, "version": "v", "error": "", "cached": False}

        with patch.object(renorm_validation, "probe_candidate", side_effect=probe):
            ui._maintenance_action("duplicates-validate")
            ui._render_read = True
            ui._maintenance_duplicates_blocks()
            query = ui._query
            self.assertIsNotNone(query)
            with patch.object(ui, "_validate_context", return_value={}):
                ui._recheck_validation()
            self.assertIs(ui._query, query)
            ui._refresh()
            self.assertIs(ui._query, query)
            ui.section = ("maintenance", "diagnostics")
            self.assertIs(ui._query, query)
            with self.assertRaises(QueryPending):
                ui._read_query("other", lambda: 1)
            self.assertIs(ui._query, query)
            release.set()
            self._wait_duplicate_worker(ui)
        self.assertFalse(ui._duplicate_pending)
        self.assertEqual(calls, ["nvim"])
        self._wait_manager_threads()

    def test_duplicate_validation_cancel_ignores_late_results(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        candidates = self._duplicate_candidates(["nvim", "rg", "tmux"])
        ui._inventory = lambda: {"duplicates": [
            {"name": name, "candidates": [{
                "path": path, "source": "shared", "backend": "External",
                "active": False, "version": "v", "error": ""}]}
            for name, path in candidates]}
        calls = []
        second_started = threading.Event()
        release = threading.Event()

        def probe(deps, name, path, *, recheck=False):
            calls.append(name)
            if name == "rg":
                second_started.set()
                release.wait(5)
            return {"ok": True, "version": "v", "error": "", "cached": False}

        with patch.object(renorm_validation, "probe_candidate", side_effect=probe):
            ui._maintenance_action("duplicates-validate")
            ui._render_read = True
            ui._maintenance_duplicates_blocks()
            self.assertTrue(second_started.wait(5))
            deadline = time.monotonic() + 2
            while len(ui._duplicate_results) < 1 and time.monotonic() < deadline:
                ui._drain_duplicate_events()
                time.sleep(0.01)
            self.assertEqual(len(ui._duplicate_results), 1)
            old_request = ui._duplicate_request
            ui._maintenance_action("duplicates-cancel")
            self.assertFalse(ui._duplicate_pending)
            self.assertNotEqual(ui._duplicate_request, old_request)
            release.set()
            self._wait_duplicate_worker(ui)
            ui._drain_duplicate_events()
            self.assertEqual(calls, ["nvim", "rg"])

        self.assertEqual(len(ui._duplicate_results), 1)
        key = next(iter(ui._duplicate_results))
        ui._duplicate_events.put((old_request, key,
                                  {"ok": False, "error": "stale", "cached": False}))
        self.assertFalse(ui._drain_duplicate_events())
        self.assertTrue(ui._duplicate_results[key]["ok"])
        self._wait_manager_threads()

    def _duplicate_page(self, candidates):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("maintenance", "duplicates")
        ui.focus = "content"
        ui._async_reads = True
        ui.styles = {name: 0 for name in (
            "body", "title", "hint", "error", "border", "selected",
            "selected_warning", "warning", "success", "selected_title")}
        ui._screen = FakeScreen(30, 100)
        ui._inventory = lambda: {"duplicates": [
            {"name": "nvim", "candidates": [{
                "path": path, "installation": str(Path(path).parent),
                "source": source, "backend": "External", "active": source == "shared",
                "version": "NVIM v0.13.0", "error": ""}
                for source, path in candidates]}]}
        return ui

    def test_duplicate_rows_select_one_per_tool_and_open_detail(self):
        private = self.base / "private/nvim"
        shared = self.base / "shared/nvim"
        other = self.base / "shared/rg"
        for path in (private, shared, other):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
        ui = self._duplicate_page([("private", str(private)), ("shared", str(shared))])
        ui._inventory = lambda: {"duplicates": [
            {"name": "nvim", "candidates": [
                {"path": str(private), "source": "private", "backend": "Mason",
                 "active": False, "version": "v", "error": ""},
                {"path": str(shared), "source": "shared", "backend": "External",
                 "active": True, "version": "v", "error": ""}]},
            {"name": "rg", "candidates": [
                {"path": str(other), "source": "shared", "backend": "External",
                 "active": True, "version": "v", "error": ""}]}]}
        blocks = ui._section_rows()
        rows = [block for block in blocks if block.get("type") == "table_row"]
        self.assertEqual([row["cells"][0] for row in rows], ["nvim", "", "rg"])
        packages = [row for row in rows
                    if (row.get("payload") or {}).get("kind") == "package"]
        self.assertEqual([row["payload"]["name"] for row in packages], ["nvim", "rg"])
        ids = [ui._block_id(block) for block in packages]
        self.assertEqual(len(set(ids)), 2)

        ui._draw()
        first = ui._block_id(ui._rows()[ui._current_state()["index"]])
        ui._handle("j")
        ui._draw()
        second = ui._block_id(ui._rows()[ui._current_state()["index"]])
        self.assertNotEqual(second, first)
        ui._activate_current()
        self.assertEqual(ui.detail, {"kind": "package", "name": "rg"})

    def test_duplicate_mouse_ignores_continuation_copies(self):
        private = self.base / "private/nvim"
        shared = self.base / "shared/nvim"
        for path in (private, shared):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
        ui = self._duplicate_page([("private", str(private)), ("shared", str(shared))])
        ui._draw()
        rows = ui._rows()
        selectable = next(index for index, row in enumerate(rows)
                          if (row.get("payload") or {}).get("kind") == "package")
        continuation = next(index for index, row in enumerate(rows)
                            if row.get("type") == "table_row" and row["cells"][0] == "")
        before = ui._current_state().get("index")
        y = next(y for y, index in ui._row_positions.items() if index == continuation)
        ui._get_mouse = lambda: (0, 40, y, 0, curses.BUTTON1_CLICKED)
        ui._mouse()
        self.assertEqual(ui._current_state().get("index"), before)
        self.assertIsNone(ui.detail)
        y = next(y for y, index in ui._row_positions.items() if index == selectable)
        ui._get_mouse = lambda: (0, 40, y, 0, curses.BUTTON1_CLICKED)
        ui._mouse()
        self.assertEqual(ui.detail, {"kind": "package", "name": "nvim"})

    def test_duplicate_validation_invalidates_overview_and_inventory_caches(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.status = {"duplicates": [{"name": "nvim", "candidates": []}]}
        ui.status_error = "old"
        ui._staged_status = {"key": ({"duplicates": []}, None)}
        ui._inventory_cache = {"duplicates": [{"name": "nvim", "candidates": []}]}
        ui._inventory_key = ("staged", "base")
        ui._rows_cache = {("overview", None, False, False, "", "all"): []}
        ui._invalidate_duplicates()
        self.assertIsNone(ui.status)
        self.assertIsNone(ui.status_error)
        self.assertEqual(ui._staged_status, {})
        self.assertIsNone(ui._inventory_cache)
        self.assertIsNone(ui._inventory_key)
        self.assertEqual(ui._rows_cache, {})

    def test_overview_optional_missing_and_unchecked_only_warn_when_incompatible(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        tools = {
            "termpdf": {"ok": False, "status": "uninstalled",
                        "error": "Private termpdf is not installed"},
            "typst": {"ok": False, "status": "not-checked", "unverified": True,
                      "error": "compatibility has not been checked"},
        }
        validation = {
            "status": "ok", "core_errors": [], "tools": tools, "features": {},
            "unavailable": ["feature.pdf_preview", "feature.typst_static_preview"],
        }
        status = {
            "python": {}, "missing": [], "duplicates": [], "unused_private": [],
            "mason": {"manual": []}, "validation": validation,
        }
        ui._status = lambda: status

        def warnings():
            return [text for _role, text in ui._attention_items()
                    if text.startswith("Unavailable features/components")]

        def overview():
            with patch.object(ui, "_storage_blocks", return_value=[]):
                return ui._overview_blocks()[0]

        self.assertEqual(warnings(), [])
        self.assertEqual(overview()["text"], "Runtime ready")
        tools["termpdf"] = {"ok": False, "status": "incompatible",
                            "error": "Private release content changed"}
        validation["unavailable"] = ["feature.pdf_preview"]
        self.assertEqual(warnings(), [
            "Unavailable features/components: feature.pdf_preview"])
        self.assertEqual(overview()["text"], "Runtime ready with attention")
        status["missing"] = ["nvim"]
        self.assertEqual(overview()["text"], "Runtime incomplete")
        status["missing"] = []
        validation.update(status="error",
                          core_errors=["clangd: incompatible installation"])
        self.assertIn("Dependency validation failed: clangd: incompatible installation",
                      [text for _role, text in ui._attention_items()])
        self.assertEqual(overview()["text"], "Runtime ready with attention")

    def test_overview_duplicate_attention_requires_two_compatible_candidates(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        compatible = {"ready": True, "unverified": False}
        incompatible = {"ready": False, "unverified": False}
        unchecked = {"ready": False, "unverified": True}

        def attention(candidates):
            ui._status = lambda: {
                "duplicates": [{"name": "typst", "candidates": candidates}],
                "missing": [], "unused_private": [], "mason": {"manual": []},
            }
            return [text for _role, text in ui._attention_items()
                    if text.startswith("Duplicate installations")]

        self.assertEqual(attention([compatible]), [])
        self.assertEqual(attention([compatible, incompatible]), [])
        self.assertEqual(attention([compatible, unchecked]), [])
        self.assertEqual(attention([incompatible, incompatible]), [])
        self.assertIn("typst", attention([compatible, compatible])[0])

    def test_duplicate_keyboard_navigation_reaches_cancel(self):
        private = self.base / "private/nvim"
        shared = self.base / "shared/nvim"
        for path in (private, shared):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
        ui = self._duplicate_page([("private", str(private)), ("shared", str(shared))])
        second_started = threading.Event()
        release = threading.Event()

        def probe(deps, name, path, *, recheck=False):
            if str(path) == str(shared):
                second_started.set()
                release.wait(5)
            return {"ok": True, "version": "v", "error": "", "cached": False}

        with patch.object(renorm_validation, "probe_candidate", side_effect=probe):
            ui._maintenance_action("duplicates-validate")
            ui._section_rows()
            self.assertTrue(second_started.wait(5))
            ui._handle(curses.KEY_END)
            ui._draw()
            action = ui._rows()[ui._current_state()["index"]]
            self.assertEqual(ui._block_id(action)[:3],
                             ("action", "maintenance-action", "duplicates-cancel"))
            ui._activate_current()
            self.assertFalse(ui._duplicate_pending)
            release.set()
            self._wait_manager_threads()

    def test_clean_rows_with_the_same_name_have_distinct_ids(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("maintenance", "clean")
        ui._clean_selected = set()
        ui.plan_cache["clean"] = ({
            "items": [
                {"path": "/tmp/private/nvim", "category": "private", "size": 1},
                {"path": "/tmp/cache/nvim", "category": "cache", "size": 1},
            ],
            "notices": [],
        }, None)
        blocks = ui._maintenance_clean_blocks()
        ids = [ui._block_id(block) for block in blocks
               if (block.get("payload") or {}).get("kind") == "clean"]
        self.assertEqual(len(ids), 2)
        self.assertEqual(len(set(ids)), 2)

    def test_candidate_evidence_does_not_bypass_execution_target_checks(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        deps = renorm_deps.Dependencies(self.app)
        candidate = self.base / "shared/rg"
        candidate.parent.mkdir(parents=True)
        candidate.write_text("#!/bin/sh\necho 'ripgrep 14.1.0'\n")
        candidate.chmod(0o755)
        with patch.object(deps, "check", return_value=("ripgrep 14.1.0", "")):
            result = renorm_validation.probe_candidate(deps, "rg", candidate, recheck=True)
        self.assertTrue(result["ok"])
        self.assertIsNotNone(renorm_validation.cached_candidate(deps, "rg", candidate))
        self.assertNotEqual(renorm_validation._candidate_kind(deps, "rg", candidate), "check")
        self.assertEqual(ui._duplicate_candidate_status(
            deps, "rg", {"path": str(candidate), "error": ""})[0], "Compatible")

        with patch.object(renorm_validation, "execution_target_error",
                          return_value="execution target changed"):
            error = renorm_validation.execution_target_error(deps, "rg", candidate)
        self.assertEqual(error, "execution target changed")

    def test_application_page_preserves_external_uninstall_guidance(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.deployment = {"owner": "checkout", "root": "/checkout"}
        blocks = ui._maintenance_application_blocks()
        text = "\n".join(block.get("text", "") for block in blocks)
        self.assertIn("Application Lifecycle", text)
        self.assertIn("Application Upgrade requires a managed RenormTerm deployment", text)
        self.assertIn("renorm manage uninstall", text)
        self.assertIn("renorm manage uninstall --keep-config", text)
        self.assertNotIn("renorm manage upgrade", text)
        self.assertNotIn("rollback", text.lower())
        self.assertIn("external terminal", text)
        self.assertIn("Packages", text)
        self.assertIn("Clean Up", text)
        self.assertFalse(any(block.get("payload") for block in blocks))
        self.assertFalse(any(block.get("type") == "action" for block in blocks))
        self.assertFalse(hasattr(ui, "_uninstall_selected"))

    def test_zellij_compatibility_requires_the_behavioral_probe(self):
        deps = renorm_deps.Dependencies(self.app)
        path = self.base / "shared/zellij"
        path.parent.mkdir(parents=True)
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
        with patch.object(deps, "check", return_value=("zellij 0.43.0", "")), \
                patch.object(deps, "verify", side_effect=RuntimeError("behavior probe failed")):
            _version, error = renorm_validation._behavioral_probe(deps, "zellij", path)()
        self.assertIn("behavior probe failed", error)
        with patch.object(deps, "check", return_value=("ripgrep 14.1.0", "")), \
                patch.object(deps, "verify") as verify:
            renorm_validation._behavioral_probe(deps, "rg", path)()
        verify.assert_not_called()

    def test_primary_navigation_remembers_secondary_tabs(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        self.assertEqual([item["label"] for item in ui._nav()],
                         ["Overview", "Features", "Packages", "Maintenance"])
        ui._open_page("features")
        self.assertEqual(ui.section, ("features", "language"))
        ui._switch_tab(1)
        self.assertEqual(ui.section, ("features", "preview"))
        self.assertEqual(ui.focus, "content")
        ui.stage["languages"]["python"]["lsp"] = not ui.base_config["languages"]["python"]["lsp"]
        self.assertTrue(ui._nav_staged(("features", "language")))
        self.assertTrue(ui._page_staged("features"))
        self.assertFalse(ui._page_staged("packages"))
        ui._open_page("packages")
        self.assertEqual(ui.section, ("packages", "all"))
        ui._switch_tab(3)
        self.assertEqual(ui.section, ("packages", "language-tools"))
        ui._open_page("features")
        self.assertEqual(ui.section, ("features", "preview"))
        ui._open_page("packages")
        self.assertEqual(ui.section, ("packages", "language-tools"))
        ui.focus = "nav"
        ui.nav_index = next(index for index, item in enumerate(ui._nav())
                            if item["label"] == "Maintenance")
        ui._activate_current()
        self.assertEqual(ui.section, ("maintenance", "diagnostics"))
        self.assertEqual(ui.focus, "content")

    def test_tool_policy_marker_is_rendered_next_to_policy(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.stage["dependencies"]["overrides"]["nvim"] = "shared"
        record = {
            "name": "nvim", "label": "Neovim", "kind": "package", "category": "core",
            "supported": True, "applied_required": True, "staged_required": True,
            "installed": True, "source": "private", "backend": "Official Release",
            "ownership": "renormterm", "version": "0.13.0", "status": "installed",
            "status_label": "Installed", "retained_manual": False,
            "policy": {"configured": "shared", "effective": "shared", "explicit": True,
                       "exception": None, "capabilities": {}},
        }
        row = ui._package_row(record)
        lines = ui._display_block(row, 120, False)
        segments = lines[0][0]
        text = "".join(part for part, _role in segments)
        self.assertIn("Shared", text)
        self.assertIn(ui._glyph("●", "*"), text)
        self.assertTrue(any(role == "warning" and ui._glyph("●", "*") in part
                            for part, role in segments))
        self.assertNotIn("Neovim " + ui._glyph("●", "*"), text)

    def test_manager_recheck_refreshes_validation_without_other_contexts(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        with patch.object(ui.app, "startup_validation", return_value={"status": "ok"}) as validate:
            ui._recheck_validation()
        validate.assert_called_once_with("workspace", recheck=True)
        self.assertIn("refreshed", ui.notice)

    def test_refresh_renews_validation_through_the_manager_lifecycle(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._screen = SimpleNamespace(getmaxyx=lambda: (24, 80))
        with patch.object(ui.app, "startup_validation",
                          return_value={"status": "ok", "tools": {}}) as validate:
            ui._refresh()
        validate.assert_called_once_with("workspace", recheck=False)
        self.assertTrue(ui._validation_ready)
        self.assertEqual(ui.validation["status"], "ok")

    def test_manager_remains_usable_when_validation_fails(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        with patch.object(ui.app, "startup_validation",
                          side_effect=RuntimeError("core unavailable")):
            self.assertIsNone(ui._renew_validation())
        self.assertFalse(ui._validation_ready)
        self.assertEqual(ui.validation_error, "core unavailable")
        self.assertTrue(ui._nav())

    def test_manager_consumes_authoritative_resolution(self):
        from renorm_manager_ui import ManagerUI
        config = self.catalog.default_config()
        config["languages"]["python"]["lsp"] = True
        config["dependencies"]["overrides"]["nvim"] = "shared"
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        ui = ManagerUI(self.app)
        ui.session = None
        decision = renorm_deps.Dependencies(self.app).resolve("nvim", config)
        report = renorm_maintenance.status(self.app, config)
        nvim = next(item for item in report["tools"] if item["name"] == "nvim")
        self.assertEqual(nvim["policy"], decision["provider"])
        self.assertNotIn("default", ui.stage["dependencies"])

    def test_package_search_input_does_not_trigger_global_shortcuts(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._screen = SimpleNamespace(getmaxyx=lambda: (35, 120))
        ui._open_page("packages")
        self.assertFalse(ui._handle("/"))
        self.assertTrue(ui._package_editing)
        for key in ("t", "a", "p", "l", "o", "q"):
            ui._handle(key)
        self.assertEqual(ui._package_search, "taploq")
        self.assertTrue(ui._handle("\x7f") is False)
        self.assertEqual(ui._package_search, "taplo")
        ui._handle("\x1b")
        self.assertFalse(ui._package_editing)
        ui._handle("s")
        self.assertEqual(ui._package_status, "installed")

    def test_package_search_backspace_removes_whole_unicode_cluster(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._screen = SimpleNamespace(getmaxyx=lambda: (35, 120))
        ui._open_page("packages")
        self.assertFalse(ui._handle("/"))
        text = "👩🏽‍💻e\u03011️⃣🇨🇳"
        for char in text:
            ui._handle(char)
        self.assertEqual(ui._package_search, text)
        self.assertIs(ui._handle("\x7f"), False)
        self.assertEqual(ui._package_search, "👩🏽‍💻e\u03011️⃣")
        ui._handle("\x7f")
        self.assertEqual(ui._package_search, "👩🏽‍💻e\u0301")
        ui._handle("\x7f")
        self.assertEqual(ui._package_search, "👩🏽‍💻")
        ui._handle("\x7f")
        self.assertEqual(ui._package_search, "")

    def test_mouse_leaves_package_search_and_dispatches_same_click(self):
        import curses
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui._screen = SimpleNamespace(getmaxyx=lambda: (24, 60))
        ui._open_page("packages")
        ui._package_search = "clangd"
        ui._package_editing = True
        ui._search_hit = (2, 20, 5)
        ui._status_hit = (25, 40, 5)
        with patch.object(curses, "getmouse",
                          return_value=(0, 26, 5, 0, curses.BUTTON1_CLICKED)):
            ui._handle(curses.KEY_MOUSE)
        self.assertFalse(ui._package_editing)
        self.assertEqual(ui._package_search, "clangd")
        self.assertEqual(ui._package_status, "installed")
        ui._handle("\x1b")
        with patch.object(ui, "_quit_flow", return_value=True) as quit_flow:
            self.assertFalse(ui._handle("\x1b"))
            quit_flow.assert_not_called()
            self.assertTrue(ui._handle("q"))

    def test_query_pending_discards_results_after_configuration_invalidated(self):
        from threading import Event
        from renorm_manager_ui import ManagerUI, QueryPending
        ui = ManagerUI(self.app)
        ui._render_read = True
        release = Event()
        calls = []

        def read_old():
            calls.append("old")
            release.wait(2)
            return "old"

        def read_new():
            calls.append("new")
            return "new"

        try:
            with self.assertRaises(QueryPending):
                ui._read_query("inventory", read_old)
            old = ui._query[2]
            with self.assertRaises(QueryPending):
                ui._read_query("inventory", read_old)
            self.assertIs(ui._query[2], old)
            ui._after_edit()
            release.set()
            self.assertEqual(old.result(timeout=2), "old")
            with self.assertRaises(QueryPending):
                ui._read_query("inventory", read_new)
            ui._query[2].result(timeout=2)
            self.assertEqual(ui._read_query("inventory", read_new), "new")
            self.assertEqual(calls, ["old", "new"])
        finally:
            release.set()

    def test_secondary_tab_overflow_arrows_follow_selection(self):
        import curses
        import renorm_manager_ui
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui._screen = SimpleNamespace(getmaxyx=lambda: (24, 48))
        for page in ("features", "packages", "maintenance"):
            ui._open_page(page)
            labels = []
            ui._put = lambda _y, _x, text, _role: labels.append(text)
            x, width = 2, 26
            ui._draw_secondary_tabs(4, x, width, page)
            self.assertIn(ui._glyph("›", ">"), labels)
            with patch.object(curses, "getmouse",
                              return_value=(0, x + width - 1, 4, 0, curses.BUTTON1_CLICKED)):
                ui._mouse()
            self.assertNotEqual(ui.section[1], ui._default_sub(page))
            tabs = ui._secondary_tabs(page)
            ui.section = (page, tabs[-1][0])
            labels.clear()
            ui._draw_secondary_tabs(4, x, width, page)
            self.assertIn(ui._glyph("‹", "<"), labels)
            self.assertNotIn(ui._glyph("›", ">"), labels)

    def test_sticky_package_table_at_wide_and_narrow_sizes(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.section = ("packages", "all")
        ui.focus = "content"
        columns = ui._package_columns()
        blocks = [ui._block("table_header", columns=columns, sticky=True)]
        blocks += [ui._block("table_row", columns=columns, aligned=True,
                            cells=[f"Tool {i}", "Auto", "Private", "Ready", "1"],
                            payload={"kind": "package", "name": str(i)}) for i in range(15)]
        for width in (54, 110):
            ui._screen = SimpleNamespace(getmaxyx=lambda: (24, width))
            ui._put = ui._fill = lambda *_args: None
            lines = {}
            ui._put_line = lambda y, x, line, *_args: lines.update({y: line})
            ui._row_positions.clear()
            ui.views[ui._view_key()] = {"index": 13, "offset": 0}
            ui._draw_blocks(5, 2, width - 5, 15, blocks)
            self.assertIn("Package", lines[5])
            self.assertNotIn(5, ui._row_positions)
            self.assertIn(13, ui._row_positions.values())

    def test_failed_background_status_can_retry_after_refresh(self):
        ui = renorm_manager_ui.ManagerUI(self.app)
        ui.session = None
        ui._render_read = True
        pending = renorm_manager_ui.QueryPending
        with patch.object(renorm_maintenance, "status",
                          side_effect=[OSError("probe failed"), {"tools": []}]):
            with self.assertRaises(pending):
                ui._status()
            with self.assertRaisesRegex(OSError, "probe failed"):
                ui._query[2].result(timeout=2)
            self.assertIsNone(ui._status())
            self.assertEqual(ui.status_error, "probe failed")
            ui._refresh(initial=True)
            with self.assertRaises(pending):
                ui._status()
            ui._query[2].result(timeout=2)
            self.assertEqual(ui._status(), {"tools": []})
            self.assertIsNone(ui.status_error)

    def test_package_k_does_not_stage_retention(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._screen = SimpleNamespace(getmaxyx=lambda: (35, 120))
        ui._open_page("packages")
        record = self.package_record(
            installed=True, compatible=True, evidence=True, source="private",
            backend="Mason", ownership="renormterm", path=str(self.base / "p"),
            version="1.0", status="installed", status_label="Installed")
        ui._inventory = lambda: {"by_name": {"texlab": record}, "packages": [record]}
        ui._package_records = lambda: [record]
        ui._rows_cache.clear()
        ui.views[("packages", "all")] = {"index": 1, "offset": 0}
        self.assertFalse(ui._handle("k"))
        self.assertNotIn("retain", ui.stage)
        self.assertEqual(ui.views[("packages", "all")]["index"], 1)

    def test_secondary_tabs_switch_only_in_content_and_esc_returns_nav(self):
        import curses
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._screen = SimpleNamespace(getmaxyx=lambda: (35, 120))
        self.assertEqual(ui.focus, "nav")
        ui._open_page("packages")
        self.assertEqual(ui.focus, "content")
        ui._handle("\t")
        self.assertEqual(ui.section, ("packages", "core"))
        ui._handle(curses.KEY_BTAB)
        self.assertEqual(ui.section, ("packages", "all"))
        ui.section = ("packages", "all")
        ui._open_detail({"kind": "package", "name": "taplo"})
        self.assertIsNotNone(ui.detail)
        ui._handle("\t")
        self.assertEqual(ui.section, ("packages", "all"))
        self.assertIsNotNone(ui.detail)
        ui._handle("\x1b")
        self.assertIsNone(ui.detail)
        self.assertEqual(ui.focus, "content")
        ui._handle("\x1b")
        self.assertEqual(ui.focus, "nav")
        ui._open_page("overview")
        ui.focus = "content"
        ui._handle("\t")
        self.assertEqual(ui.section, ("overview", None))
        ui.section = ("packages", "all")
        ui._handle(curses.KEY_RIGHT)
        self.assertEqual(ui.section, ("packages", "all"))

    def test_primary_navigation_focus_uses_full_row_selection(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.focus = "nav"
        ui.section = ("features", "language")
        ui.nav_index = 1
        fills, puts = [], []
        ui._fill = lambda y, x, width, role: fills.append((y, x, width, role))
        ui._put = lambda y, x, text, role="body": puts.append((y, x, text, role))
        ui._draw_nav(4, 1, 20, 10)
        self.assertIn((5, 1, 20, "selected"), fills)
        self.assertTrue(any(text == "Features" and role == "selected_title"
                            for _y, _x, text, role in puts))
        fills.clear()
        puts.clear()
        ui.focus = "content"
        ui._draw_nav(4, 1, 20, 10)
        self.assertEqual(fills, [])
        self.assertTrue(any(text == "Features" and role == "title"
                            for _y, _x, text, role in puts))

    def test_all_visible_maintenance_tabs_are_clickable(self):
        import curses
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._screen = SimpleNamespace(getmaxyx=lambda: (35, 120))
        ui._put = lambda *args, **kwargs: None
        ui.section = ("maintenance", "diagnostics")
        ui.focus = "content"
        ui._draw_secondary_tabs(4, 23, 95, "maintenance")
        hits = ui._tab_hits[4]
        self.assertEqual([sub for _start, _end, sub in hits],
                         ["diagnostics", "duplicates", "clean", "application"])
        for start, end, sub in hits:
            ui.section = ("maintenance", "diagnostics")
            with patch.object(curses, "getmouse",
                              return_value=(0, (start + end - 1) // 2, 4, 0,
                                            curses.BUTTON1_CLICKED)):
                ui._mouse()
            self.assertEqual(ui.section, ("maintenance", sub))
        ui._screen = SimpleNamespace(getmaxyx=lambda: (30, 100))
        ui.section = ("maintenance", "application")
        ui._draw_secondary_tabs(4, 23, 75, "maintenance")
        hits = ui._tab_hits[4]
        self.assertEqual(hits[-1][2], "application")
        self.assertTrue(hits[0][1] <= hits[1][0])
        for start, end, sub in hits:
            self.assertLessEqual(start, end)

    def test_cleanup_blocker_renders_project_paths(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        project = self.app.HOME / "Data/project"
        plan = {"items": [], "notices": [], "blocked": "workspaces: x",
                "running": {"workspaces": [
                    {"session": "renormterm-x", "path": str(project),
                     "current": True}]}}
        ui._maintenance_plan = lambda key, builder: (plan, None)
        blocks = ui._maintenance_clean_blocks()
        text = "\n".join(block.get("text", "") or "" for block in blocks)
        self.assertIn("Cleanup blocked by active workspaces", text)
        self.assertIn("~/Data/project (Current)", text)
        self.assertIn("Close the affected workspaces", text)

    def test_package_search_and_status_filters_are_adjacent(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._screen = SimpleNamespace(getmaxyx=lambda: (35, 120))
        ui.section = ("packages", "all")
        ui._put = lambda *args, **kwargs: None
        ui._line = lambda *args, **kwargs: None
        ui._draw_package_filters(5, 23, 95)
        self.assertIsNotNone(ui._search_hit)
        self.assertIsNotNone(ui._status_hit)
        self.assertEqual(ui._search_hit[2], 5)
        self.assertEqual(ui._status_hit[2], 5)
        self.assertLessEqual(ui._status_hit[0] - ui._search_hit[1], 4)

    def test_package_detail_shows_relations_providers_and_existing_actions(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        record = {
            "name": "taplo", "label": "Taplo", "kind": "package",
            "category": "language-tools", "supported": True,
            "applied_required": True, "staged_required": True,
            "installed": True, "compatible": True, "source": "private",
            "backend": "Mason", "ownership": "renormterm", "path": "/runtime/taplo",
            "version": "0.10.0", "size": 2048, "status": "installed",
            "status_label": "Installed", "retained_manual": False,
            "actual_provider": "private", "provider_active": True,
            "planned_provider": "shared",
            "needs_update": True, "refresh_label": "Redeploy",
            "refresh_reason": "Missing pin: redeploy",
            "policy": {"configured": "private", "effective": "private", "explicit": True,
                       "exception": None, "capabilities": {}},
            "used_by": ["TOML LSP", "TOML FORMATTER"],
            "features": [], "components": [
                {"label": "TOML LSP", "staged": False},
                {"label": "TOML FORMATTER", "staged": False}],
            "runtime_dependencies": [], "dependents": [],
            "candidates": [
                {"source": "private", "backend": "Mason", "ownership": "renormterm",
                 "version": "0.10.0", "path": "/runtime/taplo", "ready": True,
                 "active": True},
                {"source": "shared", "backend": "External", "ownership": "user",
                 "version": "0.9.0", "path": "/shared/taplo", "ready": True,
                 "active": False}],
            "policy_incompatible": False, "damaged": False, "error": "",
            "active_candidate": {"source": "private", "backend": "Mason",
                                 "ownership": "renormterm", "version": "0.10.0",
                                 "path": "/runtime/taplo", "ready": True,
                                 "active": True},
        }
        ui._inventory = lambda: {"by_name": {"taplo": record}, "packages": [record]}
        ui.detail = {"kind": "package", "name": "taplo"}
        blocks = ui._detail_blocks()
        text = []
        for block in blocks:
            if block.get("text"):
                text.append(block["text"])
            if block.get("type") == "table_row":
                text.extend(str(cell) for cell in block.get("cells", []))
            if block.get("type") == "kv_grid":
                for group in block.get("groups", []):
                    text.append(group.get("title", ""))
                    for key, value in group.get("pairs", []):
                        text.extend((str(key), str(value)))
            if block.get("type") == "action":
                text.append(block.get("label", ""))
        rendered = "\n".join(text)
        actions = [block.get("label") for block in blocks
                   if block.get("type") == "action"]
        self.assertIn("TOML LSP", rendered)
        self.assertIn("TOML FORMATTER", rendered)
        self.assertIn("Providers", rendered)
        self.assertIn("Provider", rendered)
        self.assertIn("/runtime/taplo", rendered)
        self.assertFalse(any(block.get("path") for block in blocks))
        self.assertNotIn("Actual Provider", rendered)
        self.assertIn("Missing pin: redeploy", rendered)
        self.assertIn("Active", rendered)
        self.assertIn("Uninstall Private", actions)
        self.assertNotIn("Uninstall Package", actions)
        self.assertNotIn("Install", actions)
        self.assertNotIn("Repair", actions)

    def test_package_search_and_selection_survive_detail_round_trip(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._screen = SimpleNamespace(getmaxyx=lambda: (35, 120))
        records = [
            {"name": "taplo", "label": "Taplo", "category": "language-tools",
             "status": "installed", "status_label": "Installed", "installed": True,
             "unused": False, "needs_attention": False, "source": "private",
             "version": "0.10.0", "retained_manual": False,
             "policy": {"effective": "private", "configured": "private",
                        "capabilities": {}},
             "applied_required": True, "staged_required": True,
             "search_text": "taplo toml language server"},
            {"name": "texlab", "label": "TexLab", "category": "language-tools",
             "status": "not-installed", "status_label": "Not Installed",
             "installed": False, "unused": False, "needs_attention": False,
             "source": None, "version": None, "retained_manual": False,
             "policy": {"effective": "private", "configured": "private",
                        "capabilities": {}},
             "applied_required": False, "staged_required": False,
             "search_text": "texlab latex language server"},
        ]
        ui._package_records = lambda: records
        ui._open_page("packages")
        ui._package_search = "taplo"
        ui._package_status = "installed"
        rows = ui._rows()
        index = next(index for index, row in enumerate(rows)
                     if (row.get("payload") or {}).get("name") == "taplo")
        view = ("packages", "all")
        ui.views[view] = {"index": index, "offset": 0, "id": ("package", "taplo")}
        ui._open_detail({"kind": "package", "name": "taplo"})
        self.assertIsNotNone(ui.detail)
        ui._handle("\x1b")
        self.assertIsNone(ui.detail)
        self.assertEqual(ui._package_search, "taplo")
        self.assertEqual(ui._package_status, "installed")
        self.assertEqual(ui.views[view]["id"], ("package", "taplo"))
        self.assertEqual([item["name"] for item in ui._filtered_packages()], ["taplo"])

    def test_system_uses_module_endwin_and_restores_the_screen(self):
        import curses
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        cleared = []
        ui._screen = SimpleNamespace(clear=lambda: cleared.append("clear"),
                                     refresh=lambda: cleared.append("refresh"))

        class Process:
            stdout = io.StringIO("plan output\n")

            @staticmethod
            def wait():
                return 0

        with patch.object(curses, "def_prog_mode") as save, \
                patch.object(curses, "endwin") as end, \
                patch.object(curses, "reset_prog_mode") as restore, \
                patch.object(renorm_manager_ui.sp, "Popen", return_value=Process()), \
                patch.object(renorm_manager_ui.sys, "stdin",
                             SimpleNamespace(isatty=lambda: False)), \
                patch.object(renorm_manager_ui.sys, "stdout", io.StringIO()):
            code, output = ui._system(["/bin/true"], "Test operation")
        self.assertEqual(code, 0)
        self.assertIn("plan output", output)
        save.assert_called_once()
        end.assert_called_once()
        restore.assert_called_once()
        self.assertEqual(cleared, ["clear", "refresh"])

    def test_secondary_tabs_remember_pages_and_work_on_narrow_screens(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._screen = SimpleNamespace(getmaxyx=lambda: (35, 120))
        ui._open_page("maintenance")
        self.assertEqual(ui.section, ("maintenance", "diagnostics"))
        ui._open_page("features")
        self.assertEqual(ui.section, ("features", "language"))
        ui._switch_tab(1)
        self.assertEqual(ui.section, ("features", "preview"))
        ui._open_page("maintenance")
        self.assertEqual(ui.section, ("maintenance", "diagnostics"))
        ui._open_page("features")
        self.assertEqual(ui.section, ("features", "preview"))
        ui.section = ("features", "language")
        wide = ui._feature_blocks()
        self.assertFalse(any((block.get("payload") or {}).get("action") == "open-section"
                             for block in wide))
        ui._screen = SimpleNamespace(getmaxyx=lambda: (24, 80))
        narrow = ui._feature_blocks()
        self.assertFalse(any((block.get("payload") or {}).get("action") == "open-section"
                             for block in narrow))
        self.assertTrue(any((block.get("payload") or {}).get("kind") == "language"
                            for block in narrow))

    def test_fixed_review_action_tracks_pending_and_derived_state(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        calls = []
        ui._put = lambda y, x, text, role="body": calls.append((y, x, text, role))
        ui._draw_review_action(2, 120)
        self.assertEqual(calls[-1][3], "button")
        self.assertEqual(calls[-1][2], "  Review & Apply  ")
        self.assertIsNotNone(ui._review_action_hit)
        ui.stage["features"]["pdf_preview"] = False
        ui._draw_review_action(2, 120)
        self.assertEqual(calls[-1][3], "button_warning")
        self.assertIn("1 change(s)", calls[-1][2])
        ui.stage["features"]["pdf_preview"] = ui.base_config["features"]["pdf_preview"]
        ui.base_snapshot = None
        ui._draw_review_action(2, 120)
        self.assertEqual(calls[-1][3], "button_warning")
        self.assertIn("Save configuration", calls[-1][2])

    def test_nav_markers_use_warning_style(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.stage["languages"]["python"]["lsp"] = not ui.base_config["languages"]["python"]["lsp"]
        calls = []
        ui._put = lambda y, x, text, role="body": calls.append((y, x, text, role))
        ui._draw_nav(3, 1, 30, 12)
        self.assertTrue(any(role == "warning" and ui._glyph("●", "*") in text
                            for _y, _x, text, role in calls))

    def test_review_requires_pending_or_derived_configuration(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        captured = {}

        def review(_title, _lines, **kwargs):
            captured["apply"] = kwargs["apply"]
            return None

        with patch.object(ui, "_review", side_effect=review), \
                patch.object(ui, "_config_plan", return_value=({"blockers": []}, None)):
            ui._config_review()
        self.assertEqual(captured, {})
        self.assertIn("No pending changes", ui.notice)

        ui.base_snapshot = None
        with patch.object(ui, "_review", side_effect=review), \
                patch.object(ui, "_config_plan", return_value=({"blockers": []}, None)):
            ui._config_review()
            self.assertTrue(captured["apply"](False))

        ui.base_snapshot = b"{}"
        ui.stage["dependencies"]["overrides"]["pandoc"] = "shared"
        captured = {}
        with patch.object(ui, "_review", side_effect=review), \
                patch.object(ui, "_config_plan", return_value=({"blockers": []}, None)):
            ui._config_review()
            self.assertTrue(captured["apply"](False))

    def test_diagnostics_derived_configuration_is_informational(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._status = lambda: {
            "configuration": {"source": "migrated"},
            "python": {"effective": {"compatible": True, "version": "3.12.16"}},
        }
        ui._diagnostics = (0, "")
        blocks = ui._maintenance_diagnostics_blocks()
        config_row = next(block for block in blocks
                          if block.get("type") == "table_row"
                          and block["cells"][0] == "Configuration")
        self.assertIn("Derived / Not saved", config_row["cells"][2])
        self.assertEqual(config_row["role"], "hint")
        self.assertNotIn("derived", " ".join(
            block.get("text", "") for block in blocks).lower())
        ui._diagnostics = (1, "missing optional tool")
        text = " ".join(block.get("text", "") for block in ui._maintenance_diagnostics_blocks())
        self.assertIn("Diagnostics reported problems", text)
        self.assertNotIn("No critical errors", text)
        rows = [block["cells"][0] for block in ui._maintenance_diagnostics_blocks()
                if block.get("type") == "table_row"]
        self.assertNotIn("Optional dependencies", rows)

    def test_stable_selection_survives_expand_and_undo(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("features", "language")
        ui.focus = "content"
        ui.styles = {name: 0 for name in (
            "body", "selected", "title", "border", "hint", "key", "warning",
            "selected_warning", "match", "selected_match", "success", "error")}

        class Screen:
            @staticmethod
            def getmaxyx():
                return 40, 120

            @staticmethod
            def addstr(*_args):
                return None

            @staticmethod
            def bkgdset(*_args):
                return None

        ui._screen = Screen()
        blocks = ui._feature_blocks()
        language = next(index for index, block in enumerate(blocks)
                        if (block.get("payload") or {}).get("kind") == "language")
        view = ("features", "language")
        ui.views[view] = {"index": language, "offset": 0,
                          "id": ("language", "python")}
        ui._draw_blocks(3, 25, 90, 36, blocks)
        self.assertEqual(ui.views[view]["id"], ("language", "python"))
        ui._toggle_expansion("python")
        expanded = ui._feature_blocks()
        ui._draw_blocks(3, 25, 90, 36, expanded)
        self.assertEqual(ui.views[view]["id"], ("language", "python"))
        ui._toggle_expansion("python")
        collapsed = ui._feature_blocks()
        ui._draw_blocks(3, 25, 90, 36, collapsed)
        self.assertEqual(ui.views[view]["id"], ("language", "python"))

    def test_stable_selection_tracks_logical_id_across_refresh_and_resize(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("packages", "core")
        ui.focus = "content"
        ui.styles = {name: 0 for name in (
            "body", "selected", "title", "border", "hint", "key", "warning",
            "selected_warning", "match", "selected_match", "success", "error")}

        class Screen:
            size = [40, 120]

            @classmethod
            def getmaxyx(cls):
                return tuple(cls.size)

            @staticmethod
            def addstr(*_args):
                return None

            @staticmethod
            def bkgdset(*_args):
                return None

        screen = Screen()
        ui._screen = screen
        columns = ui._package_columns()

        def row(name):
            return ui._block("table_row", columns=columns,
                             cells=[name, "Auto", "Shared", "1.0", "Installed"],
                             payload={"kind": "package", "name": name})

        view = ("packages", "core")
        ui.views[view] = {"index": 1, "offset": 0, "id": ("package", "tmux")}
        ui._draw_blocks(3, 25, 90, 36, [row("git"), row("tmux"), row("pandoc")])
        self.assertEqual(ui.views[view]["id"], ("package", "tmux"))
        self.assertEqual(ui.views[view]["index"], 1)
        ui._draw_blocks(3, 25, 90, 36, [row("new"), row("git"), row("tmux"), row("pandoc")])
        self.assertEqual(ui.views[view]["id"], ("package", "tmux"))
        self.assertEqual(ui.views[view]["index"], 2)
        screen.size = [24, 80]
        ui._draw_blocks(3, 25, 70, 20, [row("new"), row("git"), row("tmux"), row("pandoc")])
        self.assertEqual(ui.views[view]["id"], ("package", "tmux"))
        ui._draw_blocks(3, 25, 70, 20, [row("new"), row("git"), row("pandoc")])
        self.assertIn(ui.views[view]["id"],
                      {("package", "new"), ("package", "git"), ("package", "pandoc")})
        self.assertIn(ui.views[view]["index"], (0, 1, 2))

    def test_staged_policy_and_pending_count_follow_stage_and_revert(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        record = {
            "name": "nvim", "label": "Neovim", "kind": "package", "category": "core",
            "supported": True, "applied_required": True, "staged_required": True,
            "installed": True, "source": "private", "backend": "Official Release",
            "ownership": "renormterm", "version": "0.13.0", "status": "installed",
            "status_label": "Installed", "retained_manual": False,
            "policy": {"configured": "auto", "effective": "auto", "explicit": False,
                       "exception": None, "capabilities": {}},
        }
        before = ui._package_row(record)
        self.assertFalse(before.get("staged"))
        ui.stage["dependencies"]["overrides"]["nvim"] = "shared"
        record["policy"] = {"configured": "shared", "effective": "shared", "explicit": True,
                            "exception": None, "capabilities": {}}
        after = ui._package_row(record)
        self.assertTrue(after.get("staged"))
        self.assertEqual(after["cells"][1], "Shared")
        lines = ui._config_review_lines(80)
        self.assertIn("pending change(s)", "\n".join(value for _role, value in lines))
        ui.stage["dependencies"]["overrides"].pop("nvim")
        record["policy"] = {"configured": "auto", "effective": "auto", "explicit": False,
                            "exception": None, "capabilities": {}}
        reverted = ui._package_row(record)
        self.assertFalse(reverted.get("staged"))
        self.assertEqual(reverted["cells"][1], "Auto")

    def test_staging_the_current_policy_is_a_no_op_and_revert_restores_override(self):
        from renorm_manager_ui import ManagerUI
        self.tool(self.app.ENTRY.parent / "pandoc", "pandoc 3.14")
        ui = ManagerUI(self.app)
        ui.session = None
        ui.base_config["dependencies"]["overrides"]["pandoc"] = "private"
        ui.stage = json.loads(json.dumps(ui.base_config))
        self.assertEqual(ui._deps().default_policy("pandoc"), "private")

        ui._stage_policy("pandoc", "private")
        self.assertEqual(ui.stage["dependencies"]["overrides"].get("pandoc"), "private")
        self.assertEqual(ui._pending_changes(), 0)
        self.assertIn("unchanged", ui.notice)

        ui._stage_policy("pandoc", "shared")
        self.assertEqual(ui.stage["dependencies"]["overrides"].get("pandoc"), "shared")
        self.assertEqual(ui._pending_changes(), 1)
        self.assertEqual(ui._config_diff()["policies"],
                         [("pandoc", "private", "shared")])
        with patch.object(ui, "_config_plan",
                          return_value=({"output": "", "blockers": []}, None)):
            lines = ui._config_review_lines(100)
        text = "\n".join(value for _role, value in lines)
        self.assertIn("Installation Policy Changes", text)
        self.assertIn("Private", text)
        self.assertIn("Shared", text)
        self.assertNotIn("Inherit", text)

        ui._stage_policy("pandoc", "private")
        self.assertEqual(ui.stage["dependencies"]["overrides"].get("pandoc"), "private")
        self.assertEqual(ui._pending_changes(), 0)
        self.assertEqual(ui._config_diff()["policies"], [])

    def test_staging_inherited_default_policy_persists_explicit_choice(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.base_config["dependencies"]["overrides"].pop("pandoc", None)
        ui.stage = json.loads(json.dumps(ui.base_config))
        self.assertEqual(ui._deps().default_policy("pandoc"), "private")
        ui._stage_policy("pandoc", "private")
        self.assertEqual(ui.stage["dependencies"]["overrides"].get("pandoc"), "private")
        self.assertEqual(ui._pending_changes(), 1)
        self.assertEqual(ui._config_diff()["policies"],
                         [("pandoc", "inherited (private)", "private")])

    def test_cycle_policy_reverts_to_the_original_override_without_pending_change(self):
        from renorm_manager_ui import ManagerUI
        self.tool(self.app.ENTRY.parent / "pandoc", "pandoc 3.14")
        self.tool(self.app.ENTRY.parent / "pandoc", "pandoc 3.14")
        ui = ManagerUI(self.app)
        ui.session = None
        ui.base_config["dependencies"]["overrides"]["pandoc"] = "private"
        ui.stage = json.loads(json.dumps(ui.base_config))
        self.assertIn("shared", ui._policy_options("pandoc"))
        ui._cycle_policy("pandoc")
        self.assertEqual(ui.stage["dependencies"]["overrides"].get("pandoc"), "shared", ui.notice)
        self.assertEqual(ui._pending_changes(), 1)
        ui._cycle_policy("pandoc")
        self.assertEqual(ui.stage["dependencies"]["overrides"].get("pandoc"), "private")
        self.assertEqual(ui._pending_changes(), 0)

    def test_package_detail_distinguishes_inherited_and_explicit_default_provider(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        record = self.package_record(
            name="pandoc", label="Pandoc", installed=True, compatible=True,
            source="private", backend="Official Release", ownership="renormterm",
            path=str(self.app.RUNTIME_DATA / "tools/pandoc/pandoc"), version="3.14",
            status="compatible", status_label="Compatible", provider="private",
            policy={"configured": "private", "provider": "private",
                    "status": "compatible", "explicit": False,
                    "exception": None, "capabilities": {"private": True, "shared": True},
                    "installable": True, "options": ["private", "shared"]})
        ui._inventory = lambda: {"by_name": {"pandoc": record}, "packages": [record]}

        def states():
            blocks = ui._package_detail_blocks("pandoc")
            return {block["payload"]["id"]: block.get("right") for block in blocks
                    if (block.get("payload") or {}).get("action") == "select-provider"}

        self.assertEqual(states(), {"private": "Inherited", "shared": ""})
        ui._stage_policy("pandoc", "private")
        self.assertEqual(ui.stage["dependencies"]["overrides"].get("pandoc"), "private")
        self.assertEqual(states(), {"private": "Staged", "shared": ""})

    def test_package_staged_marker_uses_resolved_policy(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        record = {
            "name": "pandoc", "label": "Pandoc", "kind": "package", "category": "optional",
            "supported": True, "applied_required": True, "staged_required": True,
            "installed": True, "source": "private", "backend": "Official Release",
            "ownership": "renormterm", "version": "3.14", "status": "installed",
            "status_label": "Installed", "retained_manual": False,
            "policy": {"configured": "private", "effective": "private", "explicit": True,
                       "exception": None, "capabilities": {}},
        }
        ui.base_config["dependencies"]["overrides"]["pandoc"] = "private"
        ui.stage = json.loads(json.dumps(ui.base_config))
        self.assertFalse(ui._package_row(record).get("staged"))
        ui.stage["dependencies"]["overrides"].pop("pandoc")
        self.assertTrue(ui._package_row(record).get("staged"))
        ui.stage["dependencies"]["overrides"]["pandoc"] = "private"
        self.assertFalse(ui._package_row(record).get("staged"))
        ui.stage["dependencies"]["overrides"]["pandoc"] = "shared"
        self.assertTrue(ui._package_row(record).get("staged"))

    def test_config_review_does_not_open_without_pending_changes(self):
        from renorm_manager_ui import ManagerUI
        self.tool(self.app.ENTRY.parent / "pandoc", "pandoc 3.14")
        ui = ManagerUI(self.app)
        ui.session = None
        ui.base_config["dependencies"]["overrides"]["pandoc"] = "private"
        ui.stage = json.loads(json.dumps(ui.base_config))
        self.assertEqual(ui._pending_changes(), 0)
        called = []
        with patch.object(ui, "_review", side_effect=lambda *args, **kwargs: called.append(1)):
            ui._config_review()
        self.assertEqual(called, [])
        self.assertIn("No pending changes", ui.notice)

    def test_inherited_and_explicit_default_are_distinct_pending_configuration(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("maintenance", "clean")
        ui.detail = None
        ui.base_config["dependencies"]["overrides"]["pandoc"] = "private"
        ui.stage = json.loads(json.dumps(ui.base_config))
        ui.stage["dependencies"]["overrides"].pop("pandoc")
        self.assertTrue(ui._dirty())
        self.assertEqual(ui._pending_changes(), 1)
        self.assertEqual(ui._review_label(), "Review & Apply")
        self.assertEqual(ui._config_diff()["policies"],
                         [("pandoc", "private", "inherited (private)")])

    def test_pending_language_marker_uses_component_diff(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("features", "language")
        ui.stage["languages"]["python"]["lsp"] = not ui.stage["languages"]["python"]["lsp"]
        rows = ui._feature_blocks()
        language = next(row for row in rows if (row.get("payload") or {}).get("kind") == "language"
                        and row["payload"].get("id") == "python")
        self.assertTrue(language.get("staged"))
        ui.stage["languages"]["python"]["lsp"] = ui.base_config["languages"]["python"]["lsp"]
        rows = ui._feature_blocks()
        language = next(row for row in rows if (row.get("payload") or {}).get("kind") == "language"
                        and row["payload"].get("id") == "python")
        self.assertFalse(language.get("staged"))

    def test_review_table_width_tracks_terminal(self):
        from renorm_manager_ui import ManagerUI
        config = renorm_config.load(self.app, self.catalog)
        config["dependencies"]["overrides"]["typst"] = "shared"
        renorm_config.save(self.app, config)
        ui = ManagerUI(self.app)
        ui.session = None
        ui.stage["dependencies"]["overrides"]["typst"] = "private"
        ui.stage["preset"] = "custom"
        # The fixture pretends to be Linux, but its isolated PATH must still
        # answer the Linux package probes with "nothing installed" instead of
        # depending on tools from the developer machine.
        empty_bin = self.base / "empty-bin"
        empty_bin.mkdir()
        for name in ("dpkg-query", "apt-cache"):
            (empty_bin / name).write_text("#!/bin/sh\nexit 1\n")
            (empty_bin / name).chmod(0o755)
        with patch.dict(os.environ, {"PATH": str(empty_bin)}):
            lines = ui._config_review_lines(40)
        text = "\n".join(value for _role, value in lines)
        self.assertIn("Install Dependencies", text)
        self.assertNotIn("Plan" + " " * 40, text)

    def test_shortcut_registry_exposes_manager_binding(self):
        import renorm_keys
        data = renorm_keys.registry(ROOT)
        self.assertIn(["m", "manager", "Manage"], data["actions"])
        bindings = renorm_keys.bindings(data, str(ROOT / "bin/renorm"), "session", "token")
        self.assertIn('"_manager-open"', bindings)

    def test_language_rows_are_collapsed_until_expanded(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("features", "language")
        rows = ui._feature_blocks()
        language_rows = [row for row in rows if (row.get("payload") or {}).get("kind") == "language"]
        component_rows = [row for row in rows if (row.get("payload") or {}).get("kind") == "component"]
        self.assertEqual(len(language_rows), len(self.catalog.languages))
        self.assertEqual(component_rows, [])
        ui._toggle_expansion("python")
        expanded = ui._feature_blocks()
        self.assertGreater(
            len([row for row in expanded if (row.get("payload") or {}).get("kind") == "component"]), 0)

    def test_language_state_is_all_partial_or_off(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("features", "language")
        ui._toggle_language("python")
        roles = ui.stage["languages"]["python"]
        self.assertFalse(any(roles.values()))
        rows = ui._feature_blocks()
        python = next(row for row in rows if (row.get("payload") or {}).get("id") == "python"
                      and row["payload"]["kind"] == "language")
        self.assertEqual(python["state"], "off")
        role = next(iter(roles))
        ui._toggle_component("python", role)
        rows = ui._feature_blocks()
        python = next(row for row in rows if (row.get("payload") or {}).get("id") == "python"
                      and row["payload"]["kind"] == "language")
        self.assertEqual(python["state"], "mixed")

    def test_features_load_validation_when_entered_directly(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("features", "preview")
        ui._async_reads = True
        ui.stage["features"]["pdf_preview"] = True
        ui._inventory = lambda: {"by_name": {}}
        report = {"validation": {
            "features": {"pdf_preview": False, "image_preview": True},
            "components": {},
            "tools": {
                "termpdf": {"ok": False, "error": "requires >= 0.5.0",
                            "status": "incompatible"},
                "timg": {"ok": True, "error": "", "status": "available"},
            },
        }}
        with patch.object(renorm_maintenance, "status", return_value=report) as status:
            rows = ui._section_rows()
            self.assertTrue(any("Loading" in block.get("text", "") for block in rows))
            self.assertIsNotNone(ui._query)
            ui._query[2].result(timeout=2)
            rows = ui._section_rows()
        status.assert_called_once()
        pdf = next(row for row in rows
                   if (row.get("payload") or {}).get("id") == "pdf_preview")
        image = next(row for row in rows
                     if (row.get("payload") or {}).get("id") == "image_preview")
        self.assertEqual(pdf["right"], "Unavailable (incompatible)")
        self.assertEqual(pdf["right_role"], "hint")
        self.assertEqual(image["right"], "Available")
        self.assertEqual(image["right_role"], "success")

    def test_features_show_not_checked_without_validation_evidence(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("features", "preview")
        ui.status = {"validation": {"features": {}, "components": {}, "tools": {}}}
        ui.stage["features"]["pdf_preview"] = True
        rows = ui._feature_blocks()
        pdf = next(row for row in rows
                   if (row.get("payload") or {}).get("id") == "pdf_preview")
        self.assertEqual(pdf["right"], "Not checked")
        self.assertEqual(pdf["right_role"], "hint")

    def test_staged_policy_uses_staged_validation_evidence(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.validation = {"tools": {"clangd": {"ok": True, "status": "available"}}}
        self.assertEqual(ui._validation_results()["clangd"]["ok"], True)
        ui.stage["dependencies"]["overrides"]["clangd"] = "shared"
        staged = {"validation": {"tools": {
            "clangd": {"ok": False, "status": "incompatible", "error": "wrong target"}}}}
        with patch.object(ui, "_status", return_value=staged) as status:
            self.assertFalse(ui._validation_results(ui.stage)["clangd"]["ok"])
        status.assert_called_once_with(ui.stage)

    def test_enabled_feature_uses_staged_validation_scope(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        for identifier in ("pdf_preview", "typst_static_preview",
                           "typst_preview", "document_preview"):
            ui.base_config["features"][identifier] = False
        ui.stage["features"]["pdf_preview"] = True
        ui.validation = {"tools": {"timg": {"ok": True, "status": "available"}}}
        staged = {"validation": {"features": {}, "components": {}, "tools": {
            "termpdf": {"ok": True, "status": "available"}}}}
        with patch.object(ui, "_status", return_value=staged) as status:
            available = ui._availability(ui.stage)
            label, _detail, _role = ui._availability_status(
                available[0].get("pdf_preview"), True, ["termpdf"], config=ui.stage)
        self.assertTrue(available[0]["pdf_preview"])
        self.assertEqual(label, "Available")
        status.assert_called_with(ui.stage)

    def test_feature_toggle_preserves_page_while_validation_is_checking(self):
        from renorm_manager_ui import ManagerUI, QueryPending
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("features", "preview")
        ui._async_reads = True
        for identifier in ("pdf_preview", "typst_static_preview",
                           "typst_preview", "document_preview"):
            ui.base_config["features"][identifier] = False
        ui.stage["features"]["pdf_preview"] = True
        ui.validation = {"tools": {"timg": {"ok": True, "status": "available"}}}
        with patch.object(ui, "_read_query", side_effect=QueryPending):
            rows = ui._section_rows()
        pdf = next(row for row in rows
                   if (row.get("payload") or {}).get("id") == "pdf_preview")
        image = next(row for row in rows
                     if (row.get("payload") or {}).get("id") == "image_preview")
        self.assertEqual(pdf["right"], "Checking")
        self.assertEqual(image["right"], "Available")
        self.assertFalse(any("Loading" in block.get("text", "") for block in rows))
        self.assertNotIn(ui._view_key() + (ui._dirty(), ui.config_conflict,
                                           ui._package_search, ui._package_status),
                         ui._rows_cache)

    def test_rapid_feature_toggles_keep_the_newest_state_renderable(self):
        from renorm_manager_ui import ManagerUI, QueryPending
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("features", "preview")
        ui._async_reads = True
        for identifier in ("pdf_preview", "typst_static_preview",
                           "typst_preview", "document_preview"):
            ui.base_config["features"][identifier] = False
        ui.stage["features"]["pdf_preview"] = True
        ui.validation = {"tools": {"timg": {"ok": True, "status": "available"}}}
        with patch.object(ui, "_read_query", side_effect=QueryPending):
            rows = ui._section_rows()
            pdf = next(row for row in rows
                       if (row.get("payload") or {}).get("id") == "pdf_preview")
            self.assertEqual(pdf["right"], "Checking")
            generation = ui._query_generation
            ui._toggle_feature("pdf_preview")
            self.assertGreater(ui._query_generation, generation)
            rows = ui._section_rows()
        pdf = next(row for row in rows
                   if (row.get("payload") or {}).get("id") == "pdf_preview")
        self.assertEqual(pdf["right"], "Off")
        self.assertFalse(any("Loading" in block.get("text", "") for block in rows))

    def test_toggling_a_feature_off_is_immediate(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("features", "preview")
        ui.base_config["features"]["pdf_preview"] = True
        ui.stage["features"]["pdf_preview"] = False
        ui.validation = {"tools": {"termpdf": {"ok": True, "status": "available"}}}
        rows = ui._section_rows()
        pdf = next(row for row in rows
                   if (row.get("payload") or {}).get("id") == "pdf_preview")
        self.assertEqual(pdf["right"], "Off")
        self.assertEqual(pdf["state"], "off")


        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("features", "preview")
        ui.status = {"validation": {
            "features": {"pdf_preview": False, "image_preview": True},
            "components": {},
            "tools": {
                "termpdf": {"ok": False, "error": "requires >= 0.5.0",
                            "status": "incompatible"},
                "timg": {"ok": True, "error": "", "status": "available"},
            },
        }}
        ui._inventory = lambda: {"by_name": {}}
        rows = ui._feature_blocks()
        pdf = next(row for row in rows
                   if (row.get("payload") or {}).get("id") == "pdf_preview")
        self.assertIn("Incompatible: termpdf", pdf["detail"])
        self.assertNotEqual(pdf.get("role"), "warning")
        self.assertEqual(pdf["right"], "Unavailable (incompatible)")
        image = next(row for row in rows
                     if (row.get("payload") or {}).get("id") == "image_preview")
        self.assertNotIn("Unavailable", image["detail"])
        self.assertEqual(image["right"], "Available")
        ui.stage["features"]["pdf_preview"] = False
        pdf = next(row for row in ui._feature_blocks()
                   if (row.get("payload") or {}).get("id") == "pdf_preview")
        self.assertEqual(pdf["state"], "off")
        self.assertEqual(pdf["right"], "Off")
        self.assertNotIn("Incompatible", pdf["detail"])
        typst = next(row for row in ui._feature_blocks()
                     if (row.get("payload") or {}).get("id") == "typst_preview")
        self.assertEqual(typst["right"], "Unavailable (incompatible)")
        self.assertIn("Incompatible: termpdf", typst["detail"])
        self.assertIn("Not checked: tinymist", typst["detail"])

    def test_feature_rows_show_activation_pending_and_concise_reasons(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("features", "preview")
        ui.stage["features"]["pdf_preview"] = True
        ui.stage["features"]["typst_preview"] = True
        ui.status = {"validation": {"features": {}, "components": {}, "tools": {
            "termpdf": {"ok": False, "status": "uninstalled", "target": None,
                        "provider": "private",
                        "alternative": {"ok": True, "source": "shared",
                                        "unverified": False}},
            "tinymist": {"ok": False, "status": "missing", "target": None},
        }}}
        ui._inventory = lambda: {"by_name": {
            "termpdf": {"activation_pending": True},
            "tinymist": {"activation_pending": False},
        }}
        rows = ui._feature_blocks()
        pdf = next(row for row in rows
                   if (row.get("payload") or {}).get("id") == "pdf_preview")
        self.assertEqual(pdf["right"], "Unavailable (not installed)")
        self.assertIn("Missing: termpdf", pdf["detail"])
        self.assertIn("Shared is compatible — switch in Packages", pdf["detail"])
        typst = next(row for row in rows
                     if (row.get("payload") or {}).get("id") == "typst_preview")
        self.assertEqual(typst["right"], "Unavailable (not installed)")
        self.assertIn("Missing: tinymist", typst["detail"])

        ui._inventory = lambda: {"by_name": {}}
        ui.status = {"validation": {"features": {}, "components": {}, "tools": {
            "termpdf": {"ok": False, "status": "incompatible", "target": "/bad"},
            "tinymist": {"ok": False, "status": "missing", "target": None},
        }}}
        typst = next(row for row in ui._feature_blocks()
                     if (row.get("payload") or {}).get("id") == "typst_preview")
        self.assertEqual(typst["right"], "Unavailable (incompatible)")
        self.assertIn("Incompatible: termpdf", typst["detail"])
        self.assertIn("Missing: tinymist", typst["detail"])

    def test_feature_component_and_language_details_show_effective_availability(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.status = {"validation": {
            "features": {},
            "components": {},
            "tools": {
                "termpdf": {"ok": False, "error": "requires >= 0.5.0",
                            "status": "incompatible"},
                "timg": {"ok": True, "error": "", "status": "available"},
                "taplo": {"ok": False, "error": "incompatible version"},
            },
        }}
        ui.stage["features"]["pdf_preview"] = True
        text = "\n".join(block.get("text", "")
                         for block in ui._feature_detail_blocks("pdf_preview"))
        self.assertIn("Unavailable (incompatible)", text)
        self.assertIn("Incompatible: termpdf", text)
        ui.stage["features"]["image_preview"] = True
        text = "\n".join(block.get("text", "")
                         for block in ui._feature_detail_blocks("image_preview"))
        self.assertIn("Available", text)
        ui.stage["features"]["pdf_preview"] = False
        text = "\n".join(block.get("text", "")
                         for block in ui._feature_detail_blocks("pdf_preview"))
        self.assertIn("Off", text)
        self.assertNotIn("Unavailable", text)

        ui.stage["languages"]["toml"] = {"lsp": True, "formatter": True}
        blocks = ui._component_detail_blocks("toml", "formatter")
        text = "\n".join(block.get("text", "") for block in blocks)
        self.assertIn("Unavailable (incompatible)", text)
        self.assertIn("Incompatible: taplo", text)
        toggle = next(block for block in blocks
                      if (block.get("payload") or {}).get("action") == "toggle-component")
        self.assertEqual(toggle["payload"]["role"], "formatter")
        rows = ui._language_detail_blocks("toml")
        formatter = next(row for row in rows
                         if (row.get("payload") or {}).get("role") == "formatter")
        self.assertEqual(formatter["right"], "Unavailable (incompatible)")
        self.assertIn("Incompatible: taplo", formatter["detail"])

    def test_lsp_formatter_backend_and_dependency_are_visible(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("features", "language")
        ui.validation = {"tools": {"clangd": {"ok": True, "status": "available"}}}
        ui.stage["languages"]["c"] = {"lsp": True, "formatter": True}
        ui._toggle_expansion("c")
        rows = ui._feature_blocks()

        def component(language, role):
            return next(row for row in rows
                        if (row.get("payload") or {}).get("kind") == "component"
                        and row["payload"].get("id") == language
                        and row["payload"].get("role") == role)

        formatter = component("c", "formatter")
        self.assertIn("(LSP)", formatter["detail"])
        self.assertNotIn("Unavailable", formatter["detail"])
        self.assertEqual(component("c", "lsp")["detail"], "clangd")

        ui.stage["languages"]["c"]["lsp"] = False
        rows = ui._feature_blocks()
        formatter = component("c", "formatter")
        self.assertIn("Required: C/C++ Language Server is Off", formatter["detail"])
        self.assertNotEqual(formatter.get("role"), "warning")

        latex = next(row for row in rows
                     if (row.get("payload") or {}).get("kind") == "language"
                     and row["payload"].get("id") == "latex")
        self.assertEqual(latex["right"], "3/3 on · not checked")


    def package_record(self, name="texlab", **values):
        record = {
            "name": name, "label": "TexLab", "kind": "package",
            "category": "language-tools", "supported": True,
            "applied_required": False, "staged_required": False,
            "installed": False, "compatible": False, "evidence": False,
            "source": None, "backend": None, "ownership": None,
            "path": None, "version": None, "size": None, "status": "uninstalled",
            "status_label": "Uninstalled", "retained": False,
            "provider": "private", "provider_status": "uninstalled",
            "binding": {"provider": None, "path": None, "ok": False, "error": ""},
            "retained_applied": False, "retained_manual": False,
            "unverified": False, "policy_satisfied": False,
            "policy_pending": False, "activation_pending": False,
            "provider_active": False,
            "actual_provider": None, "planned_provider": None,
            "needs_update": False, "refresh_label": None, "refresh_reason": None,
            "damaged": False, "missing": False, "unused": False,
            "needs_attention": False, "duplicate": False, "error": "",
            "policy": {"configured": "auto", "effective": "auto", "explicit": False,
                       "exception": None, "capabilities": {}, "options": ["auto"]},
            "candidates": [], "runtime_dependencies": [], "dependents": [],
            "features": [], "components": [], "catalog_features": [],
            "catalog_components": [], "used_by": [], "used_by_applied": [],
            "used_by_staged": [],
        }
        record.update(values)
        return record

    def test_package_detail_shows_installed_provider_and_uses_home_path(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        path = self.base / "home/runtime/texlab"
        record = self.package_record(
            installed=True, compatible=True, evidence=True, source="private",
            backend="Mason", ownership="renormterm", path=str(path),
            version="5.26.0", status="installed", status_label="Installed",
            candidates=[{"source": "private", "backend": "Mason",
                         "ownership": "renormterm", "version": "5.26.0",
                         "path": str(path), "ready": True, "active": True}],
            active_candidate={"source": "private", "backend": "Mason",
                              "ownership": "renormterm", "version": "5.26.0",
                              "path": str(path), "ready": True, "active": True})
        ui._inventory = lambda: {"by_name": {"texlab": record}, "packages": [record]}
        ui._planned_provider_for = lambda name: None
        ui.detail = {"kind": "package", "name": "texlab"}
        blocks = ui._detail_blocks()
        rendered = "\n".join(block.get("text", "") for block in blocks)
        rendered += "\n".join(str(cell) for block in blocks
                              if block.get("type") == "table_row"
                              for cell in block.get("cells", []))
        self.assertIn("Installed Providers", rendered)
        self.assertIn("~/runtime/texlab", rendered)
        self.assertFalse(any(block.get("path") for block in blocks))
        actions = [block.get("label") for block in blocks
                   if block.get("type") == "action"]
        self.assertIn("Uninstall Private", actions)
        self.assertNotIn("Uninstall Package", actions)
        self.assertNotIn("Install", actions)

    def test_package_detail_explains_compatible_inactive_provider(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        shared = {"source": "shared", "backend": "External", "ownership": "user",
                  "version": "chktex 1.7.8", "path": "/shared/chktex",
                  "installation": "/shared/chktex", "ready": True, "active": False}
        record = self.package_record(
            name="chktex", label="ChkTeX", installed=True, compatible=True,
            evidence=True, source="shared", backend="External", ownership="user",
            path="/shared/chktex", version="chktex 1.7.8",
            status="activation", status_label="Activation pending",
            activation_pending=True, candidates=[shared],
            policy={"configured": "shared", "effective": "shared", "status": "compatible",
                    "explicit": False, "exception": None,
                    "capabilities": {}, "options": ["shared"]})
        ui._inventory = lambda: {"by_name": {"chktex": record}, "packages": [record]}
        ui.detail = {"kind": "package", "name": "chktex"}
        blocks = ui._detail_blocks()
        text = "\n".join(block.get("text", "") for block in blocks)
        self.assertIn("Activation pending", text)
        self.assertIn("execution binding needs activation", text)
        self.assertNotIn("Repair or install", text)
        activate = next(block for block in blocks
                        if block.get("type") == "action"
                        and block.get("action") == "activate-package")
        self.assertEqual(activate["label"], "Activate")

    def test_package_actions_follow_install_and_repair_state(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._planned_provider_for = lambda name: None
        ui._policy_capabilities = lambda name: {
            "shared": True, "private": True, "shared_backend": True,
            "private_backend": True, "shared_existing": False,
            "private_existing": False, "release": False, "brew": False,
            "apt": True, "mason": True, "brew_available": False, "apt_available": True}
        not_installed = self.package_record(policy={
            "configured": "private", "effective": "unavailable", "explicit": True,
            "exception": None, "capabilities": {"private": True},
            "installable": True, "options": ["private", "shared"]})
        ui._inventory = lambda: {"by_name": {"texlab": not_installed},
                                 "packages": [not_installed]}
        ui.detail = {"kind": "package", "name": "texlab"}
        labels = [block.get("label") for block in ui._detail_blocks()
                  if block.get("type") == "action"]
        self.assertIn("Install Private", labels)
        self.assertNotIn("Install", labels)

        shared_only = self.package_record(
            name="chktex", label="ChkTeX", source="shared", ownership="user",
            installed=True, compatible=True,
            policy={"configured": "shared", "provider": "shared", "explicit": False,
                    "exception": None, "capabilities": {}, "installable": False,
                    "options": ["shared"]})
        ui._inventory = lambda: {"by_name": {"chktex": shared_only},
                                 "packages": [shared_only]}
        ui.detail = {"kind": "package", "name": "chktex"}
        blocks = ui._detail_blocks()
        actions = [block for block in blocks if block.get("type") == "action"]
        self.assertNotIn("Install Private", [block.get("label") for block in actions])
        self.assertFalse(any(block.get("action") == "select-provider"
                             for block in actions))
        self.assertIn("Managed outside RenormTerm",
                      "\n".join(block.get("text", "") for block in blocks))

        missing_release = self.package_record(
            name="typst", label="Typst",
            policy={"configured": "private", "effective": "unavailable",
                    "explicit": True, "exception": None,
                    "capabilities": {"private": True}, "installable": True,
                    "options": ["private", "shared"]})
        ui._inventory = lambda: {"by_name": {"typst": missing_release},
                                 "packages": [missing_release]}
        ui.detail = {"kind": "package", "name": "typst"}
        labels = [block.get("label") for block in ui._detail_blocks()
                  if block.get("type") == "action"]
        self.assertIn("Install Private", labels)
        self.assertNotIn("Install", labels)

        retained = self.package_record(
            installed=True, compatible=True, evidence=True, source="private",
            backend="Mason", ownership="renormterm", path=str(self.base / "p"),
            version="1.0", status="installed", status_label="Installed",
            retained=True, policy_satisfied=True)
        ui.detail = {"kind": "package", "name": "texlab"}
        ui._inventory = lambda: {"by_name": {"texlab": retained},
                                 "packages": [retained]}
        labels = [block.get("label") for block in ui._detail_blocks()
                  if block.get("type") == "action"]
        self.assertNotIn("Uninstall Private", labels)
        self.assertNotIn("Uninstall Package", labels)
        self.assertNotIn("Release Retention", labels)

        damaged = dict(retained, damaged=True, status="damaged",
                       status_label="Damaged", error="declared executable missing")
        ui._inventory = lambda: {"by_name": {"texlab": damaged},
                                 "packages": [damaged]}
        labels = [block.get("label") for block in ui._detail_blocks()
                  if block.get("type") == "action"]
        self.assertIn("Repair", labels)

    def test_package_detail_actions_are_unique_and_consolidated(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._planned_provider_for = lambda name: None

        def blocks_for(record):
            ui._inventory = lambda: {"by_name": {record["name"]: record},
                                     "packages": [record]}
            ui.detail = {"kind": "package", "name": record["name"]}
            return ui._detail_blocks()

        def unique_selectable(blocks):
            selectable = [block for block in blocks if block.get("payload")]
            ids = [ui._block_id(block) for block in selectable]
            self.assertEqual(len(ids), len(set(ids)))
            return selectable

        sections = lambda blocks: [block.get("text") for block in blocks
                                   if block.get("type") == "section"]
        labels = lambda selectable: [block.get("label") for block in selectable
                                     if block.get("type") == "action"]
        provider_ids = lambda selectable: [
            block["payload"]["id"] for block in selectable
            if (block.get("payload") or {}).get("action") == "select-provider"]

        installable = self.package_record(
            name="texlab",
            policy={"configured": "private", "provider": "private",
                    "status": "uninstalled", "explicit": True,
                    "exception": None, "capabilities": {"private": True},
                    "installable": True, "options": ["private", "shared"],
                    "alternative": None})
        blocks = blocks_for(installable)
        selectable = unique_selectable(blocks)
        self.assertEqual(labels(selectable).count("Install Private"), 1)
        self.assertNotIn("Install", labels(selectable))
        self.assertEqual(sorted(provider_ids(selectable)), ["private", "shared"])
        self.assertNotIn("Package Actions", sections(blocks))

        alternative = dict(installable)
        alternative["policy"] = dict(
            installable["policy"],
            alternative={"source": "shared", "ok": True, "unverified": False})
        blocks = blocks_for(alternative)
        selectable = unique_selectable(blocks)
        self.assertNotIn("Switch to Shared", labels(selectable))
        self.assertEqual(provider_ids(selectable).count("shared"), 1)

        switch_only = dict(alternative)
        switch_only["policy"] = dict(alternative["policy"], options=["private"])
        blocks = blocks_for(switch_only)
        selectable = unique_selectable(blocks)
        self.assertEqual(labels(selectable).count("Switch to Shared"), 1)
        self.assertEqual(provider_ids(selectable).count("shared"), 1)

        active = {"source": "private", "backend": "Mason",
                  "ownership": "renormterm", "version": "1.0",
                  "path": str(self.base / "private/texlab"),
                  "installation": str(self.base / "private/texlab"),
                  "ready": True, "active": True, "unverified": False}
        inactive = {"source": "private", "backend": "Mason",
                    "ownership": "renormterm", "version": "0.9",
                    "path": str(self.base / "private/texlab-old"),
                    "installation": str(self.base / "private/texlab-old"),
                    "ready": True, "active": False, "unverified": False}
        shared = {"source": "shared", "backend": "External",
                  "ownership": "user", "version": "1.0",
                  "path": "/shared/texlab", "installation": "/shared/texlab",
                  "ready": True, "active": False, "unverified": False}
        installed = self.package_record(
            name="texlab", installed=True, compatible=False, evidence=True,
            source="private", backend="Mason", ownership="renormterm",
            path=active["path"], version="1.0", status="incompatible",
            status_label="Incompatible", damaged=True,
            error="declared executable missing",
            activation_pending=True, candidates=[active, inactive, shared],
            active_candidate=active,
            policy={"configured": "private", "provider": "private",
                    "status": "incompatible", "explicit": True,
                    "exception": None, "capabilities": {"private": True},
                    "installable": True, "options": ["private", "shared"],
                    "alternative": {"source": "shared", "ok": True,
                                    "unverified": False}})
        blocks = blocks_for(installed)
        selectable = unique_selectable(blocks)
        actions = labels(selectable)
        for label in ("Install Private", "Uninstall Private", "Repair",
                      "Activate", "Remove Copy", "Validate providers", "Back"):
            self.assertEqual(actions.count(label), 1, label)
        self.assertNotIn("Uninstall Package", actions)
        self.assertNotIn("Switch to Shared", actions)
        self.assertNotIn("Package Actions", sections(blocks))
        provider_index = next(i for i, block in enumerate(blocks)
                              if block.get("text") == "Provider")
        uninstall_index = next(i for i, block in enumerate(blocks)
                               if block.get("label") == "Uninstall Private")
        configured_index = next(i for i, block in enumerate(blocks)
                                if block.get("text") == "Configured Provider")
        self.assertTrue(provider_index < uninstall_index < configured_index)
        candidates_index = next(i for i, block in enumerate(blocks)
                                if block.get("text") == "Installed Providers")
        remove_index = next(i for i, block in enumerate(blocks)
                            if block.get("label") == "Remove Copy")
        validation_index = next(i for i, block in enumerate(blocks)
                                if block.get("text") == "Provider Validation")
        self.assertTrue(candidates_index < remove_index < validation_index)

        release = {"source": "private", "backend": "Official Release",
                   "ownership": "renormterm", "version": "0.15.1",
                   "path": str(self.base / "private/typst"),
                   "installation": str(self.base / "private/typst"),
                   "ready": True, "active": True, "unverified": False}
        refresh = self.package_record(
            name="typst", label="Typst", installed=True, compatible=True,
            evidence=True, source="private", backend="Official Release",
            ownership="renormterm", path=release["path"], version="0.15.1",
            status="compatible", status_label="Compatible",
            candidates=[release], active_candidate=release, needs_update=True,
            refresh_label="Redeploy", refresh_reason="Missing pin: redeploy",
            policy={"configured": "private", "provider": "private",
                    "status": "compatible", "explicit": False,
                    "exception": None, "capabilities": {"private": True},
                    "installable": True, "options": ["private", "shared"],
                    "alternative": None})
        blocks = blocks_for(refresh)
        selectable = unique_selectable(blocks)
        actions = labels(selectable)
        self.assertEqual(actions.count("Redeploy"), 1)
        self.assertEqual(actions.count("Uninstall Private"), 1)
        self.assertNotIn("Install Private", actions)
        self.assertNotIn("Package Actions", sections(blocks))
        maintenance_index = next(i for i, block in enumerate(blocks)
                                 if block.get("text") == "Maintenance")
        redeploy_index = next(i for i, block in enumerate(blocks)
                              if block.get("label") == "Redeploy")
        used_by_index = next(i for i, block in enumerate(blocks)
                             if block.get("text") == "Used By")
        self.assertTrue(maintenance_index < redeploy_index < used_by_index)

    def test_package_detail_keyboard_and_mouse_navigation_visit_every_action(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._planned_provider_for = lambda name: None
        ui._screen = FakeScreen(height=180, width=120)
        ui._fill = lambda *args: None
        ui._put = lambda *args, **kwargs: None
        ui._put_line = lambda *args, **kwargs: None
        ui._stage_policy = Mock()
        installable = self.package_record(
            name="texlab",
            policy={"configured": "private", "provider": "private",
                    "status": "uninstalled", "explicit": True,
                    "exception": None, "capabilities": {"private": True},
                    "installable": True, "options": ["private", "shared"],
                    "alternative": None})
        active = {"source": "private", "backend": "Mason",
                  "ownership": "renormterm", "version": "1.0",
                  "path": str(self.base / "private/texlab"),
                  "installation": str(self.base / "private/texlab"),
                  "ready": True, "active": True, "unverified": False}
        inactive = {"source": "private", "backend": "Mason",
                    "ownership": "renormterm", "version": "0.9",
                    "path": str(self.base / "private/texlab-old"),
                    "installation": str(self.base / "private/texlab-old"),
                    "ready": True, "active": False, "unverified": False}
        shared = {"source": "shared", "backend": "External",
                  "ownership": "user", "version": "1.0",
                  "path": "/shared/texlab", "installation": "/shared/texlab",
                  "ready": True, "active": False, "unverified": False}
        damaged = self.package_record(
            name="texlab", installed=True, compatible=False, evidence=True,
            source="private", backend="Mason", ownership="renormterm",
            path=active["path"], version="1.0", status="incompatible",
            status_label="Incompatible", damaged=True,
            error="declared executable missing",
            activation_pending=True, candidates=[active, inactive, shared],
            active_candidate=active,
            policy={"configured": "private", "provider": "private",
                    "status": "incompatible", "explicit": True,
                    "exception": None, "capabilities": {"private": True},
                    "installable": True, "options": ["private", "shared"],
                    "alternative": {"source": "shared", "ok": True,
                                    "unverified": False}})
        for record in (installable, damaged):
            ui._inventory = lambda record=record: {
                "by_name": {record["name"]: record}, "packages": [record]}
            ui.detail = {"kind": "package", "name": record["name"]}
            ui.focus = "content"
            ui._rows_cache.clear()
            ui.views[ui._view_key()] = {"index": 0, "offset": 0}
            blocks = ui._detail_blocks()
            selectable = [index for index, block in enumerate(blocks)
                          if block.get("payload")]
            self.assertGreaterEqual(len(selectable), 4)
            self.assertEqual(blocks[selectable[-1]].get("label"), "Back")

            visited = []
            for expected in selectable:
                ui._handle(curses.KEY_DOWN)
                ui._row_positions = {}
                ui._draw_blocks(0, 0, 120, 180, blocks)
                state = ui._current_state()
                self.assertEqual(state["index"], expected)
                self.assertEqual(state.get("id"), ui._block_id(blocks[expected]))
                visited.append(expected)
            self.assertEqual(visited, selectable)

            for index in selectable:
                ui.views[ui._view_key()] = {"index": 0, "offset": 0}
                ui._row_positions = {}
                ui._draw_blocks(0, 0, 120, 180, blocks)
                y = next(y for y, row in ui._row_positions.items()
                         if row == index)
                ui._review_action_hit = None
                ui._search_hit = None
                ui._status_hit = None
                ui._primary_hits = {}
                ui._tab_hits = {}
                ui._nav_positions = {}
                ui._get_mouse = lambda y=y: (0, 80, y, 0,
                                             curses.BUTTON1_CLICKED)
                ui._mouse()
                ui._draw_blocks(0, 0, 120, 180, blocks)
                state = ui._current_state()
                self.assertEqual(state["index"], index)
                self.assertEqual(state.get("id"), ui._block_id(blocks[index]))

            ui.views[ui._view_key()] = {"index": 0, "offset": 0}
            ui._row_positions = {}
            ui._draw_blocks(0, 0, 120, 180, blocks)
            back = selectable[-1]
            y = next(y for y, row in ui._row_positions.items() if row == back)
            ui._get_mouse = lambda: (0, 80, y, 0, curses.BUTTON1_CLICKED)
            ui._mouse()
            self.assertIsNotNone(ui.detail)
            ui._mouse()
            self.assertIsNone(ui.detail)

    def test_config_apply_reports_workspace_restart_for_language_changes(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.base_config = json.loads(json.dumps(ui.stage))
        ui.stage["languages"]["typst"]["lsp"] = not ui.base_config["languages"]["typst"]["lsp"]
        with patch.object(ui, "_review", return_value=False), \
                patch.object(ui, "_config_plan",
                             return_value=({"output": "ok", "digest": "x"}, None)), \
                patch.object(ui, "_run_plan", return_value=(0, "ok")), \
                patch.object(ui, "_reload_config"), \
                patch.object(ui, "_refresh"), \
                patch.object(ui, "_set_notice") as notice:
            ui._config_review()
        message = notice.call_args.args[0]
        self.assertIn("Restart required", message)
        self.assertIn("detach and reconnect is not enough", message)

    def test_config_apply_does_not_require_restart_for_feature_changes(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.base_config = json.loads(json.dumps(ui.stage))
        ui.stage["features"]["typst_static_preview"] = not ui.base_config["features"]["typst_static_preview"]
        with patch.object(ui, "_review", return_value=False), \
                patch.object(ui, "_config_plan",
                             return_value=({"output": "ok", "digest": "x"}, None)), \
                patch.object(ui, "_run_plan", return_value=(0, "ok")), \
                patch.object(ui, "_reload_config"), \
                patch.object(ui, "_refresh"), \
                patch.object(ui, "_set_notice") as notice:
            ui._config_review()
        self.assertEqual(notice.call_args.args[0], "Configuration applied")

    def test_focused_action_highlights_only_the_actionable_label(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.section = ("maintenance", "diagnostics")
        ui.focus = "content"
        ui.styles = {name: name for name in (
            "body", "title", "hint", "error", "border", "selected", "selected_title",
            "selected_warning", "warning", "success", "button", "button_warning",
            "button_disabled", "configured")}
        ui._screen = FakeScreen()
        ui._fill = lambda *args: None
        seen = []
        ui._put_line = lambda y, x, line, role, width, active=False: seen.append((y, active))
        blocks = [ui._block("action", label="Run Diagnostics", action="diagnostics-run",
                            detail="Run the diagnostic checks."),
                  ui._block("action", label="Validate Runtime",
                            action="diagnostics-recheck",
                            detail="Validate configured dependencies.")]
        ui.views[ui._view_key()] = {"index": 0, "offset": 0}
        ui._draw_blocks(0, 0, 80, 20, blocks)
        self.assertEqual([active for _y, active in seen if active], [True])

    def test_action_buttons_use_padding_and_distinct_states(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        block = ui._block("action", label="Install", button=True, action="install-package")
        lines = ui._display_block(block, 60, False)
        self.assertEqual(lines[0][0][0], ("  Install  ", "button"))
        configured = ui._block("action", label="Private", button=True, configured=True,
                               action="select-provider", right="Configured")
        segments = ui._display_block(configured, 60, False)[0][0]
        self.assertIn("✓ Private", segments[0][0])
        self.assertEqual(segments[0][1], "configured")
        disabled = ui._block("action", label="Shared", button=True, disabled=True,
                             right="Unavailable")
        segments = ui._display_block(disabled, 60, False)[0][0]
        self.assertEqual(segments[0][1], "button_disabled")

    def test_selected_rows_preserve_semantic_colors_and_compact_actions(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        roles = ("body", "selected", "selected_title", "selected_warning",
                 "selected_success", "selected_error", "selected_hint", "success",
                 "warning", "error", "hint", "button", "button_warning",
                 "button_disabled", "configured", "title")
        ui.styles = {name: name for name in roles}
        seen = []
        ui._put = lambda y, x, text, role="body": seen.append(role)
        ui._put_line(0, 0, [("Available", "success"), (" · ", "hint")],
                     "body", 80, active=True)
        self.assertIn("selected_success", seen)
        self.assertIn("selected_hint", seen)

        ui.section = ("maintenance", "diagnostics")
        ui.focus = "content"
        ui._screen = FakeScreen()
        ui._put = lambda *args, **kwargs: None
        ui._put_line = lambda *args, **kwargs: None
        fills = []
        ui._fill = lambda *args: fills.append(args)
        ui.views[ui._view_key()] = {"index": 0, "offset": 0}
        ui._draw_blocks(0, 0, 80, 20, [
            ui._block("action", label="Install", button=True,
                      action="install-package")])
        self.assertEqual(fills, [])

        ui.views[ui._view_key()] = {"index": 0, "offset": 0}
        ui._draw_blocks(0, 0, 80, 20, [
            ui._block("check", label="PDF Preview", right="Available",
                      right_role="success", payload={"kind": "feature",
                                                     "id": "pdf_preview"})])
        self.assertTrue(fills)

    def test_core_inactive_private_copy_exposes_remove_copy(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        private = {"source": "private", "backend": "Official Release",
                   "ownership": "renormterm", "version": "10.3.0",
                   "path": "/runtime/tools/fd/fd", "installation": "/runtime/tools/fd",
                   "ready": True, "active": False, "unverified": False}
        shared = {"source": "shared", "backend": "External", "ownership": "user",
                  "version": "10.3.0", "path": "/shared/fd",
                  "installation": "/shared/fd", "ready": True, "active": True}
        record = self.package_record(
            installed=True, compatible=True, evidence=True, source="shared",
            backend="External", ownership="user", path="/shared/fd",
            version="10.3.0", status="installed", status_label="Installed",
            candidates=[private, shared], active_candidate=shared)
        ui._inventory = lambda: {"by_name": {"fd": record}, "packages": [record]}
        ui.detail = {"kind": "package", "name": "fd"}
        blocks = ui._detail_blocks()
        labels = [block.get("label") for block in blocks
                  if block.get("type") == "action"]
        self.assertIn("Remove Copy", labels)
        self.assertNotIn("Uninstall Private", labels)
        self.assertNotIn("Uninstall Package", labels)
        note = next(block.get("text") for block in blocks
                    if block.get("text", "").startswith("The configured runtime-core"))
        self.assertIn("Inactive Private copies can be removed", note)

    def test_activate_package_uses_the_reviewed_binding_operation(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        with patch.object(ui, "_operation_review") as review:
            ui._run_action({"action": "activate-package", "name": "nvim"})
        review.assert_called_once_with(
            {"kind": "repair", "names": ["nvim"], "activate": True},
            "Activate nvim")

    def test_redeploy_package_routes_through_the_package_repair_operation(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        with patch.object(ui, "_operation_review") as review:
            ui._redeploy_package("typst")
        review.assert_called_once_with(
            {"kind": "repair", "names": ["typst"]}, "Redeploy typst")

    def test_package_detail_hides_redeploy_for_shared_configured_package(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        private = {"source": "private", "backend": "Official Release",
                   "ownership": "renormterm", "version": "0.15.1",
                   "path": str(self.base / "private/typst"),
                   "installation": str(self.base / "private/typst"),
                   "ready": False, "active": False, "unverified": False}
        record = self.package_record(
            name="typst", label="Typst", installed=True, compatible=True,
            evidence=True, source="private", backend="Official Release",
            ownership="renormterm", path=private["path"], version="0.15.1",
            status="compatible", status_label="Compatible", needs_update=True,
            refresh_label="Redeploy", refresh_reason="Missing pin: redeploy",
            provider="shared", candidates=[private], active_candidate=private,
            policy={"configured": "shared", "provider": "shared",
                    "status": "compatible", "explicit": True,
                    "exception": None, "capabilities": {"shared": True},
                    "installable": False, "options": ["shared"]})
        ui._inventory = lambda: {"by_name": {"typst": record}, "packages": [record]}
        ui.detail = {"kind": "package", "name": "typst"}
        labels = [block.get("label") for block in ui._detail_blocks()
                  if block.get("type") == "action"]
        self.assertNotIn("Redeploy", labels)

    def test_remove_package_reviews_the_selected_installation(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        installation = {"source": "private", "backend": "Mason",
                        "installation": "/runtime/mason/packages/texlab"}
        with patch.object(ui, "_operation_review") as review:
            ui._remove_package("texlab", installation)
        review.assert_called_once_with(
            {"kind": "package-uninstall", "name": "texlab",
             "installation": installation}, "Uninstall texlab")

    def test_provider_choice_stages_policy_and_does_not_uninstall(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        shared = {"name": "clangd", "provider": "shared",
                  "target": Path("/shared/clangd"), "status": "compatible",
                  "error": "", "result": {"ok": True, "version": "22.1.0"},
                  "alternative": None, "candidates": []}
        with patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                          side_effect=lambda _self, name, config=None, *, policy=None, **o: shared), \
                patch.object(ui, "_operation_review") as review:
            ui._run_action({"action": "select-provider", "name": "clangd", "id": "shared"})
        self.assertEqual(ui.stage["dependencies"]["overrides"]["clangd"], "shared")
        review.assert_not_called()

    def test_operation_review_reloads_committed_config_and_keeps_unchanged_stage(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.stage["features"]["git"] = True
        changed = renorm_config.load(self.app, self.catalog)
        changed["features"]["git"] = True

        def commit(_value, _title):
            renorm_config.save(self.app, changed)
            return 0, "ok"

        with patch.object(renorm_manager, "build_operation_plan",
                          return_value={"kind": "repair"}), \
                patch.object(ui, "_review", return_value=False), \
                patch.object(ui, "_run_plan", side_effect=commit), \
                patch.object(ui, "_refresh"), \
                patch.object(ui, "_set_notice"):
            ui._operation_review({"kind": "repair", "names": ["typst"]}, "Repair")
        self.assertTrue(ui.base_config["features"]["git"])
        self.assertTrue(ui.stage["features"]["git"])
        self.assertFalse(ui._dirty())

        ui.stage["features"]["git"] = False
        with patch.object(renorm_manager, "build_operation_plan",
                          return_value={"kind": "repair"}), \
                patch.object(ui, "_review", return_value=False), \
                patch.object(ui, "_run_plan", return_value=(0, "ok")), \
                patch.object(ui, "_refresh"), \
                patch.object(ui, "_set_notice"):
            ui._operation_review({"kind": "repair", "names": ["typst"]}, "Repair")
        self.assertFalse(ui.stage["features"]["git"])
        self.assertTrue(ui._dirty())

    def test_operation_review_exposes_the_complete_plan(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        plan = {"kind": "repair", "items": [], "output": "raw execution plan",
                "errors": [], "blockers": []}
        with patch.object(renorm_manager, "build_operation_plan", return_value=plan), \
                patch.object(ui, "_review", return_value=False) as review:
            ui._operation_review({"kind": "repair"}, "Repair")
        full_plan = review.call_args.kwargs["full_plan"]
        self.assertEqual(full_plan(False), "raw execution plan")

    def test_config_review_omits_reused_dependencies_but_keeps_removals(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.stage["features"]["pdf_preview"] = not ui.base_config["features"]["pdf_preview"]
        ui.stage["preset"] = "custom"
        output = ("Reuse: fd, rg\n"
                  "Plan nvim: private release example\n"
                  "Remove unrecorded private tools: old-tool")
        with patch.object(ui, "_config_plan",
                          return_value=({"output": output, "blockers": []}, None)):
            lines = ui._config_review_lines(100)
        text = "\n".join(line for _role, line in lines)
        self.assertNotIn("Reuse Existing Dependencies", text)
        self.assertNotIn("fd, rg", text)
        self.assertIn("Install Dependencies", text)
        self.assertIn("nvim", text)
        self.assertIn("Remove", text)
        self.assertIn("old-tool", text)

    def test_package_uninstall_and_repair_review_lines_show_impact(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        uninstall = maintenance_plan = {
            "kind": "package-uninstall", "name": "taplo", "label": "Taplo",
            "action": "remove",
            "record": {"source": "private", "backend": "Mason",
                       "ownership": "renormterm", "version": "0.10.0"},
            "affected": {"features": [], "components": [
                {"label": "TOML LSP", "enabled_applied": True, "enabled_staged": True},
                {"label": "TOML FORMATTER", "enabled_applied": False,
                 "enabled_staged": False}]},
            "impact": {
                "features": [],
                "components": [
                    {"name": "TOML LSP", "available": False,
                     "available_before": True, "provider": ""},
                    {"name": "TOML FORMATTER", "available": True,
                     "available_before": True, "provider": "Shared External"},
                ],
                "fallback_lost": True,
            },
            "changes": {"features": [], "components": [],
                        "retention": [], "policies": []},
            "remove": [{"kind": "mason", "name": "taplo",
                        "ownership": "renormterm", "path": "/runtime/taplo"}],
            "dependents": [], "retained": [], "notes": [],
            "blockers": [], "errors": [], "conflicts": [],
            "plan_output": "Plan nvim: private release",
            "plan_providers": {"taplo": "private", "unrelated": "shared"},
            "replacement_names": [],
        }
        lines = ui._operation_lines({"kind": "package-uninstall"}, uninstall, 100)
        text = "\n".join(line for _role, line in lines)
        self.assertIn("Availability After Removal", text)
        self.assertIn("TOML LSP becomes unavailable", text)
        self.assertIn("TOML FORMATTER remains available via Shared External", text)
        self.assertIn("Target Providers", text)
        self.assertIn("Remove", text)
        self.assertIn("mason", text)
        self.assertNotIn("Plan nvim", text)
        self.assertNotIn("unrelated", text)
        self.assertIn("Plan nvim", ui._operation_full_plan(uninstall))
        repair = {"kind": "repair", "items": [
            {"name": "taplo", "action": "mason-reinstall",
             "reason": "Mason executable is not ready"}],
            "output": "Plan taplo: private Mason package",
            "install_signature": {
                "actions": {"taplo": "mason", "nvim": "private"},
                "providers": {"taplo": "private", "nvim": "private"},
                "paths": {}, "blockers": [], "execution": {},
                "deployment": {}},
            "blockers": [], "errors": []}
        lines = ui._operation_lines({"kind": "repair"}, repair, 100)
        text = "\n".join(line for _role, line in lines)
        self.assertIn("Repair", text)
        self.assertIn("Install", text)
        self.assertIn("Private (Mason)", text)
        self.assertIn("nvim", text)
        self.assertIn("Required dependency", text)
        self.assertNotIn("mason-reinstall", text)
        self.assertNotIn("Plan taplo", text)
        self.assertIn("Plan taplo", ui._operation_full_plan(repair))

    def test_policy_change_is_part_of_pending_staged_changes(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.stage["dependencies"]["overrides"]["typst"] = "shared"
        ui._after_edit()
        self.assertEqual(ui._pending_changes(), 1)
        self.assertTrue(ui._nav_staged(("packages", "all")))
        with patch.object(ui, "_config_plan", return_value=({"output": "",
                                                             "blockers": []}, None)):
            lines = ui._config_review_lines(100)
        text = "\n".join(line for _role, line in lines)
        self.assertIn("Installation Policy Changes", text)
        self.assertIn("typst", text)


class ManagerPTYTests(unittest.TestCase):
    @staticmethod
    def isolated_environment(base):
        env = dict(os.environ)
        for key, sub in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                         ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                         ("XDG_CACHE_HOME", "cache"), ("XDG_RUNTIME_DIR", "run")):
            path = base / sub
            path.mkdir(parents=True, mode=0o700, exist_ok=True)
            path.chmod(0o700)
            env[key] = str(path)
        env["TERM"] = "xterm-256color"
        env["RENORM_PYTHON"] = sys.executable
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        return env

    @staticmethod
    def wait_for(client, needle, timeout=12):
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            client.drain()
            if needle in client.output:
                return True
            if client.exited():
                return False
            time.sleep(0.05)
        return False

    def test_normal_manage_exits_while_read_only_query_is_pending(self):
        from renorm_test import Frontend
        with TemporaryDirectory() as directory:
            env = self.isolated_environment(Path(directory))
            env["PYTHONPATH"] = str(ROOT / "bin")
            for key in ("ZELLIJ", "ZELLIJ_SESSION_NAME", "ZELLIJ_PANE_ID"):
                env.pop(key, None)
            code = """
import runpy
import sys
from threading import Event
import renorm_maintenance
renorm_maintenance.status = lambda app: Event().wait(60)
sys.argv = [sys.argv[1], 'manage']
runpy.run_path(sys.argv[0], run_name='__main__')
"""
            client = Frontend([sys.executable, "-B", "-c", code, str(ROOT / "bin/renorm")], env)
            try:
                self.assertTrue(self.wait_for(client, b"Loading"))
                import time
                os.write(client.fd, b"q")
                deadline = time.monotonic() + 3
                while not client.exited() and time.monotonic() < deadline:
                    client.drain()
                    time.sleep(0.02)
                self.assertTrue(client.exited(), client.output[-2000:])
                self.assertEqual(client.status, 0)
            finally:
                client.cleanup()

    def test_sgr_mouse_fallback_delivers_both_wheel_directions(self):
        import curses
        if hasattr(curses, "BUTTON5_PRESSED"):
            self.skipTest("curses supplies native wheel-down support")
        from renorm_test import Frontend

        with TemporaryDirectory() as directory:
            env = self.isolated_environment(Path(directory))
            code = """
import curses
from renorm_prompt import MouseInput, wheel_delta
def check(screen):
    mouse = MouseInput(screen)
    mouse.enable(True)
    try:
        return [wheel_delta(mouse.getmouse()[4]) for _ in range(2)
                if mouse.read() == curses.KEY_MOUSE]
    finally:
        mouse.enable(False)
print(curses.wrapper(check), flush=True)
"""
            env["PYTHONPATH"] = str(ROOT / "bin")
            client = Frontend([sys.executable, "-B", "-c", code], env)
            try:
                self.assertTrue(self.wait_for(client, b"?1000h"))
                os.write(client.fd, b"\x1b[<64;4;6M\x1b[<65;4;6M")
                self.assertTrue(self.wait_for(client, b"[-1, 1]"), client.output)
                self.assertIn(b"?1000l", client.output)
                self.assertIn(b"?1006l", client.output)
            finally:
                client.cleanup()

    @unittest.skipUnless(sys.version_info >= (3, 11), "launcher requires Python 3.11+")
    def test_manager_starts_switches_pages_resizes_and_quits(self):
        from renorm_test import Frontend
        import time

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        env = self.isolated_environment(base)
        client = Frontend([sys.executable, "-B", str(ROOT / "bin/renorm"),
                           "manage", "--direct"], env)
        self.addCleanup(client.cleanup)

        self.assertTrue(self.wait_for(client, b"RenormTerm Manager"))
        for key in (b"2", b"3", b"4", b"1"):
            os.write(client.fd, key)
            time.sleep(0.25)
            client.drain()
            self.assertFalse(client.exited())
        import fcntl
        import struct
        import termios
        fcntl.ioctl(client.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 20, 60, 0, 0))
        os.kill(client.pid, __import__("signal").SIGWINCH)
        time.sleep(0.4)
        client.drain()
        self.assertIn(b"Overview", client.output)
        os.write(client.fd, b"q")
        deadline = time.monotonic() + 5
        while not client.exited() and time.monotonic() < deadline:
            time.sleep(0.05)
            client.drain()
        self.assertTrue(client.exited())
        self.assertEqual(client.status, 0)

    @unittest.skipUnless(sys.version_info >= (3, 11), "launcher requires Python 3.11+")
    def test_package_detail_actions_fit_an_80x24_terminal(self):
        from renorm_test import Frontend
        import fcntl
        import signal
        import struct
        import termios
        import time

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        env = self.isolated_environment(base)
        client = Frontend([sys.executable, "-B", str(ROOT / "bin/renorm"),
                           "manage", "--direct"], env)
        self.addCleanup(client.cleanup)
        self.assertTrue(self.wait_for(client, b"View installation details"))
        fcntl.ioctl(client.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        os.kill(client.pid, signal.SIGWINCH)
        time.sleep(0.5)
        client.drain()
        os.write(client.fd, b"3")
        self.assertTrue(self.wait_for(client, b"Search:"))
        client.output = b""
        os.write(client.fd, b"r")
        self.assertTrue(self.wait_for(client, b"Reloaded"))
        self.assertTrue(self.wait_for(client, b"Provider"))
        os.write(client.fd, b"\n")
        self.assertTrue(self.wait_for(client, b"Provider"))
        os.write(client.fd, b"\x1b[F")
        self.assertTrue(self.wait_for(client, b"Back"), client.output)
        self.assertIn(b"Install", client.output)
        os.write(client.fd, b"\x1b")
        time.sleep(0.2)
        os.write(client.fd, b"q")
        deadline = time.monotonic() + 5
        while not client.exited() and time.monotonic() < deadline:
            time.sleep(0.05)
            client.drain()
        self.assertTrue(client.exited())
        self.assertEqual(client.status, 0)

    @unittest.skipUnless(sys.version_info >= (3, 11), "launcher requires Python 3.11+")
    def test_unsaved_exit_can_discard_staged_changes(self):
        from renorm_test import Frontend
        import time

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        env = self.isolated_environment(base)
        client = Frontend([sys.executable, "-B", str(ROOT / "bin/renorm"), "_manager"], env)
        self.addCleanup(client.cleanup)
        self.assertTrue(self.wait_for(client, b"RenormTerm Manager"))
        os.write(client.fd, b"2")
        self.assertTrue(self.wait_for(client, b"Python"))
        os.write(client.fd, b" ")
        self.assertTrue(self.wait_for(client, b"change(s)", 5))
        os.write(client.fd, b"q")
        self.assertTrue(self.wait_for(client, b"Apply changes before closing"))
        self.assertFalse(client.exited())
        os.write(client.fd, b"k")
        time.sleep(0.2)
        os.write(client.fd, b"\n")
        deadline = time.monotonic() + 5
        while not client.exited() and time.monotonic() < deadline:
            time.sleep(0.05)
            client.drain()
        self.assertTrue(client.exited())
        self.assertEqual(client.status, 0)
        self.assertFalse((base / "config/renormterm/config.json").exists())

if __name__ == "__main__":
    unittest.main()
