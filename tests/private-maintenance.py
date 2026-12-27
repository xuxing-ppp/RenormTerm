#!/usr/bin/env python3
"""Reviewed Install, Repair and Uninstall for existing Private installations."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import renorm_config
import renorm_deps
import renorm_install as installer
import renorm_maintenance as maintenance
import renorm_managed
import renorm_manager
import renorm_platform
import renorm_private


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


def write_tool(path, version="tool 1.0"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{version}'\n")
    path.chmod(0o755)
    return path


class PackageOperationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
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
            Manager=FakeManager,
            host=SimpleNamespace(DARWIN=False, LINUX=True,
                                 copy_runtime=renorm_platform.copy_runtime),
        )
        for directory in (self.app.CONFIG, self.app.STATE, self.app.CACHE,
                          self.app.RUNTIME, self.app.RUNTIME_DATA):
            directory.mkdir(parents=True, exist_ok=True)
        (self.app.RUNTIME_DATA / "unrelated.txt").write_text("keep runtime data")
        self.app.relocate_links = lambda stage: None
        self.app.editor_env = lambda runtime: dict(os.environ, RENORM_DATA=str(runtime))
        self.app.editor_check = lambda *args, **kwargs: None
        self.catalog = renorm_config.Catalog(ROOT)
        self.config = self.catalog.default_config()
        renorm_config.save(self.app, self.config)
        self.unpacks = []
        self.editor_calls = []
        self.shared_bin = self.base / "shared-bin"
        self.shared_nvim = write_tool(self.shared_bin / "nvim", "NVIM v0.13.0")
        path_patch = patch.dict(os.environ, {
            "PATH": str(self.shared_bin) + os.pathsep + os.environ.get("PATH", "")})
        path_patch.start()
        self.addCleanup(path_patch.stop)

        def unpack(deps, name, target, archive_path=None):
            self.unpacks.append(name)
            target.mkdir()
            write_tool(target / deps.release_entry(name), f"{name} 1.0")
            (target / "LICENSE").write_text("fixture license")
            return target

        def check(deps, name, path, env=None):
            return f"{name} 1.0", ""

        patches = [
            patch.object(renorm_deps.Dependencies, "unpack", new=unpack),
            patch.object(renorm_deps.Dependencies, "check", new=check),
            patch.object(maintenance, "activity", side_effect=lambda app: inactive()),
            patch.object(installer, "host", SimpleNamespace(DARWIN=False, LINUX=True)),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def save_config(self, config):
        renorm_config.save(self.app, config)
        self.config = config

    def seed_release(self, name, version=None):
        root = renorm_private.expected_location(
            self.app, name, renorm_private.BACKEND_RELEASE)
        write_tool(root / name, version or f"{name} 1.0")
        (root / "LICENSE").write_text("fixture license")
        records = renorm_private.load(self.app)
        record = renorm_private.capture(
            self.app, name, renorm_private.BACKEND_RELEASE, root,
            version=version or f"{name} 1.0")
        renorm_private.save(self.app, renorm_private.set_record(records, name, record))
        return root

    def install_plan(self, names, **kwargs):
        return maintenance.plan_package_install(self.app, names, **kwargs)

    def repair_plan(self, names, **kwargs):
        return maintenance.plan_package_repair(self.app, names, **kwargs)

    def uninstall_plan(self, name):
        return maintenance.plan_package_uninstall(self.app, name)

    def apply(self, plan):
        with redirect_stdout(io.StringIO()):
            return maintenance.apply_package_plan(self.app, plan)

    def assert_no_transaction(self):
        self.assertFalse(installer.transaction_pending(self.app))
        self.assertEqual([path.name for path in self.app.DATA.iterdir()
                          if path.name.startswith(installer.ROOT_PREFIX)], [])

    def test_clean_keeps_starter_before_first_launch_and_never_targets_personal_plugins(self):
        self.app.manifest = lambda: {}
        seed = self.app.RUNTIME_DATA / "lazy/mini.pairs"
        personal = self.app.DATA / "editor/lazy/mini.pairs"
        for path in (seed, personal):
            (path / ".git").mkdir(parents=True)

        def candidates():
            return {item["path"] for item in maintenance._build_clean_plan(self.app, inactive())["items"]}

        self.assertNotIn(str(seed), candidates())
        (self.app.CONFIG / "editor").mkdir()
        items = candidates()
        self.assertIn(str(seed), items)
        self.assertNotIn(str(personal), items)

    def test_install_requires_missing_record_and_overwrites_residual_directory(self):
        config = json.loads(json.dumps(self.config))
        config["dependencies"]["providers"]["typst"] = "shared"
        self.save_config(config)
        config_before = renorm_config.snapshot(self.app)
        root = renorm_private.expected_location(
            self.app, "typst", renorm_private.BACKEND_RELEASE)
        root.mkdir(parents=True)
        (root / "residual").write_text("unrecorded content")
        (root / "typst").write_text("#!/bin/sh\nexit 1\n")
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.RESIDUAL)
        plan = self.install_plan(["typst"])
        self.assertEqual(plan["kind"], "install")
        self.assertEqual(plan["blockers"], [])
        item = next(item for item in plan["items"] if item["name"] == "typst")
        self.assertEqual(item["action"], "install")
        self.assertEqual(item["provider"], "private")
        self.assertFalse(item["additional"])
        self.assertEqual(plan["additional"], [])
        self.assertIn("Installation plan: install typst", installer.format_plan(plan))
        self.apply(plan)
        state = renorm_private.health(self.app, "typst")
        self.assertEqual(state["status"], renorm_private.HEALTHY, state)
        self.assertEqual(state["version"], "typst 1.0")
        self.assertTrue((root / "typst").is_file())
        self.assertFalse((root / "residual").exists())
        self.assertEqual((self.app.RUNTIME_DATA / "unrelated.txt").read_text(),
                         "keep runtime data")
        self.assertEqual(renorm_config.snapshot(self.app), config_before)
        self.assert_no_transaction()
        # Healthy or broken records are never overwritten by Install.
        healthy = self.install_plan(["typst"])
        self.assertTrue(any("already installed" in blocker for blocker in healthy["blockers"]))
        with self.assertRaisesRegex(RuntimeError, "already installed|blocked"):
            self.apply(healthy)
        (root / "extra").write_text("changed")
        self.assertEqual(renorm_private.health(self.app, "typst")["reason"], "corrupt")
        before_record = renorm_private.record_path(self.app).read_bytes()
        broken = self.install_plan(["typst"])
        self.assertTrue(any("use Repair" in blocker for blocker in broken["blockers"]))
        with self.assertRaises(RuntimeError):
            self.apply(broken)
        self.assertEqual(renorm_private.record_path(self.app).read_bytes(), before_record)
        self.assertTrue((root / "extra").exists())
        self.assertEqual(renorm_config.snapshot(self.app), config_before)

    def test_repair_only_broken_records_and_replaces_whole_dedicated_directory(self):
        config = json.loads(json.dumps(self.config))
        config["dependencies"]["providers"]["typst"] = "shared"
        self.save_config(config)
        config_before = renorm_config.snapshot(self.app)
        no_record = self.repair_plan(["typst"])
        self.assertTrue(any("no recorded Private installation" in blocker
                            for blocker in no_record["blockers"]))
        with self.assertRaises(RuntimeError):
            self.apply(no_record)
        root = self.seed_release("typst")
        healthy = self.repair_plan(["typst"])
        self.assertTrue(any("healthy; no Repair" in blocker
                            for blocker in healthy["blockers"]))
        with self.assertRaises(RuntimeError):
            self.apply(healthy)
        (root / "typst").write_text("#!/bin/sh\nexit 1\n")
        (root / "extra").write_text("unexpected")
        self.assertEqual(renorm_private.health(self.app, "typst")["reason"], "corrupt")
        plan = self.repair_plan(["typst"])
        self.assertEqual(plan["blockers"], [])
        item = next(item for item in plan["items"] if item["name"] == "typst")
        self.assertEqual(item["action"], "repair")
        self.assertEqual(item["provider"], "private")
        self.assertEqual(renorm_private.record(self.app, "typst")["version"], "typst 1.0")
        self.assertIn("repair typst", installer.format_plan(plan))
        self.apply(plan)
        state = renorm_private.health(self.app, "typst")
        self.assertEqual(state["status"], renorm_private.HEALTHY, state)
        self.assertTrue((root / "typst").is_file())
        self.assertFalse((root / "extra").exists())
        self.assertEqual(renorm_config.snapshot(self.app), config_before)
        self.assert_no_transaction()
        # Missing dedicated directory on a recorded package is repairable.
        import shutil
        shutil.rmtree(root)
        self.assertEqual(renorm_private.health(self.app, "typst")["reason"], "missing")
        missing = self.repair_plan(["typst"])
        self.assertEqual(missing["blockers"], [])
        self.apply(missing)
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.HEALTHY)

    def test_repair_failure_preserves_previous_installation_and_records(self):
        root = self.seed_release("typst")
        (root / "typst").write_text("#!/bin/sh\nexit 1\n")
        (root / "extra").write_text("previous broken evidence")
        self.seed_release("zellij")
        unrelated_before = renorm_private.record(self.app, "zellij")
        record_before = renorm_private.record_path(self.app).read_bytes()
        config_before = renorm_config.snapshot(self.app)
        plan = self.repair_plan(["typst"])
        self.assertEqual(plan["blockers"], [])
        with patch.object(renorm_deps.Dependencies, "check",
                          new=lambda deps, name, path, env=None: ("typst", "invalid content")):
            with self.assertRaisesRegex(installer.InstallError, "invalid content"):
                self.apply(plan)
        self.assertEqual(renorm_private.record_path(self.app).read_bytes(), record_before)
        self.assertEqual(renorm_private.record(self.app, "zellij"), unrelated_before)
        self.assertEqual((root / "typst").read_text(), "#!/bin/sh\nexit 1\n")
        self.assertEqual((root / "extra").read_text(), "previous broken evidence")
        self.assertEqual(renorm_config.snapshot(self.app), config_before)
        self.assert_no_transaction()
        # Apply failure after the runtime swap restores the prior runtime and record.
        plan = self.repair_plan(["typst"])
        records_path = renorm_private.record_path(self.app)
        original = installer._atomic_write

        def fail(path, data, mode, *, temporary=None):
            if Path(path) == records_path:
                raise installer.InstallError("injected record write failure")
            return original(path, data, mode, temporary=temporary)

        with patch.object(installer, "_atomic_write", side_effect=fail), \
                patch.object(renorm_deps.Dependencies, "check",
                             new=lambda deps, name, path, env=None: ("typst 2.0", "")):
            with self.assertRaisesRegex(installer.InstallError, "injected record write failure"):
                self.apply(plan)
        self.assertEqual(renorm_private.record_path(self.app).read_bytes(), record_before)
        self.assertEqual((root / "typst").read_text(), "#!/bin/sh\nexit 1\n")
        self.assertEqual((root / "extra").read_text(), "previous broken evidence")
        self.assertEqual((self.app.RUNTIME_DATA / "unrelated.txt").read_text(),
                         "keep runtime data")
        self.assert_no_transaction()

    def test_pending_installations_are_never_automatically_changed(self):
        if os.geteuid() == 0:
            self.skipTest("root can read chmod 0 paths")
        root = self.seed_release("typst")
        root.chmod(0)
        self.addCleanup(root.chmod, 0o755)
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.PENDING)
        record_before = renorm_private.record_path(self.app).read_bytes()
        for plan in (self.install_plan(["typst"]), self.repair_plan(["typst"]),
                     self.uninstall_plan("typst")):
            self.assertTrue(any("cannot be verified right now" in blocker
                                for blocker in plan["blockers"]), plan)
            with self.assertRaises(RuntimeError):
                self.apply(plan)
        self.assertEqual(renorm_private.record_path(self.app).read_bytes(), record_before)
        self.assertTrue(root.is_dir())
        self.assert_no_transaction()

    def test_uninstall_deletes_complete_target_directory_without_cascade(self):
        typst = self.seed_release("typst")
        zellij = self.seed_release("zellij")
        config = json.loads(json.dumps(self.config))
        config["dependencies"]["providers"]["typst"] = "shared"
        config["features"][next(iter(config["features"]))] = False
        self.save_config(config)
        config_before = renorm_config.snapshot(self.app)
        (typst / "extra").write_text("extra inside owned directory")
        (typst / "typst").write_text("changed content")
        zellij_record = renorm_private.record(self.app, "zellij")
        plan = self.uninstall_plan("typst")
        self.assertEqual(plan["action"], "remove-installation")
        self.assertEqual(plan["blockers"], [])
        self.assertEqual(plan["errors"], [])
        self.assertEqual(plan["remove"][0]["path"], str(typst))
        self.assertTrue(plan["remove"][0]["complete_directory"])
        text = installer.format_plan(plan)
        self.assertIn("Uninstall Private installation: typst", text)
        self.assertIn("Entire dedicated installation directory", text)
        self.apply(plan)
        self.assertFalse(typst.exists())
        self.assertFalse(renorm_private.has_record(self.app, "typst"))
        self.assertTrue(zellij.is_dir())
        self.assertEqual(renorm_private.record(self.app, "zellij"), zellij_record)
        self.assertEqual(renorm_private.health(self.app, "zellij")["status"],
                         renorm_private.HEALTHY)
        self.assertEqual((self.app.RUNTIME_DATA / "unrelated.txt").read_text(),
                         "keep runtime data")
        self.assertEqual(renorm_config.snapshot(self.app), config_before)
        self.assert_no_transaction()

    def test_uninstall_accepts_residual_and_refuses_unsafe_or_external_targets(self):
        root = renorm_private.expected_location(
            self.app, "typst", renorm_private.BACKEND_RELEASE)
        root.mkdir(parents=True)
        (root / "residual").write_text("unrecorded")
        plan = self.uninstall_plan("typst")
        self.assertEqual(plan["action"], "remove-residual")
        self.assertEqual(plan["blockers"], [])
        records_before = renorm_private.record_path(self.app).read_bytes() \
            if renorm_private.record_path(self.app).exists() else None
        self.apply(plan)
        self.assertFalse(root.exists())
        if records_before is not None:
            self.assertEqual(renorm_private.record_path(self.app).read_bytes(), records_before)
        # External Shared-only package cannot be removed.
        external = write_tool(self.base / "shared/git", "git 2.50.0")
        external_before = external.read_bytes()
        shared = self.uninstall_plan("git")
        self.assertTrue(any("no Private installation backend" in error
                            for error in shared["errors"]), shared)
        with self.assertRaises(RuntimeError):
            self.apply(shared)
        self.assertEqual(external.read_bytes(), external_before)
        # A symlinked dedicated directory escapes the boundary and is refused.
        unsafe_parent = self.app.RUNTIME_DATA / "tools"
        unsafe_parent.mkdir(parents=True, exist_ok=True)
        outside = self.base / "outside-user-dir"
        outside.mkdir()
        (outside / "precious.txt").write_text("user data")
        target = unsafe_parent / "typst"
        target.symlink_to(outside, target_is_directory=True)
        blocked = self.uninstall_plan("typst")
        self.assertTrue(any("unsafe dedicated installation path" in blocker
                            for blocker in blocked["blockers"]), blocked)
        with self.assertRaises(RuntimeError):
            self.apply(blocked)
        self.assertTrue((outside / "precious.txt").is_file())
        self.assertTrue(target.is_symlink())
        # Recorded location must be the exact dedicated directory.
        target.unlink()
        root.mkdir(parents=True, exist_ok=True)
        write_tool(root / "typst")
        record = renorm_private.capture(
            self.app, "typst", renorm_private.BACKEND_RELEASE, root, version="typst 1.0")
        record["location"] = str(outside)
        renorm_private.save(
            self.app, renorm_private.set_record(renorm_private.load(self.app), "typst",
                                                record))
        escaped = self.uninstall_plan("typst")
        self.assertTrue(escaped["blockers"] or escaped["errors"], escaped)
        self.assertTrue((outside / "precious.txt").is_file())

    def test_install_repair_uninstall_are_blocked_by_any_activity_before_writes(self):
        root = self.seed_release("zellij")
        (root / "extra").write_text("broken")
        for kind, make_plan, args in (
            ("install", self.install_plan, (["typst"],)),
            ("repair", self.repair_plan, (["zellij"],)),
            ("uninstall", self.uninstall_plan, ("zellij",)),
        ):
            with patch.object(maintenance, "activity", return_value=active()):
                plan = make_plan(*args)
                self.assertTrue(any("Close running RenormTerm work" in blocker
                                    for blocker in plan["blockers"]), (kind, plan))
                with patch.object(installer, "_begin",
                                  side_effect=AssertionError("transaction started")):
                    with self.assertRaises((RuntimeError, installer.InstallError, renorm_manager.PlanChanged)):
                        self.apply(plan)
        self.assertTrue(root.is_dir())
        self.assertFalse((self.app.RUNTIME_DATA / "tools/typst").exists())
        self.assert_no_transaction()

    def test_reviewed_plan_is_revalidated_before_commit(self):
        first = self.install_plan(["typst"])
        second = self.install_plan(["typst"])
        self.apply(first)
        root = renorm_private.expected_location(
            self.app, "typst", renorm_private.BACKEND_RELEASE)
        snapshot = (root / "typst").read_bytes()
        with self.assertRaises(renorm_manager.PlanChanged):
            self.apply(second)
        self.assertEqual((root / "typst").read_bytes(), snapshot)
        # Manager apply_request also rejects stale reviewed expect digests.
        config = json.loads(json.dumps(self.config))
        (root / "extra").write_text("broken")
        plan = maintenance.plan_package_repair(self.app, ["typst"])
        value = {"version": renorm_manager.PLAN_VERSION, "kind": "repair",
                 "request": {"kind": "repair", "names": ["typst"]},
                 "expect": renorm_install_digest(plan)}
        self.assertEqual(renorm_manager.apply_request(self.app, value), None)
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.HEALTHY)
        with self.assertRaises(renorm_manager.PlanChanged):
            renorm_manager.apply_request(self.app, value)

    def test_cli_review_data_lists_complete_plan_and_warnings(self):
        self.seed_release("zellij")
        config = json.loads(json.dumps(self.config))
        config["dependencies"]["providers"]["zellij"] = "private"
        self.save_config(config)

        def resolve(deps, name, config=None, *, policy=None, probe=True,
                    recheck=False, exclude=None):
            provider = policy or deps.configured_policy(config, name)
            target = self.app.RUNTIME_DATA / "tools" / name / name
            if name == "zellij" and provider == "private":
                if exclude is not None and exclude(name, target):
                    return {"name": name, "provider": provider, "target": None,
                            "result": None, "status": "uninstalled",
                            "error": "removed", "installable": True,
                            "candidates": [], "alternative": None}
                return {"name": name, "provider": provider, "target": target,
                        "result": {"ok": True, "version": "zellij 0.46.1"},
                        "status": "compatible", "error": "", "installable": True,
                        "candidates": [], "alternative": None}
            return {"name": name, "provider": provider, "target": self.base / "shared" / name,
                    "result": {"ok": True, "version": "ok"}, "status": "compatible",
                    "error": "", "installable": False, "candidates": [], "alternative": None}

        with patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                          side_effect=resolve):
            plan = self.uninstall_plan("zellij")
        self.assertEqual(plan["blockers"], [])
        warnings = {item["code"]: item for item in plan["warnings"]}
        self.assertIn("core-breaks-selected", warnings)
        self.assertEqual(warnings["core-breaks-selected"]["severity"], "error")
        self.assertIn("will not automatically switch", warnings["core-breaks-selected"]["message"])
        text = installer.format_plan(plan)
        self.assertIn("Warnings:", text)
        self.assertIn("makes the configured private Provider unavailable", text)
        self.assertIn("will not automatically switch", text)
        # Still-available selected Provider produces no startup warning.
        config = json.loads(json.dumps(config))
        config["dependencies"]["providers"]["zellij"] = "shared"
        self.save_config(config)
        with patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                          side_effect=resolve):
            shared_plan = self.uninstall_plan("zellij")
        self.assertFalse(any(item["code"].startswith("core-")
                             for item in shared_plan["warnings"]))
        self.assertTrue(any("remains available" in note for note in shared_plan["notes"]))
        shared_text = installer.format_plan(shared_plan)
        self.assertIn("remains available", shared_text)
        # Already unavailable before removal is stated factually, not blamed on removal.
        config = json.loads(json.dumps(config))
        config["dependencies"]["providers"]["zellij"] = "private"
        self.save_config(config)

        def unavailable(deps, name, config=None, *, policy=None, probe=True,
                        recheck=False, exclude=None):
            if name == "zellij":
                return {"name": name, "provider": "private", "target": None,
                        "result": None, "status": "uninstalled", "error": "missing",
                        "installable": True, "candidates": [], "alternative": None}
            return resolve(deps, name, config, policy=policy, probe=probe,
                           recheck=recheck, exclude=exclude)

        with patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                          side_effect=unavailable):
            already = self.uninstall_plan("zellij")
        warning = next(item for item in already["warnings"]
                       if item["code"] == "core-already-unavailable")
        self.assertEqual(warning["severity"], "warning")
        self.assertIn("already unavailable before this removal", warning["message"])
        self.assertNotIn("makes the configured", warning["message"])
        self.assertIn("already unavailable before this removal", installer.format_plan(already))

    def setup_personal(self, repo):
        self.app.zellij_env = lambda make=False: {
            "ZELLIJ_SOCKET_DIR": str(self.base / "sockets")}
        self.app.paths = lambda: {}
        self.app.owned_link = lambda path, known: False
        self.app.manifest = lambda: {}
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=10)
        (repo / "init.lua").write_text("local saved = true")
        editor = self.app.CONFIG / "editor"
        editor.symlink_to(repo)
        return editor

    def check_personal_uninstall(self, keep):
        editor = self.setup_personal(self.base / "dotfiles")
        settings = self.app.CONFIG / "settings.json"
        settings.write_text("{}")
        unknown = self.app.CONFIG / "my-notes"
        unknown.write_text("notes")
        project = self.base / "my-project"
        project.mkdir()
        (self.app.DATA / "linked-project").symlink_to(project)
        for folder in ("lazy", "mason"):
            (self.app.DATA / "editor" / folder).mkdir(parents=True)
        with redirect_stdout(io.StringIO()):
            preview = maintenance.uninstall(self.app, True, keep_config=keep)
            self.assertEqual(preview["blockers"], [])
            self.assertTrue(settings.exists() and self.app.DATA.exists())
            maintenance.uninstall(self.app, False, keep_config=keep, yes=True)
        self.assertTrue(editor.is_symlink() and (editor / ".git").is_dir())
        self.assertEqual((editor / "init.lua").read_text(), "local saved = true")
        self.assertTrue(project.is_dir() and self.shared_nvim.is_file())
        self.assertEqual(unknown.read_text(), "notes")
        self.assertFalse(self.app.DATA.exists())
        self.assertEqual(settings.exists(), keep)
        self.assertEqual(renorm_config.config_path(self.app).exists(), keep)

    def test_personal_uninstall(self):
        self.check_personal_uninstall(False)

    def test_personal_uninstall_keep_config(self):
        self.check_personal_uninstall(True)

    def test_editor_retargeted_into_managed_storage_blocks_removal(self):
        editor = self.setup_personal(self.base / "dotfiles")
        cache = self.app.CACHE / "nvim"
        data = self.app.RUNTIME_DATA / "lazy/unused"
        for directory in (cache, data):
            (directory / ".git").mkdir(parents=True)
            (directory / "init.lua").write_text("keep")
        clean = maintenance.plan_clean(self.app)
        self.assertTrue({str(cache), str(data)} <= set(clean["default_selection"]))
        uninstall = [maintenance.plan_uninstall(self.app, keep) for keep in (True, False)]
        for directory in (cache, data):
            editor.unlink()
            editor.symlink_to(directory)
            for operation in (lambda: maintenance.plan_clean(self.app),
                              lambda: maintenance.apply_clean(self.app, clean),
                              lambda: maintenance.plan_uninstall(self.app, True),
                              lambda: maintenance.plan_uninstall(self.app, False),
                              lambda: maintenance.apply_uninstall(self.app, uninstall[0]),
                              lambda: maintenance.apply_uninstall(self.app, uninstall[1])):
                with self.assertRaisesRegex(RuntimeError, "personal editor"):
                    operation()
                self.assertEqual((editor / "init.lua").read_text(), "keep")
                self.assertTrue(renorm_config.config_path(self.app).is_file())
        editor.unlink()
        editor.mkdir()
        (editor / "plugins.lua").symlink_to(cache / "init.lua")
        with self.assertRaisesRegex(RuntimeError, "personal editor"):
            maintenance.plan_uninstall(self.app)

    def test_cleanup_keeps_external_editor_and_personal_downloads(self):
        editor = self.setup_personal(self.base / "dotfiles")
        cache = self.app.CACHE / "nvim"
        cache.mkdir()
        for folder in ("lazy", "mason"):
            (self.app.DATA / "editor" / folder).mkdir(parents=True)
        with redirect_stdout(io.StringIO()):
            preview = maintenance.clean(self.app, True)
            self.assertIn(str(cache), preview["default_selection"])
            self.assertTrue(cache.exists())
            maintenance.clean(self.app, False)
        self.assertFalse(cache.exists())
        self.assertTrue((editor / "init.lua").exists())
        self.assertTrue((self.app.DATA / "editor/lazy").exists())
        self.assertTrue((self.app.DATA / "editor/mason").exists())

    def test_overall_uninstall_removes_all_private_directories_without_records(self):
        manual = self.app.RUNTIME_DATA / "mason/packages/manual-mason"
        manual.mkdir(parents=True)
        write_tool(manual / "manual")
        residual = self.app.RUNTIME_DATA / "tools/unrecorded-package"
        residual.mkdir(parents=True)
        (residual / "file").write_text("unrecorded private content")
        (self.app.CONFIG / "user-config-marker").write_text("keep configuration")
        self.app.zellij_env = lambda make=False: {
            "ZELLIJ_SOCKET_DIR": str(self.base / "sockets")}
        self.app.paths = lambda: {}
        self.app.owned_link = lambda path, known: False
        self.app.manifest = lambda: {}
        plan = maintenance.plan_uninstall(self.app, keep_config=True)
        self.assertEqual(plan["blockers"], [])
        self.assertNotIn("manual_mason", plan)
        self.assertNotIn("private", plan)
        self.assertIn(str(self.app.DATA), {item["path"] for item in plan["items"]})
        with redirect_stdout(io.StringIO()):
            maintenance.apply_uninstall(self.app, plan)
        self.assertFalse(manual.exists())
        self.assertFalse(residual.exists())
        self.assertFalse(self.app.RUNTIME_DATA.exists())
        self.assertTrue((self.app.CONFIG / "user-config-marker").is_file())

    def _mason_editor(self, events=None):
        def editor_check(stage, mason_names=None, nvim=None, sync=False,
                         mason_selection=None, **kwargs):
            names = list(mason_names or [])
            if not names and mason_selection is not None:
                names = list(mason_selection)
            if events is not None:
                events.append(("editor", names, nvim, len(self.unpacks),
                               list(self.unpacks),
                               bool(nvim and Path(nvim).is_file())))
            self.editor_calls.append((str(stage), names, nvim))
            for package_name in names:
                package = stage / "mason/packages" / package_name
                package.mkdir(parents=True, exist_ok=True)
                executable_name = self.catalog.mason[package_name]["executable"]
                executable = stage / "mason/bin" / executable_name
                executable.parent.mkdir(parents=True, exist_ok=True)
                write_tool(package / executable_name, f"{package_name} 1.0")
                pin = next(line.split("@", 1)[1] for line in
                           (ROOT / "deps/mason.txt").read_text().splitlines()
                           if line.startswith(package_name + "@"))
                if pin == "latest":
                    pin = "1.0"
                (package / "mason-receipt.json").write_text(json.dumps({
                    "source": {"id": f"pkg:github/example/{package_name}@{pin}"}}))
                if executable.is_symlink() or executable.exists():
                    executable.unlink()
                executable.symlink_to(f"../packages/{package_name}/{executable_name}")
        return editor_check

    def test_package_plan_prepares_releases_before_mason_with_verified_nvim(self):
        events = []
        self.app.editor_check = self._mason_editor(events)
        plan = self.install_plan(["clangd", "nvim"])
        self.assertEqual(plan["blockers"], [])
        self.apply(plan)
        self.assertEqual(self.unpacks, ["nvim"])
        self.assertEqual(len(events), 1)
        _kind, names, nvim, unpacks_before, _names, existed = events[0]
        self.assertEqual(names, ["clangd"])
        self.assertEqual(unpacks_before, 1)
        self.assertTrue(existed)
        candidate = Path(nvim)
        self.assertTrue(candidate.is_absolute(), candidate)
        self.assertIn(installer.ROOT_PREFIX, str(candidate))
        self.assertTrue(str(candidate).startswith(str(self.app.DATA) + os.sep))
        self.assertEqual(renorm_private.health(self.app, "nvim")["status"],
                         renorm_private.HEALTHY)
        self.assertEqual(renorm_private.health(self.app, "clangd")["status"],
                         renorm_private.HEALTHY)

    def test_mason_preparation_uses_shared_nvim_when_private_is_residual_or_broken(self):
        deps = renorm_deps.Dependencies(self.app)
        entry_rel = deps.release_entry("nvim")
        root = renorm_private.expected_location(
            self.app, "nvim", renorm_private.BACKEND_RELEASE)
        # An uninstalled Private Neovim executable must not shadow Shared Neovim.
        write_tool(root / entry_rel, "NVIM v0.13.0")
        self.assertEqual(renorm_private.health(self.app, "nvim")["status"],
                         renorm_private.RESIDUAL)
        self.app.editor_check = self._mason_editor()
        plan = self.install_plan(["clangd"])
        self.assertEqual(plan["blockers"], [])
        self.apply(plan)
        self.assertEqual(Path(self.editor_calls[-1][2]), self.shared_nvim)
        # A recorded but broken Private Neovim is not used either, even when its
        # executable still starts and reports a compatible version.
        record = renorm_private.capture(
            self.app, "nvim", renorm_private.BACKEND_RELEASE, root,
            version="NVIM v0.13.0")
        renorm_private.save(
            self.app, renorm_private.set_record(renorm_private.load(self.app), "nvim", record))
        (root / "unexpected-extra-file").write_text("breaks recorded content")
        self.assertEqual(renorm_private.health(self.app, "nvim")["status"],
                         renorm_private.BROKEN)
        plan = self.install_plan(["shfmt"])
        self.assertEqual(plan["blockers"], [])
        self.apply(plan)
        self.assertEqual(Path(self.editor_calls[-1][2]), self.shared_nvim)
        self.assertEqual(renorm_private.health(self.app, "shfmt")["status"],
                         renorm_private.HEALTHY)

    def test_mason_install_repair_uninstall_use_directory_ownership(self):
        name = "ruff"
        self.app.editor_check = self._mason_editor()
        config = json.loads(json.dumps(self.config))
        config["dependencies"]["providers"][name] = "shared"
        self.save_config(config)
        config_before = renorm_config.snapshot(self.app)
        plan = self.install_plan([name])
        self.assertEqual(plan["blockers"], [])
        self.assertEqual(next(item for item in plan["items"] if item["name"] == name)["action"],
                         "install")
        self.apply(plan)
        self.assertEqual(renorm_private.health(self.app, name)["status"],
                         renorm_private.HEALTHY)
        self.assertTrue(self.editor_calls)
        package = renorm_private.expected_location(
            self.app, name, renorm_private.BACKEND_MASON)
        entry = self.app.RUNTIME_DATA / "mason/bin" / self.catalog.mason[name]["executable"]
        self.assertTrue(entry.is_file())
        self.assertTrue(entry.is_symlink())
        self.assertEqual(renorm_config.snapshot(self.app), config_before)
        # Broken recorded content is Repair-only; replacement removes extra files
        # and Mason share links that point into the replaced package.
        (package / "extra").write_text("extra")
        (package / self.catalog.mason[name]["executable"]).write_text("#!/bin/sh\nexit 1\n")
        share = self.app.RUNTIME_DATA / "mason/share/mason-schemas/lsp" / (name + ".json")
        share.parent.mkdir(parents=True)
        share.symlink_to(f"../../../packages/{name}/mason-schemas/lsp.json")
        blocked = self.install_plan([name])
        self.assertTrue(blocked["blockers"])
        repair = self.repair_plan([name])
        self.assertEqual(repair["blockers"], [])
        self.apply(repair)
        self.assertEqual(renorm_private.health(self.app, name)["status"],
                         renorm_private.HEALTHY)
        self.assertFalse((package / "extra").exists())
        self.assertFalse(share.is_symlink())
        # Uninstall removes package directory, bin entry, share links and record
        # without cascade.
        share.symlink_to(f"../../../packages/{name}/mason-schemas/lsp.json")
        uninstall = self.uninstall_plan(name)
        self.assertEqual(uninstall["blockers"], [])
        self.apply(uninstall)
        self.assertFalse(package.exists())
        self.assertFalse(entry.exists() or entry.is_symlink())
        self.assertFalse(share.is_symlink())
        self.assertFalse(renorm_private.has_record(self.app, name))
        self.assertEqual(renorm_config.snapshot(self.app), config_before)


def renorm_install_digest(plan):
    return installer.plan_fingerprint(plan)


if __name__ == "__main__":
    unittest.main()
