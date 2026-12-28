#!/usr/bin/env python3
"""Clean resource rules, Private residual boundaries and quarantine recovery."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import renorm_config
import renorm_deps
import renorm_deployment as deployment
import renorm_maintenance as maintenance
import renorm_managed as managed
import renorm_manager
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


def unknown():
    return {"status": "unknown", "sessions": [], "terminals": [],
            "workspaces": [], "unknown": True, "evidence": ["unreadable socket"]}


def write_file(path, content="content"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


class CleanTests(unittest.TestCase):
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
            host=SimpleNamespace(DARWIN=False, LINUX=True),
        )
        for directory in (self.app.CONFIG, self.app.STATE, self.app.CACHE,
                          self.app.RUNTIME, self.app.RUNTIME_DATA):
            directory.mkdir(parents=True, exist_ok=True)
        self.app.APP = "renormterm"
        self.app.manifest = self.manifest
        self.app.zellij_env = lambda make=False: {
            "ZELLIJ_SOCKET_DIR": str(self.base / "sockets")}
        self.activity = patch.object(maintenance, "activity", side_effect=lambda app: inactive())
        self.activity.start()
        self.addCleanup(self.activity.stop)

    def manifest(self):
        return json.loads(self.app.MANIFEST.read_text()) if self.app.MANIFEST.is_file() else {}

    def managed_version(self, label, *, active=False, extra=None):
        content = f"#!/bin/sh\n# {label}\n".encode()
        files = {"bin/renorm": {"sha256": hashlib.sha256(content).hexdigest(),
                                "mode": 0o755}}
        lock = (ROOT / "config/nvim/lazy-lock.json").read_bytes() if active else None
        if lock is not None:
            files["config/nvim/lazy-lock.json"] = {
                "sha256": hashlib.sha256(lock).hexdigest(), "mode": 0o644}
        metadata = {
            "schema": 1, "version": "0.3.0", "revision": "a" * 40,
            "provenance": "local", "dirty": False, "files": files,
        }
        metadata["artifact_id"] = hashlib.sha256(deployment.canonical(metadata)).hexdigest()
        versions = managed.store(self.app) / "versions"
        root = versions / metadata["artifact_id"]
        (root / "bin").mkdir(parents=True, exist_ok=True)
        for directory in (versions.parent, versions, root, root / "bin"):
            directory.chmod(0o700)
        binary = root / "bin/renorm"
        binary.write_bytes(content)
        binary.chmod(0o755)
        if lock is not None:
            (root / "config/nvim").mkdir(parents=True, exist_ok=True)
            (root / "config/nvim/lazy-lock.json").write_bytes(lock)
            (root / "config/nvim/lazy-lock.json").chmod(0o644)
        (root / deployment.ARTIFACT).write_bytes(deployment.canonical(metadata))
        (root / deployment.OWNER).write_bytes(deployment.canonical({
            "owner": "renormterm", "artifact_id": metadata["artifact_id"]}))
        if extra is not None:
            (root / "user-notes.txt").write_text(extra)
        if active:
            self.app.MANIFEST.write_text(json.dumps({
                "root": str(root), "artifact_id": metadata["artifact_id"],
                "application_owner": "renormterm",
                "index_version": managed.INDEX_VERSION, "links": {},
            }) + "\n")
            self.app.MANIFEST.chmod(0o600)
        return root

    def seed_release(self, name, version="tool 1.0"):
        root = renorm_private.expected_location(
            self.app, name, renorm_private.BACKEND_RELEASE)
        write_file(root / name, f"#!/bin/sh\nprintf '%s\\n' '{version}'\n")
        (root / name).chmod(0o755)
        write_file(root / "LICENSE", "fixture license")
        record = renorm_private.capture(
            self.app, name, renorm_private.BACKEND_RELEASE, root, version=version)
        renorm_private.save(
            self.app, renorm_private.set_record(renorm_private.load(self.app), name, record))
        return root

    def seed_mason(self, name, executable="ruff", version="0.17.7"):
        root = renorm_private.expected_location(
            self.app, name, renorm_private.BACKEND_MASON)
        write_file(root / executable, "#!/bin/sh\nprintf '%s\\n' '1.0'\n")
        (root / executable).chmod(0o755)
        write_file(root / "mason-receipt.json", json.dumps({
            "source": {"id": f"pkg:github/example/{name}@{version}"}}))
        record = renorm_private.capture(
            self.app, name, renorm_private.BACKEND_MASON, root, version=version)
        renorm_private.save(
            self.app, renorm_private.set_record(renorm_private.load(self.app), name, record))
        return root

    def spawn_sleep(self):
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time; time.sleep(60)"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop_child, child)
        return child

    @staticmethod
    def stop_child(child):
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)

    def test_clean_removes_disposable_resources_and_keeps_runtime_state(self):
        active_version = self.managed_version("active", active=True)
        self.app.ROOT = active_version
        stale_version = self.managed_version("old")
        blocked_version = self.managed_version("blocked", extra="keep notes")
        candidate = write_file(self.app.DATA / ".candidate-stale/partial", "partial").parent
        for name in ("nvim", "npm", "zellij-home", "zellij-runtime"):
            write_file(self.app.CACHE / name / "cache-entry", name)
        dead = self.spawn_sleep()
        self.stop_child(dead)
        stale_preview = write_file(
            self.app.CACHE / "preview" / str(dead.pid) / "export.pdf", "old").parent
        stale_workspace_preview = write_file(
            self.app.CACHE / "workspaces/renormterm-abc/preview" / str(dead.pid) / "export.pdf",
            "old").parent
        live = self.spawn_sleep()
        live_preview = write_file(
            self.app.CACHE / "preview" / str(live.pid) / "export.pdf", "live").parent
        lazy_plugin = write_file(
            self.app.RUNTIME_DATA / "lazy/obsolete-plugin/.git/HEAD", "ref").parent.parent
        kept_plugin = write_file(
            self.app.RUNTIME_DATA / "lazy/lazy.nvim/.git/HEAD", "ref").parent.parent
        rotated = write_file(self.app.STATE / "nvim/log.1", "old log")
        current_log = write_file(self.app.STATE / "nvim/log", "current log")

        plan = maintenance.plan_clean(self.app)
        self.assertEqual(plan["blockers"], [])
        self.assertIsNone(plan["blocked"])
        paths = {item["path"] for item in plan["items"]}
        for path in (candidate, self.app.CACHE / "nvim", stale_preview, stale_workspace_preview,
                     lazy_plugin, rotated, stale_version):
            self.assertIn(str(path), paths)
        self.assertIn(str(stale_version), plan["default_selection"])
        self.assertIn(str(self.app.CACHE / "nvim"), plan["default_selection"])
        for path in (live_preview, kept_plugin, current_log, blocked_version):
            self.assertNotIn(str(path), plan["default_selection"])
        blocked_item = next(item for item in plan["items"]
                            if item["path"] == str(blocked_version))
        self.assertIn("Unrecognized files", blocked_item["blocked"])
        self.assertEqual(blocked_item["description"], blocked_item["blocked"])

        maintenance.clean(self.app, False)

        for path in (candidate, self.app.CACHE / "nvim", self.app.CACHE / "npm",
                     self.app.CACHE / "zellij-home", self.app.CACHE / "zellij-runtime",
                     stale_preview, stale_workspace_preview, lazy_plugin, rotated, stale_version):
            self.assertFalse(path.exists() or path.is_symlink(), path)
        for path in (live_preview, kept_plugin, current_log, blocked_version):
            self.assertTrue(path.exists(), path)
        self.assertEqual((blocked_version / "user-notes.txt").read_text(), "keep notes")
        self.assertTrue((self.app.CACHE / "preview" / str(live.pid)).is_dir())
        self.assertFalse((self.app.STATE / "clean-journal.json").exists())

    def test_clean_only_removes_explicitly_selected_unrecorded_private_residuals(self):
        healthy = self.seed_release("typst")
        missing = self.seed_mason("shfmt", executable="shfmt", version="v3.15.0")
        recorded_before = renorm_private.record_path(self.app).read_bytes()
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.HEALTHY)
        shutil.rmtree(missing)
        self.assertEqual(renorm_private.health(self.app, "shfmt")["reason"], "missing")
        config_path = self.app.CONFIG / "config.json"
        config_path.write_text("{broken configuration must not be read by Clean\n")
        config_before = config_path.read_bytes()
        residual_release = write_file(
            self.app.RUNTIME_DATA / "tools/unrecorded-tool/extra/file",
            "unrecorded release content").parents[1]
        ruff = self.app.RUNTIME_DATA / "mason/packages/ruff"
        write_file(ruff / "ruff", "#!/bin/sh\nprintf 'ruff 0.17.7\\n'\n").chmod(0o755)
        write_file(ruff / "mason-receipt.json", json.dumps({
            "source": {"id": "pkg:github/astral-sh/ruff@0.17.7"}}))
        write_file(ruff / "leftover-from-failed-install", "inside dedicated boundary")
        ruff_link = self.app.RUNTIME_DATA / "mason/bin/ruff"
        ruff_link.parent.mkdir(parents=True, exist_ok=True)
        ruff_link.symlink_to("../packages/ruff/ruff")
        ruff_staging = write_file(
            self.app.RUNTIME_DATA / "mason/staging/ruff/download", "pending").parent
        outside = write_file(self.base / "outside/user.txt", "user data")
        shared = write_file(self.base / "shared/typst", "#!/bin/sh\necho shared\n")
        shared.chmod(0o755)
        unrelated_runtime = write_file(
            self.app.RUNTIME_DATA / "unrelated-user-file.txt", "keep runtime data")
        unrelated_link = self.app.RUNTIME_DATA / "mason/bin/unrelated"
        unrelated_link.symlink_to(outside)

        with patch.object(renorm_config, "load", side_effect=AssertionError(
                "Clean read configuration")), patch.object(
                renorm_deps.Dependencies, "resolve", side_effect=AssertionError(
                    "Clean resolved a Provider")):
            plan = maintenance.plan_clean(self.app)
            self.assertEqual(plan["blockers"], [])
            residuals = {item["name"]: item for item in plan["items"]
                         if item["group"] == "residual"}
            self.assertEqual(set(residuals), {"unrecorded-tool", "ruff"})
            self.assertEqual(residuals["unrecorded-tool"]["path"], str(residual_release))
            self.assertEqual(residuals["ruff"]["path"], str(ruff))
            self.assertTrue(all(not item.get("default") for item in residuals.values()))
            self.assertEqual(plan["default_selection"], [])
            self.assertNotIn("typst", residuals)
            self.assertNotIn("shfmt", residuals)
            from contextlib import redirect_stdout
            import io
            with redirect_stdout(io.StringIO()) as output:
                preview = maintenance.clean(self.app, True)
            self.assertEqual(preview["selection"], [])
            self.assertIn(str(ruff), output.getvalue())
            self.assertIn("available", output.getvalue())
            self.assertIn("Total removable: 0 bytes", output.getvalue())

            maintenance.apply_clean(self.app, plan)
            self.assertTrue(residual_release.is_dir())
            self.assertTrue(ruff.is_dir())
            maintenance.clean(self.app, False)
            self.assertTrue(residual_release.is_dir())
            self.assertTrue(ruff.is_dir())
            self.assertTrue(healthy.is_dir())
            self.assertFalse(missing.exists())

            selected = maintenance.select_clean(
                plan, [str(residual_release), str(ruff)])
            maintenance.apply_clean(self.app, selected)
            self.assertFalse(residual_release.exists())
            self.assertFalse(ruff.exists())
            self.assertFalse(ruff_link.exists() or ruff_link.is_symlink())
            self.assertFalse(ruff_staging.exists())
            self.assertTrue(unrelated_link.is_symlink())
            self.assertEqual(outside.read_text(), "user data")
            self.assertEqual(shared.read_text(), "#!/bin/sh\necho shared\n")
            self.assertEqual(unrelated_runtime.read_text(), "keep runtime data")
            self.assertTrue(healthy.is_dir())
            self.assertFalse(missing.exists())
            self.assertTrue(renorm_private.has_record(self.app, "typst"))
            self.assertTrue(renorm_private.has_record(self.app, "shfmt"))
            self.assertEqual(renorm_private.record_path(self.app).read_bytes(), recorded_before)
            self.assertEqual(config_path.read_bytes(), config_before)
            self.assertFalse((self.app.STATE / "clean-journal.json").exists())

    def test_inventory_ignores_unknown_mason_residual_and_clean_preserves_private_package(self):
        private = self.seed_release("typst")
        residual = self.app.RUNTIME_DATA / "mason/packages/ghost-tool"
        write_file(residual / "ghost-tool", "#!/bin/sh\nexit 0\n").chmod(0o755)
        write_file(residual / "mason-receipt.json", json.dumps({
            "source": {"id": "pkg:github/example/ghost-tool@1.0"}}))
        called = []
        config = renorm_config.Catalog(ROOT).default_config()

        def resolve(deps, name, config=None, *, policy=None, probe=True,
                    recheck=False, exclude=None):
            provider = policy or deps.configured_policy(config, name)
            called.append(name)
            return {
                "name": name, "provider": provider, "target": None,
                "result": None, "status": "uninstalled",
                "error": f"{name} unavailable", "installable": False,
                "candidates": [], "alternative": None,
            }

        with patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                          side_effect=resolve):
            report = renorm_manager.inventory(self.app, config)
        self.assertIn("typst", called)
        self.assertIn("rg", called)
        self.assertNotIn("ghost-tool", called)
        self.assertIn("typst", report["by_name"])
        self.assertNotIn("ghost-tool", report["by_name"])
        record = report["by_name"]["typst"]
        self.assertEqual(record["provider"],
                         config["dependencies"]["providers"]["typst"])
        self.assertEqual(record["policy"]["configured"], record["provider"])
        self.assertIsInstance(record["status"], str)

        with patch.object(renorm_deps.Dependencies, "resolve",
                          side_effect=AssertionError("Clean resolved a Provider")):
            plan = maintenance.plan_clean(self.app)
        residuals = {item["name"]: item for item in plan["items"]
                     if item["group"] == "residual"}
        self.assertIn("ghost-tool", residuals)
        self.assertNotIn("typst", residuals)
        selected = maintenance.select_clean(plan, [str(residual)])
        maintenance.apply_clean(self.app, selected)
        self.assertFalse(residual.exists())
        self.assertTrue(private.is_dir())
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.HEALTHY)

    def test_clean_blocks_active_or_unknown_work_before_touching_resources(self):
        cache = write_file(self.app.CACHE / "nvim/cache", "cache").parent
        residual = write_file(
            self.app.RUNTIME_DATA / "tools/old-package/file", "residual").parent
        plan = maintenance.plan_clean(self.app)
        selected = maintenance.select_clean(plan, [str(cache), str(residual)])
        for result in (active(), unknown()):
            with self.subTest(result=result["status"]):
                with patch.object(maintenance, "activity", return_value=result):
                    blocked = maintenance.plan_clean(self.app)
                    self.assertTrue(blocked["blocked"])
                    self.assertTrue(blocked["blockers"])
                    self.assertEqual(blocked["default_selection"], [])
                    self.assertTrue(all(item.get("blocked") for item in blocked["items"]))
                    with patch.object(maintenance, "_quarantine",
                                      side_effect=AssertionError("quarantine ran")):
                        with self.assertRaisesRegex(RuntimeError, "Close running RenormTerm work"):
                            maintenance.clean(self.app, False)
                        with self.assertRaisesRegex(RuntimeError, "Close running RenormTerm work"):
                            maintenance.apply_clean(self.app, selected)
                    preview = maintenance.clean(self.app, True)
                    self.assertEqual(preview["selection"], [])
                self.assertTrue(cache.is_dir())
                self.assertTrue(residual.is_dir())

    def test_clean_blocks_active_before_journal_and_install_recovery(self):
        original = write_file(self.app.CACHE / "nvim/file", "interrupted").parent
        quarantine = original.with_name(f".renorm-clean-{uuid.uuid4().hex}-nvim")
        original.rename(quarantine)
        journal = self.app.STATE / "clean-journal.json"
        saved = json.dumps({"phase": "staging", "entries": [{
            "path": str(original), "quarantine": str(quarantine)}]})
        journal.write_text(saved)
        disposable = write_file(self.app.CACHE / "npm/cache", "cache").parent
        for result in (active(), unknown()):
            with self.subTest(result=result["status"]):
                with patch.object(maintenance, "activity", return_value=result), \
                        patch.object(maintenance.renorm_install, "recover",
                                     side_effect=AssertionError("install recovery ran")):
                    with self.assertRaisesRegex(RuntimeError, "Close running RenormTerm work"):
                        maintenance.clean(self.app, False)
                    with self.assertRaisesRegex(RuntimeError, "Close running RenormTerm work"):
                        maintenance.uninstall(self.app, False, yes=True)
                    import renorm_app
                    with patch.multiple(renorm_app, STATE=self.app.STATE, MANIFEST=self.app.MANIFEST):
                        with self.assertRaisesRegex(RuntimeError, "Close running RenormTerm work"):
                            renorm_app.clean(False)
                self.assertFalse(original.exists())
                self.assertTrue((quarantine / "file").is_file())
                self.assertEqual(journal.read_text(), saved)
                self.assertTrue(disposable.is_dir())

        request = {"kind": "clean", "paths": [str(disposable)]}
        with patch.object(maintenance, "activity", return_value=inactive()):
            plan = renorm_manager.build_operation_plan(self.app, request)
        with patch.object(maintenance, "activity",
                          side_effect=[inactive(), inactive(), active()]), \
                patch.object(maintenance.renorm_install, "recover",
                             side_effect=AssertionError("install recovery ran")):
            with self.assertRaisesRegex(RuntimeError, "Close running RenormTerm work"):
                renorm_manager.apply_request(self.app, {
                    "request": request, "expect": renorm_manager.plan_digest(plan)})
        self.assertFalse(original.exists())
        self.assertTrue((quarantine / "file").is_file())
        self.assertEqual(journal.read_text(), saved)
        self.assertTrue(disposable.is_dir())

    def test_quarantine_refuses_symlinked_parent_without_moving_outside_files(self):
        outside = self.base / "outside"
        victim = write_file(outside / "nvim/file", "preserve")
        backup = self.app.CACHE.with_name("previous-cache")
        self.app.CACHE.rename(backup)
        self.app.CACHE.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "unsafe or unreadable Clean parent"):
            maintenance._quarantine(self.app, [self.app.CACHE / "nvim"])
        self.assertEqual(victim.read_text(), "preserve")
        self.assertEqual(sorted(path.name for path in outside.iterdir()), ["nvim"])
        journal = self.app.STATE / "clean-journal.json"
        self.assertTrue(journal.is_file())

    def test_clean_keeps_unrecorded_symlinks_and_preserves_outside_targets(self):
        outside = self.base / "outside"
        marker = write_file(outside / "keep.txt", "preserve")
        unsafe = self.app.RUNTIME_DATA / "tools/unsafe-link"
        unsafe.parent.mkdir(parents=True, exist_ok=True)
        unsafe.symlink_to(outside, target_is_directory=True)
        file_entry = write_file(self.app.RUNTIME_DATA / "mason/packages/not-a-directory", "x")
        good = write_file(self.app.RUNTIME_DATA / "tools/good-residual/file", "remove").parent
        cache_link = self.app.CACHE / "nvim"
        cache_link.symlink_to(outside, target_is_directory=True)

        plan = maintenance.plan_clean(self.app)
        items = {item["path"]: item for item in plan["items"]}
        self.assertTrue(items[str(unsafe)]["blocked"])
        self.assertTrue(items[str(file_entry)]["blocked"])
        self.assertIsNone(items[str(good)]["blocked"])
        self.assertNotIn(str(cache_link), items)
        self.assertNotIn(str(unsafe), plan["default_selection"])
        with self.assertRaisesRegex(RuntimeError, "Cannot clean"):
            maintenance.select_clean(plan, [str(unsafe)])
        maintenance.clean(self.app, False)
        self.assertTrue(unsafe.is_symlink())
        self.assertTrue(marker.is_file())
        self.assertTrue(cache_link.is_symlink())
        self.assertTrue(file_entry.is_file())
        self.assertTrue(good.is_dir())
        maintenance.apply_clean(self.app, maintenance.select_clean(plan, [str(good)]))
        self.assertFalse(good.exists())
        self.assertTrue(unsafe.is_symlink())
        self.assertTrue(marker.is_file())

    def test_clean_recovers_interrupted_quarantine_and_preserves_unrecognized_isolation(self):
        original = write_file(
            self.app.RUNTIME_DATA / "tools/interrupted/file", "old").parent
        quarantine = original.with_name(
            f".renorm-clean-{uuid.uuid4().hex}-{original.name}")
        original.rename(quarantine)
        journal = self.app.STATE / "clean-journal.json"
        journal.write_text(json.dumps({"phase": "staging", "entries": [{
            "path": str(original), "quarantine": str(quarantine)}]}))
        maintenance.clean(self.app, False)
        self.assertTrue((original / "file").is_file())
        self.assertFalse(quarantine.exists())
        self.assertFalse(journal.exists())

        deleting = self.app.RUNTIME_DATA / "tools" / (
            f".renorm-clean-{uuid.uuid4().hex}-old")
        write_file(deleting / "file", "already quarantined")
        journal.write_text(json.dumps({"phase": "deleting", "entries": [{
            "path": str(self.app.RUNTIME_DATA / "tools/old"),
            "quarantine": str(deleting)}]}))
        current = journal.read_text()
        legacy = json.dumps(json.loads(current)["entries"])
        journal.write_text(legacy)
        with self.assertRaisesRegex(RuntimeError, "invalid Clean journal"):
            maintenance.clean(self.app, False)
        self.assertEqual(journal.read_text(), legacy)
        self.assertTrue((deleting / "file").is_file())
        journal.write_text(current)
        maintenance.clean(self.app, False)
        self.assertFalse(deleting.exists())
        self.assertFalse(journal.exists())

        cache = write_file(self.app.CACHE / "nvim/cache", "cache").parent
        journal.write_text("{broken journal")
        with self.assertRaisesRegex(RuntimeError, "Could not recover Clean journal"):
            maintenance.plan_clean(self.app)
        with self.assertRaisesRegex(RuntimeError, "Could not recover Clean journal"):
            maintenance.clean(self.app, False)
        self.assertEqual(journal.read_text(), "{broken journal")
        self.assertTrue(cache.is_dir())
        journal.unlink()

        evidence = self.app.DATA / f".renorm-install-{'a' * 32}"
        write_file(evidence / "runtime/evidence", "transaction evidence")
        orphan_quarantine = self.app.RUNTIME_DATA / "tools" / (
            f".renorm-clean-{uuid.uuid4().hex}-orphan")
        write_file(orphan_quarantine / "keep", "quarantine")
        versions = managed.store(self.app) / "versions"
        old_version_isolation = versions / f".renorm-clean-{uuid.uuid4().hex}-old"
        write_file(old_version_isolation / "keep", "quarantine")
        for directory in (versions.parent, versions, old_version_isolation):
            directory.chmod(0o700)
        maintenance.clean(self.app, False)
        self.assertFalse(cache.exists())
        self.assertTrue((evidence / "runtime/evidence").is_file())
        self.assertTrue((orphan_quarantine / "keep").is_file())
        self.assertTrue((old_version_isolation / "keep").is_file())

    def test_clean_recovery_refuses_symlinked_parent_and_keeps_journal(self):
        cache = write_file(self.app.CACHE / "nvim/file", "old").parent
        quarantine = cache.with_name(f".renorm-clean-{uuid.uuid4().hex}-nvim")
        cache.rename(quarantine)
        backup = self.app.CACHE.with_name("previous-cache")
        self.app.CACHE.rename(backup)
        outside = self.base / "outside-cache"
        redirected = outside / quarantine.name
        write_file(redirected / "keep", "outside")
        self.app.CACHE.symlink_to(outside, target_is_directory=True)
        journal = self.app.STATE / "clean-journal.json"
        journal.write_text(json.dumps({"phase": "staging", "entries": [{
            "path": str(cache), "quarantine": str(quarantine)}]}))
        with self.assertRaisesRegex(RuntimeError, "unsafe or unreadable Clean parent"):
            maintenance.clean(self.app, False)
        self.assertEqual((redirected / "keep").read_text(), "outside")
        self.assertTrue((backup / quarantine.name / "file").is_file())
        self.assertEqual(json.loads(journal.read_text()), {"phase": "staging", "entries": [{
            "path": str(cache), "quarantine": str(quarantine)}]})

    def test_clean_permission_failure_keeps_quarantine_for_recovery_retry(self):
        if os.geteuid() == 0:
            self.skipTest("root bypasses directory permission checks")
        residual = write_file(
            self.app.RUNTIME_DATA / "tools/permission-blocked/file", "content").parent
        plan = maintenance.plan_clean(self.app)
        selected = maintenance.select_clean(plan, [str(residual)])
        residual.chmod(0)
        quarantines = list(residual.parent.glob(".renorm-clean-*-permission-blocked"))
        try:
            with self.assertRaisesRegex(RuntimeError, "Could not recover Clean journal"):
                maintenance.apply_clean(self.app, selected)
            quarantines = list(residual.parent.glob(".renorm-clean-*-permission-blocked"))
            self.assertEqual(len(quarantines), 1)
            self.assertFalse(residual.exists())
            self.assertTrue((self.app.STATE / "clean-journal.json").is_file())
            quarantines[0].chmod(0o700)
            maintenance.clean(self.app, False)
            self.assertFalse(quarantines[0].exists())
            self.assertFalse((self.app.STATE / "clean-journal.json").exists())
        finally:
            if residual.exists():
                residual.chmod(0o700)
            for path in residual.parent.glob(".renorm-clean-*-permission-blocked"):
                path.chmod(0o700)

    def test_reviewed_residual_selection_is_revalidated_before_commit(self):
        residual = self.app.RUNTIME_DATA / "mason/packages/ruff"
        write_file(residual / "ruff", "#!/bin/sh\nexit 0\n").chmod(0o755)
        write_file(residual / "mason-receipt.json", json.dumps({
            "source": {"id": "pkg:github/astral-sh/ruff@0.17.7"}}))
        with patch.object(maintenance, "activity", return_value=inactive()):
            plan = maintenance.plan_clean(self.app)
        selected = maintenance.select_clean(plan, [str(residual)])
        record = renorm_private.capture(
            self.app, "ruff", renorm_private.BACKEND_MASON, residual, version="0.17.7")
        renorm_private.save(
            self.app, renorm_private.set_record(renorm_private.load(self.app), "ruff", record))
        with self.assertRaisesRegex(RuntimeError, "Clean plan changed"):
            maintenance.apply_clean(self.app, selected)
        self.assertTrue((residual / "ruff").is_file())
        self.assertTrue(renorm_private.has_record(self.app, "ruff"))

        other = write_file(self.app.RUNTIME_DATA / "tools/manager-residual/file", "remove").parent
        with patch.object(maintenance, "activity", return_value=inactive()):
            request = {"kind": "clean", "paths": [str(other)]}
            manager_plan = renorm_manager.build_operation_plan(self.app, request)
            renorm_manager.apply_request(self.app, {
                "request": request,
                "expect": renorm_manager.plan_digest(manager_plan),
            })
        self.assertFalse(other.exists())
        self.assertTrue(residual.is_dir())


if __name__ == "__main__":
    unittest.main()
