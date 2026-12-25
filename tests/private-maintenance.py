#!/usr/bin/env python3
"""Focused integration: retained installer writes only authoritative records."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

import renorm_config
import renorm_deps
import renorm_maintenance as maintenance
import renorm_managed
import renorm_private
import renorm_platform
import fixture_host


def load_app():
    loader = SourceFileLoader("renorm_private_fixture", str(ROOT / "bin/renorm_app.py"))
    spec = spec_from_loader(loader.name, loader)
    module = module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


class FakeManager:
    def __init__(self, base):
        self.socket = base / "run/zellij/tmux"
        self.store = base / "state/renormterm/managed"


def fake_tool(path, version="typst 0.15.1"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{version}'\n")
    path.chmod(0o755)
    return path


class PrivateInstallerTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.app = load_app()
        self.addCleanup(lambda: sys.modules.pop("renorm_private_fixture", None))
        self.manager = FakeManager(self.base)
        self.runtime_dir = TemporaryDirectory(
            prefix="rt-private-", dir="/private/tmp" if renorm_platform.DARWIN else "/var/tmp")
        self.addCleanup(self.runtime_dir.cleanup)
        runtime = Path(self.runtime_dir.name).resolve()
        self.patch = patch.multiple(
            self.app,
            HOME=self.base / "home",
            CONFIG=self.base / "config/renormterm",
            DATA=self.base / "data/renormterm",
            STATE=self.base / "state/renormterm",
            CACHE=self.base / "cache/renormterm",
            RUNTIME=runtime,
            RUNTIME_DATA=self.base / "data/renormterm/runtime",
            MANIFEST=self.base / "state/renormterm/deployment.json",
            ENTRY=self.base / "home/.local/bin/renorm",
            host=SimpleNamespace(
                DARWIN=False, LINUX=True, MANAGED=False,
                copy_runtime=renorm_platform.copy_runtime),
            manager=lambda: self.manager,
            paths=lambda: {},
            install_lazy=lambda runtime: None,
            editor_check=lambda *args, **kwargs: None,
        )
        fixture_host.isolate(self, self.base / "home/.local/bin")
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.app.STATE.mkdir(parents=True)
        self.app.RUNTIME_DATA.mkdir(parents=True)
        self.catalog = renorm_config.Catalog(ROOT)
        config = self.catalog.default_config()
        config["features"] = {name: False for name in config["features"]}
        config["languages"] = {name: {role: False for role in roles}
                               for name, roles in config["languages"].items()}
        config["dependencies"]["providers"]["typst"] = "private"
        renorm_config.save(self.app, config)
        self.config = config

    def options(self, **overrides):
        values = dict(
            config_data=json.loads(json.dumps(self.config)), update=False, local=False,
            dry_run=False, mode=None, dep=[], dependency_mode=None, preset=None,
            feature=[], language=[], component=[], archives=None,
            prune_unused_private=False, manager_apply=False, yes=True, pilot=True,
        )
        values.update(overrides)
        return SimpleNamespace(**values)

    def run_install(self, config, remove=()):
        deps = renorm_deps.Dependencies(self.app)
        selected = {"typst": self.app.RUNTIME_DATA / "tools/typst/typst"}
        actions = {"typst": ("private", None)} if "typst" not in remove else {}

        def unpack(_deps, name, target, archive_path=None):
            fake_tool(target / _deps.release_entry(name))
            return target / _deps.release_entry(name)

        def plan(options, refresh=()):
            options.plan_selected = {"typst": "tools/typst/typst"} if actions else {}
            options.plan_paths = dict(options.plan_selected)
            options.plan_actions = {name: method for name, (method, _) in actions.items()}
            options.plan_blockers = []
            options.plan_bindings = {}
            options.plan_binding_changes = []
            options.plan_providers = {"typst": "private"} if actions else {}
            options.plan_deployment = {}
            options.plan_clangd = None
            options.plan_execution = None
            return deps, selected if actions else {}, actions, {"providers": {"typst": "private"}}

        with patch.object(self.app, "manifest", return_value={}), \
                patch.object(self.app, "dependency_plan", side_effect=plan), \
                patch.object(renorm_deps.Dependencies, "unpack", unpack), \
                patch("renorm_deployment.inspect", return_value={
                    "root": str(ROOT), "owner": "checkout", "artifact": None,
                    "artifact_id": None, "registered": False}), \
                patch("renorm_deployment.check_install"), \
                patch("renorm_deployment.revision_info", return_value={
                    "revision": "test", "version": "test", "summary": "test",
                    "dirty": False, "provenance": "checkout"}), \
                patch.object(self.app, "install_shell_hooks", lambda rollback, current=None: []):
            with redirect_stdout(io.StringIO()):
                self.app.install(self.options(config_data=config))

    def test_install_writes_record_not_separate_intent_or_proof(self):
        self.run_install(self.config)
        state = renorm_private.health(self.app, "typst")
        self.assertEqual(state["status"], renorm_private.HEALTHY, state)
        self.assertEqual(state["version"], "typst 0.15.1")
        record = renorm_private.record(self.app, "typst")
        self.assertEqual(record["backend"], renorm_private.BACKEND_RELEASE)
        self.assertEqual(record["pin"], renorm_private.current_pin(
            self.app, "typst", renorm_private.BACKEND_RELEASE))
        self.assertNotIn("provider", record)
        self.assertNotIn("features", record)
        self.assertNotIn("plan", record)
        self.assertIn("content", record)
        self.assertNotIn("files", record)
        self.assertFalse((self.app.RUNTIME_DATA / "tools/typst/.renorm-managed.json").exists())
        self.assertFalse((self.app.RUNTIME_DATA / "dependencies.json").exists())
        self.assertFalse((self.app.RUNTIME_DATA / "commands").exists())
        self.assertFalse((self.app.RUNTIME_DATA / "mason-selected.txt").exists())
        self.assertFalse((self.app.STATE / "dependencies.json").exists())
        self.assertFalse((self.app.STATE / "execution-plan.json").exists())
        self.assertFalse((self.app.STATE / "validation").exists())

    def test_record_health_survives_provider_switch_to_shared(self):
        self.run_install(self.config)
        before = renorm_private.health(self.app, "typst")
        self.config["dependencies"]["providers"]["typst"] = "shared"
        renorm_config.save(self.app, self.config)
        self.assertEqual(renorm_private.health(self.app, "typst"), before)
        # Running the installer without a private action does not rewrite or
        # drop the independent recorded Private installation.
        self.run_install(self.config, remove=("typst",))
        self.assertEqual(renorm_private.health(self.app, "typst"), before)

    def test_record_removed_only_by_explicit_maintenance(self):
        self.run_install(self.config)
        deps = renorm_deps.Dependencies(self.app)
        options = SimpleNamespace(
            config_data=json.loads(json.dumps(self.config)), update=False, local=False,
            dry_run=False, mode=None, dep=[], dependency_mode=None, preset=None,
            feature=[], language=[], component=[], archives=None,
            prune_unused_private=False, manager_apply=False, yes=True, pilot=True,
            removed_private_names=["typst"])
        with patch.object(self.app, "manifest", return_value={}), \
                patch.object(self.app, "dependency_plan", return_value=(
                    deps, {}, {}, {"providers": {"typst": "shared"}})), \
                patch("renorm_deployment.inspect", return_value={
                    "root": str(ROOT), "owner": "checkout", "artifact": None,
                    "artifact_id": None, "registered": False}), \
                patch("renorm_deployment.check_install"), \
                patch("renorm_deployment.revision_info", return_value={
                    "revision": "test", "version": "test", "summary": "test",
                    "dirty": False, "provenance": "checkout"}), \
                patch.object(self.app, "install_shell_hooks", lambda rollback, current=None: []), \
                redirect_stdout(io.StringIO()):
            self.app.install(options)
        self.assertFalse(renorm_private.has_record(self.app, "typst"))
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.RESIDUAL)

    def test_repair_plan_is_independent_of_shared_provider(self):
        self.run_install(self.config)
        config = json.loads(json.dumps(self.config))
        config["dependencies"]["providers"]["typst"] = "shared"
        renorm_config.save(self.app, config)
        entry = self.app.RUNTIME_DATA / "tools/typst/typst"
        entry.write_text("#!/bin/sh\nprintf '%s\\n' 'changed'\n")
        deps = renorm_deps.Dependencies(self.app)
        selected = {"typst": self.app.RUNTIME_DATA / "tools/typst/typst"}

        def plan(options, refresh=()):
            options.plan_selected = {"typst": "tools/typst/typst"}
            options.plan_paths = dict(options.plan_selected)
            options.plan_actions = {"typst": "private"}
            options.plan_blockers = []
            options.plan_bindings = {}
            options.plan_binding_changes = []
            options.plan_providers = {"typst": "private"}
            options.plan_clangd = None
            return deps, selected, {"typst": ("private", None)}, {"providers": {"typst": "shared"}}

        with patch.object(self.app, "dependency_plan", side_effect=plan), \
                patch.object(maintenance, "activity", return_value={
                    "status": "inactive", "sessions": [], "terminals": [],
                    "workspaces": [], "unknown": False}), \
                patch.object(self.app, "install_shell_hooks", lambda rollback, current=None: []):
            plan_result = maintenance.plan_package_repair(
                self.app, ["typst"], config=config)
        self.assertFalse(plan_result["errors"], plan_result)
        self.assertEqual([item["action"] for item in plan_result["items"]],
                         ["private-redeploy"])
        self.assertEqual(plan_result["refresh_private"], [])
        self.assertEqual(renorm_config.load(self.app, self.catalog)["dependencies"]["providers"]["typst"],
                         "shared")
        self.assertEqual(renorm_private.health(self.app, "typst")["reason"], "corrupt")


    def test_uninstall_plan_targets_recorded_private_copy_with_shared_provider(self):
        self.run_install(self.config)
        config = json.loads(json.dumps(self.config))
        config["dependencies"]["providers"]["typst"] = "shared"
        renorm_config.save(self.app, config)
        report = maintenance.inventory(self.app, config)
        record = report["by_name"]["typst"]
        candidate = next(item for item in record["candidates"]
                         if item["source"] == "private")
        installation = maintenance.package_installation(candidate)
        deps = renorm_deps.Dependencies(self.app)
        selected = {}

        def plan(options, refresh=()):
            options.plan_selected = {}
            options.plan_paths = {}
            options.plan_actions = {}
            options.plan_blockers = []
            options.plan_bindings = {}
            options.plan_binding_changes = []
            options.plan_providers = {}
            options.plan_clangd = None
            return deps, selected, {}, {"providers": {"typst": "shared"}}

        extra = self.app.RUNTIME_DATA / "tools/typst/extra-user-file"
        extra.write_text("inside dedicated directory")
        record_before = renorm_private.record_path(self.app).read_bytes()
        with patch.object(self.app, "dependency_plan", side_effect=plan), \
                patch.object(maintenance, "activity", return_value={
                    "status": "inactive", "sessions": [], "terminals": [],
                    "workspaces": [], "unknown": False}), \
                patch.object(self.app, "manifest", return_value={
                    "application_owner": "checkout", "links": {}}), \
                patch("renorm_deployment.inspect", return_value={
                    "root": str(ROOT), "owner": "checkout", "artifact": None,
                    "artifact_id": None, "registered": False}), \
                patch("renorm_deployment.check_install"), \
                patch("renorm_deployment.revision_info", return_value={
                    "revision": "test", "version": "test", "summary": "test",
                    "dirty": False, "provenance": "checkout"}), \
                patch.object(self.app, "install_shell_hooks", lambda rollback, current=None: []):
            plan_result = maintenance.plan_package_uninstall(
                self.app, "typst", config=config, installation=installation)
            self.assertFalse(plan_result["errors"], plan_result)
            self.assertEqual(plan_result["action"], "remove-installation")
            self.assertEqual([item["kind"] for item in plan_result["remove"]], ["private"])
            self.assertEqual(renorm_private.health(self.app, "typst")["reason"], "corrupt")
            maintenance.apply_package_uninstall(self.app, plan_result)
        self.assertFalse((self.app.RUNTIME_DATA / "tools/typst").exists())
        self.assertFalse((self.app.RUNTIME_DATA / "tools/typst/extra-user-file").exists())
        self.assertFalse(renorm_private.has_record(self.app, "typst"))
        self.assertNotEqual(renorm_private.record_path(self.app).read_bytes(), record_before)


    def test_pending_record_is_never_automatically_repaired(self):
        if os.geteuid() == 0:
            self.skipTest("root can read chmod 0 paths")
        self.run_install(self.config)
        root = self.app.RUNTIME_DATA / "tools/typst"
        root.chmod(0)
        self.addCleanup(root.chmod, 0o755)
        record_before = renorm_private.record_path(self.app).read_bytes()
        with patch.object(maintenance, "activity", return_value={
                "status": "inactive", "sessions": [], "terminals": [],
                "workspaces": [], "unknown": False}):
            result = maintenance.plan_package_repair(
                self.app, ["typst"], config=self.config)
        self.assertEqual(result["items"], [])
        self.assertTrue(any("cannot be verified right now" in item
                            for item in result["errors"]), result)
        self.assertEqual(renorm_private.record_path(self.app).read_bytes(), record_before)
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.PENDING)


    def test_install_and_repair_overwrite_dedicated_directory_residual_and_mismatch(self):
        root = renorm_private.expected_location(
            self.app, "typst", renorm_private.BACKEND_RELEASE)
        root.mkdir(parents=True)
        (root / "residual-extra").write_text("unrecorded residue")
        (root / "typst").write_text("#!/bin/sh\nexit 1\n")
        (root / "typst").chmod(0o755)
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.RESIDUAL)
        self.run_install(self.config)
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.HEALTHY)
        self.assertFalse((root / "residual-extra").exists())
        self.assertTrue(renorm_private.has_record(self.app, "typst"))
        # A recorded but content-mismatched directory is also replaceable.
        (root / "extra-after-record").write_text("changed content")
        self.assertEqual(renorm_private.health(self.app, "typst")["reason"], "corrupt")
        self.run_install(self.config)
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.HEALTHY)
        self.assertFalse((root / "extra-after-record").exists())
        self.assertTrue(renorm_private.has_record(self.app, "typst"))

    def test_overall_uninstall_removes_unrecorded_private_mason_without_blocking(self):
        import renorm_deployment
        packages = self.app.RUNTIME_DATA / "mason/packages"
        manual = packages / "manual-mason"
        manual.mkdir(parents=True)
        (manual / "manual").write_text("#!/bin/sh\nexit 0\n")
        (manual / "manual").chmod(0o755)
        self.app.DATA.mkdir(parents=True, exist_ok=True)
        sockets = self.base / "run/sockets"
        sockets.mkdir(parents=True)
        with patch.object(maintenance, "_check_uninstall_roots", return_value=sockets), \
                patch.object(self.app, "manifest", return_value={}), \
                patch.object(self.app, "paths", return_value={}), \
                patch.object(self.app, "owned_link", return_value=False), \
                patch("renorm_deployment.inspect", return_value={
                    "root": str(ROOT), "owner": "checkout", "artifact": None,
                    "artifact_id": None, "registered": False}), \
                patch.object(renorm_managed, "application_cleanup_report", return_value=[]), \
                patch.object(maintenance, "_clean_recovery_allows_directory",
                             return_value=True), \
                patch.object(maintenance, "activity", return_value={
                    "status": "inactive", "sessions": [], "terminals": [],
                    "workspaces": [], "unknown": False}):
            plan = maintenance.plan_uninstall(self.app)
            self.assertEqual(plan["blockers"], [])
            self.assertNotIn("manual_mason", plan)
            self.assertNotIn("private", plan)
            self.assertIn(str(self.app.DATA), {item["path"] for item in plan["items"]})
            maintenance.apply_uninstall(self.app, plan)
        self.assertFalse(manual.exists())
        self.assertFalse(self.app.RUNTIME_DATA.exists())



if __name__ == "__main__":
    unittest.main()
