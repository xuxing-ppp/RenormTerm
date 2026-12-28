#!/usr/bin/env python3
"""Global execution plan and unified pure configuration save tests."""

import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import renorm_activity
import renorm_config
import renorm_deps
import renorm_maintenance
import renorm_manage
import renorm_manager
import renorm_plan
import renorm_private
import renorm_validation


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


def tool(path, version="typst 0.15.1"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{version}'\n")
    path.chmod(0o755)
    return path


class ExecutionPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.app = SimpleNamespace(
            ROOT=ROOT,
            HOME=self.base / "home",
            CONFIG=self.base / "config/renormterm",
            STATE=self.base / "state/renormterm",
            DATA=self.base / "data/renormterm",
            RUNTIME_DATA=self.base / "data/renormterm/runtime",
            CACHE=self.base / "cache/renormterm",
            RUNTIME=self.base / "run",
            ENTRY=self.base / "home/.local/bin/renorm",
            MANIFEST=self.base / "state/renormterm/deployment.json",
            host=SimpleNamespace(DARWIN=False, LINUX=True),
            Manager=FakeManager,
        )
        for path in (self.app.CONFIG, self.app.STATE, self.app.RUNTIME_DATA):
            path.mkdir(parents=True, exist_ok=True)
        self.catalog = renorm_config.Catalog(ROOT)
        self.config = self.catalog.default_config()
        self.config["features"] = {name: False for name in self.config["features"]}
        self.config["features"]["typst_static_preview"] = True
        self.config["languages"] = {
            name: {role: False for role in roles}
            for name, roles in self.config["languages"].items()
        }
        self.config["languages"]["python"]["lsp"] = True
        self.config["dependencies"]["providers"] = {
            name: "shared" for name in self.config["dependencies"]["providers"]
        }
        for name in ("typst", "pyright"):
            self.config["dependencies"]["providers"][name] = "private"
        renorm_config.save(self.app, self.config)
        self.typst = tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        root = self.app.RUNTIME_DATA / "tools/typst"
        records = renorm_private.load(self.app)
        record = renorm_private.capture(
            self.app, "typst", renorm_private.BACKEND_RELEASE, root,
            version="typst 0.15.1")
        renorm_private.save(self.app, renorm_private.set_record(records, "typst", record))
        self.rg = tool(self.base / "shared/rg", "ripgrep 16.0.0")
        self.pyright = tool(
            self.app.RUNTIME_DATA / "mason/bin/pyright-langserver", "pyright 1.1.414")
        self.termpdf = tool(self.app.RUNTIME_DATA / "tools/termpdf/termpdf", "termpdf 0.6.0")
        self.node = tool(self.app.RUNTIME_DATA / "mason/bin/node", "node 24.0.0")
        self.npm = tool(self.app.RUNTIME_DATA / "mason/bin/npm", "npm 11.0.0")
        self.resolved = {
            "typst": (self.typst, "typst 0.15.1"),
            "rg": (self.rg, "ripgrep 16.0.0"),
            "pyright": (self.pyright, "pyright 1.1.414"),
            "node": (self.node, "node 24.0.0"),
            "npm": (self.npm, "npm 11.0.0"),
            "termpdf": (self.termpdf, "termpdf 0.6.0"),
        }

    def resolve(self, deps, name, config=None, policy=None, probe=True,
                recheck=False, exclude=None):
        provider = policy or deps.configured_policy(config, name)
        item = self.resolved.get(name)
        if item is None:
            return {
                "name": name, "provider": provider, "target": None,
                "result": None, "status": "uninstalled",
                "error": f"{name} is not installed", "installable": False,
                "candidates": [], "alternative": None,
            }
        target, version = item
        return {
            "name": name, "provider": provider, "target": target,
            "result": {"ok": True, "version": version, "cached": False},
            "status": "compatible", "error": "", "installable": False,
            "candidates": [{"source": provider, "path": target, "ok": True,
                            "version": version}],
            "alternative": None,
        }

    def generate(self):
        with patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                          side_effect=self.resolve):
            return renorm_plan.generate(self.app)

    def test_private_evidence_is_reused_only_within_one_observation(self):
        deps = renorm_deps.Dependencies(self.app)
        with patch.object(renorm_private, "load", wraps=renorm_private.load) as load, \
                patch.object(renorm_private, "_sha256", wraps=renorm_private._sha256) as digest:
            with deps.observation():
                self.assertEqual(deps.provider_paths("typst", "private"), [self.typst])
                self.assertEqual(deps.private_health("typst")["status"], renorm_private.HEALTHY)
                with patch.object(renorm_deps, "file_digest", side_effect=AssertionError("rehash")):
                    before = renorm_validation.identity(deps, "typst", self.typst)
                self.assertEqual(deps.private_health("typst")["status"], renorm_private.HEALTHY)
                self.assertEqual(load.call_count, 1)
                self.assertEqual(digest.call_count, 1)
            info = self.typst.stat()
            self.typst.write_bytes(self.typst.read_bytes().replace(b"0.15", b"0.14"))
            os.utime(self.typst, ns=(info.st_atime_ns, info.st_mtime_ns))
            with deps.observation():
                self.assertEqual(deps.private_health("typst")["status"], renorm_private.BROKEN)
                self.assertNotEqual(before, renorm_validation.identity(deps, "typst", self.typst))
                self.assertEqual(load.call_count, 2)

    def test_frontend_only_prepares_switches_and_fallback(self):
        manager = object.__new__(renorm_manage.Manager)
        events = []
        manager.ensure_ui = lambda name: events.append(("prepare", name))
        replies = iter([(0, {"next": "other"}), (1, None), (0, None)])
        manager.run_client = lambda name: events.append(("attach", name)) or next(replies)
        self.assertEqual(manager.frontend("first"), 0)
        self.assertEqual(events, [("attach", "first"), ("prepare", "other"),
                                  ("attach", "other"), ("prepare", "first"), ("attach", "first")])

    def test_plan_records_targets_commands_aliases_features_without_old_state(self):
        plan = self.generate()
        self.assertEqual(plan["schema"], renorm_deps.DEPENDENCY_SCHEMA_VERSION)
        self.assertEqual(plan["schema"], 6)
        self.assertEqual(plan["tools"]["typst"]["target"], str(self.typst.absolute()))
        self.assertEqual(plan["tools"]["typst"]["provider"], "private")
        self.assertTrue(plan["tools"]["typst"]["available"])
        self.assertTrue(plan["tools"]["typst"]["identity"].startswith("private|"))
        self.assertEqual(plan["commands"]["typst"]["target"], str(self.typst.absolute()))
        self.assertEqual(plan["commands"]["typst"]["entry"],
                         str(renorm_plan.commands_dir(self.app) / "typst"))
        self.assertIn("pyright-langserver", plan["aliases"])
        self.assertEqual(plan["aliases"]["pyright-langserver"]["target"],
                         str(self.pyright.absolute()))
        self.assertTrue(plan["features"]["typst_static_preview"])
        self.assertFalse(plan["features"]["pdf_preview"])
        self.assertTrue(plan["components"]["python"]["lsp"])
        self.assertFalse(plan["components"]["python"]["formatter"])
        self.assertEqual(plan["configured_features"], self.config["features"])
        self.assertEqual(plan["configured_components"], self.config["languages"])
        self.assertFalse(plan["tools"]["fd"]["available"])
        self.assertIn("fd", plan["reasons"])
        # Generating is pure: no plan, wrappers, old runtime selection, commands
        # or config-level validation status are written.
        self.assertFalse(renorm_plan.plan_path(self.app).exists())
        self.assertFalse(renorm_plan.commands_dir(self.app).exists())
        self.assertFalse((self.app.RUNTIME_DATA / "dependencies.json").exists())
        self.assertFalse((self.app.RUNTIME_DATA / "commands").exists())
        self.assertFalse((self.app.STATE / "validation").exists())

    def test_plan_ignores_dependencies_that_do_not_apply_to_the_platform(self):
        import renorm_platform
        with patch.object(renorm_platform, "DARWIN", True):
            plan = self.generate()
        for name in ("gio", "systemctl", "systemd-run", "timg"):
            self.assertNotIn(name, plan["tools"])
        self.assertIn("typst", plan["tools"])

    def test_materialized_plan_consumers_ignore_config_and_target_changes(self):
        plan = self.generate()
        renorm_plan.materialize(self.app, plan)
        self.assertEqual(renorm_plan.plan_path(self.app).stat().st_mode & 0o077, 0)
        entry = renorm_plan.command(self.app, "typst")
        self.assertEqual(Path(entry), renorm_plan.commands_dir(self.app) / "typst")
        output = subprocess.run([entry], capture_output=True, text=True, check=False)
        self.assertEqual(output.returncode, 0)
        self.assertEqual(output.stdout.strip(), "typst 0.15.1")
        plan_before = renorm_plan.plan_path(self.app).read_bytes()
        # Change configuration to another Provider and make any re-resolution
        # impossible; the active plan remains the only consumer source.
        changed = json.loads(json.dumps(self.config))
        changed["dependencies"]["providers"]["typst"] = "shared"
        renorm_config.save(self.app, changed)
        with patch.object(renorm_deps.Dependencies, "resolve",
                          side_effect=AssertionError("consumer re-resolved dependencies")):
            self.assertEqual(renorm_plan.command(self.app, "typst"), entry)
        self.assertEqual(renorm_plan.plan_path(self.app).read_bytes(), plan_before)
        # External target disappearance fails the fixed wrapper; no re-probe,
        # no switch and no plan rewrite.
        self.typst.unlink()
        failed = subprocess.run([entry], capture_output=True, text=True, check=False)
        self.assertEqual(failed.returncode, 127)
        self.assertIn("unavailable", failed.stderr)
        self.assertEqual(renorm_plan.plan_path(self.app).read_bytes(), plan_before)

    def test_ensure_generates_when_idle_joins_active_and_refuses_bad_active_plan(self):
        inactive = {"status": "inactive", "sessions": [], "terminals": [],
                    "workspaces": [], "unknown": False}
        active = {"status": "active", "sessions": ["rt-active"], "terminals": [],
                  "workspaces": [{"session": "rt-active", "path": "/tmp/rt-active"}],
                  "unknown": False}
        unknown = {"status": "unknown", "sessions": [], "terminals": [],
                   "workspaces": [], "unknown": True,
                   "evidence": ["owned socket unreadable"]}
        with patch.object(renorm_activity, "activity", return_value=inactive), \
                patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                             side_effect=self.resolve) as resolve:
            plan = renorm_plan.ensure(self.app)
            self.assertEqual(resolve.call_count, len(renorm_deps.platform_tools(self.catalog.tool_names())))
        self.assertEqual(renorm_plan.load_plan(self.app), plan)
        before = renorm_plan.plan_path(self.app).read_bytes()
        with patch.object(renorm_activity, "activity", return_value=active), \
                patch.object(renorm_plan, "generate",
                             side_effect=AssertionError("active join regenerated plan")):
            joined = renorm_plan.ensure(self.app)
        self.assertEqual(joined, plan)
        self.assertEqual(renorm_plan.plan_path(self.app).read_bytes(), before)
        # Active runtime with missing or corrupt plan refuses and preserves it.
        renorm_plan.plan_path(self.app).unlink()
        with patch.object(renorm_activity, "activity", return_value=active):
            with self.assertRaisesRegex(renorm_plan.PlanError, "missing"):
                renorm_plan.ensure(self.app)
        self.assertFalse(renorm_plan.plan_path(self.app).exists())
        corrupt = b"{not json"
        renorm_plan.plan_path(self.app).write_bytes(corrupt)
        with patch.object(renorm_activity, "activity", return_value=active):
            with self.assertRaisesRegex(renorm_plan.PlanError, "missing, corrupt or incompatible"):
                renorm_plan.ensure(self.app)
        self.assertEqual(renorm_plan.plan_path(self.app).read_bytes(), corrupt)
        # Unknown activity cannot confirm idle and never overwrites the plan.
        with patch.object(renorm_activity, "activity", return_value=unknown):
            with self.assertRaisesRegex(renorm_plan.PlanError, "Cannot confirm"):
                renorm_plan.ensure(self.app)
        self.assertEqual(renorm_plan.plan_path(self.app).read_bytes(), corrupt)
        # Confirmed idle overwrites leftover corrupt runtime artifact.
        with patch.object(renorm_activity, "activity", return_value=inactive), \
                patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                             side_effect=self.resolve):
            rebuilt = renorm_plan.ensure(self.app)
        self.assertEqual(renorm_plan.load_plan(self.app), rebuilt)
        self.assertNotEqual(renorm_plan.plan_path(self.app).read_bytes(), corrupt)

    def test_plan_format_strict_and_removed_runtime_selection_rejected_read_only(self):
        plan = self.generate()
        renorm_plan.materialize(self.app, plan)
        path = renorm_plan.plan_path(self.app)
        good = path.read_bytes()
        for bad in (
            json.dumps(dict(plan, schema=5)),
            json.dumps(dict(plan, platform="darwin")),
            json.dumps(dict(plan, commands=dict(plan["commands"], rg=dict(
                plan["commands"]["rg"], target="/other/rg")))),
            json.dumps(dict(plan, extra=True)),
            json.dumps(dict(plan, tools={})),
            "{broken",
        ):
            path.write_text(bad)
            before = path.read_bytes()
            with self.assertRaises(renorm_plan.PlanError):
                renorm_plan.load_plan(self.app)
            self.assertEqual(path.read_bytes(), before)
        path.write_bytes(good)
        target = self.base / "outside-plan.json"
        target.write_bytes(good)
        path.unlink()
        path.symlink_to(target)
        with self.assertRaises(renorm_plan.PlanError):
            renorm_plan.load_plan(self.app)
        path.unlink()
        path.write_bytes(good)
        legacy = self.app.RUNTIME_DATA / "dependencies.json"
        legacy.write_text(json.dumps({"schema": 5, "selected": {"typst": "tools/typst/typst"}}))
        legacy_before = legacy.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "removed runtime selection"):
            renorm_deps.require_current_schema(self.app)
        self.assertEqual(legacy.read_bytes(), legacy_before)
        self.assertEqual(path.read_bytes(), good)

    def test_lua_features_consume_plan_only(self):
        nvim = shutil.which("nvim")
        if not nvim:
            self.skipTest("Neovim is not installed")
        plan = self.generate()
        renorm_plan.materialize(self.app, plan)
        changed = json.loads(json.dumps(self.config))
        changed["features"]["typst_preview"] = False
        changed["dependencies"]["providers"]["typst"] = "shared"
        renorm_config.save(self.app, changed)
        script = (
            "lua local f=require('renorm.features'); "
            "assert(f.enabled('typst_static_preview') == true); "
            "assert(f.enabled('pdf_preview') == false); "
            "assert(f.language('python','lsp') == true); "
            "assert(f.language('python','formatter') == false); "
            "assert(f.executable('typst') ~= nil); "
            "assert(f.executable('fd') == nil); "
            "vim.fn.writefile({'PLAN_LUA_OK'}, vim.env.PLAN_MARKER)"
        )
        marker = self.base / "lua-plan-ok"
        env = dict(os.environ, RENORM_PLAN=str(renorm_plan.plan_path(self.app)),
                   RENORM_ROOT=str(ROOT), RENORM_STATE=str(self.app.STATE),
                   RENORM_DATA=str(self.app.RUNTIME_DATA),
                   PLAN_MARKER=str(marker))
        result = subprocess.run(
            [nvim, "--headless", "-u", "NONE",
             "--cmd", f"set runtimepath+={ROOT / 'config/nvim'}",
             "-c", script, "-c", "qa"],
            env=env, capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(marker.read_text().strip(), "PLAN_LUA_OK")

    def test_unified_pure_config_save_core_and_cli_noop_without_install(self):
        inactive = {"status": "inactive", "sessions": [], "terminals": [],
                    "workspaces": [], "unknown": False}
        active = {"status": "active", "sessions": ["rt-active"], "terminals": [],
                  "workspaces": [{"session": "rt-active", "path": "/tmp/rt-active"}],
                  "unknown": False}
        changed = json.loads(json.dumps(self.config))
        changed["features"]["persistent_terminals"] = True
        changed["dependencies"]["providers"]["typst"] = "shared"
        with patch.object(renorm_maintenance, "activity", return_value=inactive), \
                patch.object(renorm_maintenance, "install",
                             side_effect=AssertionError("pure config entered installer")):
            self.assertEqual(renorm_manager.save_configuration(self.app, changed), 0)
        saved = renorm_config.load(self.app, self.catalog)
        self.assertEqual(saved, self.catalog.normalized(changed))
        self.assertFalse((self.app.RUNTIME_DATA / "dependencies.json").exists())
        self.assertFalse((self.app.RUNTIME_DATA / "commands").exists())
        self.assertFalse(renorm_plan.plan_path(self.app).exists())
        before = renorm_config.snapshot(self.app)
        # Repeating the same values is a no-op even while work is active.
        with patch.object(renorm_maintenance, "activity", return_value=active):
            self.assertEqual(renorm_manager.save_configuration(self.app, changed), 0)
        self.assertEqual(renorm_config.snapshot(self.app), before)
        # A real change while active is rejected before saving.
        other = json.loads(json.dumps(changed))
        other["features"]["persistent_terminals"] = False
        with patch.object(renorm_maintenance, "activity", return_value=active):
            with self.assertRaisesRegex(RuntimeError, "Close running"):
                renorm_manager.save_configuration(self.app, other)
        self.assertEqual(renorm_config.snapshot(self.app), before)
        # CLI existing-install pure config edits use the same core and no-op.
        env = dict(os.environ)
        env.update({
            "HOME": str(self.app.HOME),
            "XDG_CONFIG_HOME": str(self.app.CONFIG.parent),
            "XDG_DATA_HOME": str(self.app.DATA.parent),
            "XDG_STATE_HOME": str(self.app.STATE.parent),
            "XDG_CACHE_HOME": str(self.app.CACHE.parent),
            "XDG_RUNTIME_DIR": str(self.app.RUNTIME),
            "RENORM_PYTHON": sys.executable,
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self.app.RUNTIME.mkdir(parents=True, exist_ok=True)
        command = [str(ROOT / "bin/renorm"), "manage", "install",
                   "--feature", "persistent_terminals=off",
                   "--dep", "typst=private"]
        first = subprocess.run(command, env=env, capture_output=True, text=True,
                               timeout=60, check=False)
        self.assertEqual(first.returncode, 0, first.stderr)
        after_cli = renorm_config.load(self.app, self.catalog)
        self.assertFalse(after_cli["features"]["persistent_terminals"])
        self.assertEqual(after_cli["dependencies"]["providers"]["typst"], "private")
        self.assertEqual(after_cli["python"], self.config["python"])
        self.assertFalse((self.app.RUNTIME_DATA / "dependencies.json").exists())
        self.assertFalse((self.app.RUNTIME_DATA / "commands").exists())
        self.assertFalse(renorm_plan.plan_path(self.app).exists())
        self.assertFalse((self.app.STATE / "validation").exists())
        snapshot = renorm_config.snapshot(self.app)
        repeat = subprocess.run(command, env=env, capture_output=True, text=True,
                                timeout=60, check=False)
        self.assertEqual(repeat.returncode, 0, repeat.stderr)
        self.assertEqual(renorm_config.snapshot(self.app), snapshot)
        # Python set to the same value is also a no-op.
        python = subprocess.run(
            [str(ROOT / "bin/renorm"), "manage", "python", "--set", "auto"],
            env=env, capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(python.returncode, 0, python.stderr)
        self.assertEqual(renorm_config.snapshot(self.app), snapshot)


    def test_full_doctor_uses_verified_nvim_and_fails_with_pending_journal(self):
        import renorm_app
        import renorm_install
        from contextlib import redirect_stdout
        import io

        for name in ("lazy", "site"):
            (self.app.RUNTIME_DATA / name).mkdir()
        self.app.manifest = lambda: {}
        context = renorm_maintenance.Context(self.app)
        context.required_names = {"nvim"}
        context.required_mason = set()
        nvim = tool(self.base / "shared/nvim")
        plan = {"tools": {"nvim": {"available": True, "target": str(nvim)}}}
        with patch.multiple(renorm_app, RUNTIME_DATA=self.app.RUNTIME_DATA, STATE=self.app.STATE,
                            CONFIG=self.app.CONFIG, MANIFEST=self.app.MANIFEST), \
                patch.object(renorm_app.host, "diagnose_processes", return_value=set()), \
                patch.object(renorm_app.host, "DARWIN", False), \
                patch.object(renorm_app, "editor_check") as check, \
                patch.object(renorm_maintenance, "python_status", return_value={
                    "effective": {"path": sys.executable, "source": "auto", "backend": "External", "version": sys.version}}), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(renorm_app._doctor(context, True, plan=plan), 0)
            check.assert_called_once_with(self.app.RUNTIME_DATA, nvim=nvim)
            check.reset_mock()
            renorm_install.journal_path(self.app).write_text("{broken")
            self.assertEqual(renorm_app._doctor(context, True, plan=plan), 1)
            check.assert_not_called()

    def test_runtime_start_holds_lock_and_never_retries_unlocked(self):
        self.app.manifest = lambda: {}
        fd = os.open(self.app.STATE, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        calls = []

        def validate(command):
            with self.assertRaises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            calls.append(command)
            raise RuntimeError("failed validation")

        self.app.startup_validation = validate
        with patch.object(sys.stdin, "isatty", return_value=False):
            for command in ("workspace", "browse"):
                with self.assertRaisesRegex(RuntimeError, "failed validation"):
                    with renorm_manage.runtime_start(self.app, command):
                        self.fail("started without validation")
        self.assertEqual(calls, ["workspace", "browse"])
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_workspace_rejects_missing_core_and_legacy_runtime_before_publish(self):
        with patch.object(renorm_activity, "activity", return_value={"status": "inactive"}), \
                patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                             side_effect=self.resolve):
            with self.assertRaisesRegex(renorm_plan.PlanError, "fd: fd is not installed"):
                renorm_plan.ensure(self.app, command="workspace")
            legacy = self.app.RUNTIME_DATA / "dependencies.json"
            legacy.write_text("{}")
            with self.assertRaisesRegex(RuntimeError, "removed runtime selection"):
                renorm_plan.ensure(self.app, command="workspace")
            self.assertEqual(legacy.read_text(), "{}")
        self.assertFalse(renorm_plan.plan_path(self.app).exists())

    def test_timed_out_probe_is_not_cached_as_compatible_or_retried_immediately(self):
        deps = renorm_deps.Dependencies(self.app)
        with patch.object(renorm_validation, "_behavioral_probe") as factory:
            probe = factory.return_value
            probe.side_effect = subprocess.TimeoutExpired(["rg"], 1)
            result = deps.candidate_evidence("rg", self.rg)
            self.assertFalse(result["ok"])
            self.assertIn("timed out", result["error"])
            probe.assert_called_once()
            self.assertIsNone(renorm_validation.cached_candidate(deps, "rg", self.rg))

    def test_plan_commands_are_never_shared_candidates(self):
        renorm_plan.materialize(self.app, self.generate())
        with patch.dict(os.environ, PATH=os.pathsep.join(
                map(str, (renorm_plan.commands_dir(self.app), self.rg.parent)))):
            deps = renorm_deps.Dependencies(self.app)
            self.assertEqual(next(deps.shared_candidates("rg")), self.rg)

    def test_open_generates_plan_before_project_discovery_and_first_ui_start(self):
        manager = renorm_manage.Manager(SimpleNamespace(
            STATE=self.app.STATE, ROOT=ROOT,
            zellij_env=lambda make=False: {"ZELLIJ_SOCKET_DIR": str(self.base / "sockets")}))
        calls = []
        plan_path = renorm_plan.plan_path(self.app)

        def preflight(command):
            calls.append(("preflight", command, plan_path.exists()))
            renorm_plan.materialize(self.app, self.generate())

        manager.app.startup_validation = preflight
        manager.project_for = lambda directory, opening=False: (
            calls.append(("project_for", opening, plan_path.exists())), "workspace")[1]
        manager.origin = lambda: ""
        manager._prepare_ui = lambda name: (
            calls.append(("prepare_ui", name, plan_path.exists())), None)[1]
        manager.frontend = lambda name: (
            calls.append(("frontend", name, plan_path.exists())), 0)[1]
        env = {key: value for key, value in os.environ.items()
               if key not in ("ZELLIJ", "TMUX")}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(manager.open(self.base / "new-project"), 0)
        self.assertEqual(calls, [
            ("preflight", "workspace", False),
            ("project_for", True, True),
            ("prepare_ui", "workspace", True),
            ("frontend", "workspace", True),
        ])
        self.assertIsNotNone(renorm_plan.load_plan(self.app))



if __name__ == "__main__":
    unittest.main()
