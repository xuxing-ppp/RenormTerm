#!/usr/bin/env python3
"""Authoritative Private installation record and health classification tests."""

import json
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import renorm_deps
import renorm_private as private


def tool(path, version="typst 0.15.1"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{version}'\n")
    path.chmod(0o755)
    return path


class PrivateRecordTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.app = SimpleNamespace(
            ROOT=ROOT,
            STATE=self.base / "state",
            DATA=self.base / "data",
            RUNTIME_DATA=self.base / "data/runtime",
            RUNTIME=self.base / "run",
            CONFIG=self.base / "config",
            HOME=self.base / "home",
            CACHE=self.base / "cache",
        )
        for path in (self.app.STATE, self.app.RUNTIME_DATA, self.app.CONFIG):
            path.mkdir(parents=True, exist_ok=True)

    def release(self, name="typst", version="typst 0.15.1", members=("typst",)):
        root = private.expected_location(self.app, name, private.BACKEND_RELEASE)
        root.mkdir(parents=True, exist_ok=True)
        for member in members:
            tool(root / member, version if member == name else "helper")
        return root

    def save_release(self, name="typst", version="typst 0.15.1", members=("typst",)):
        root = self.release(name, version, members)
        records = private.load(self.app)
        record = private.capture(self.app, name, private.BACKEND_RELEASE, root,
                                 version=version)
        private.save(self.app, private.set_record(records, name, record))
        return record

    def save_mason(self, name="pyright", version="1.1.414", receipt_version=None):
        root = private.expected_location(self.app, name, private.BACKEND_MASON)
        tool(root / "pyright-langserver", "1.1.414")
        (root / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": f"pkg:github/example/{name}@{receipt_version or version}"}}))
        records = private.load(self.app)
        record = private.capture(self.app, name, private.BACKEND_MASON, root,
                                 version=version)
        private.save(self.app, private.set_record(records, name, record))
        return record

    def assertStatus(self, name, status, reason=None):
        state = private.health(self.app, name)
        self.assertEqual(state["status"], status, state)
        if reason is not None:
            self.assertEqual(state["reason"], reason, state)
        return state

    def test_missing_record_and_files_is_not_installed(self):
        self.assertStatus("typst", private.NOT_INSTALLED, "no-record")
        self.assertFalse(private.has_record(self.app, "typst"))

    def test_owned_files_without_record_are_residual_not_installed(self):
        root = self.release()
        state = self.assertStatus("typst", private.RESIDUAL, "unrecorded-directory")
        self.assertFalse(state["installed"])
        self.assertIn(str(root), state["detail"])
        self.assertFalse(private.has_record(self.app, "typst"))

    def test_unrecorded_mason_directory_is_directory_owned_residual(self):
        root = private.expected_location(self.app, "pyright", private.BACKEND_MASON)
        tool(root / "pyright-langserver")
        (root / "mason-receipt.json").write_text('{"source":{"id":"manual@1"}}')
        state = self.assertStatus("pyright", private.RESIDUAL,
                                  "unrecorded-directory")
        self.assertFalse(state["installed"])
        self.assertTrue(root.is_dir())

    def test_record_plus_valid_content_is_healthy(self):
        self.save_release()
        state = self.assertStatus("typst", private.HEALTHY, "valid")
        self.assertTrue(state["installed"])
        self.assertEqual(state["version"], "typst 0.15.1")

    def test_health_ignores_provider_feature_and_runtime_binding(self):
        self.save_release()
        before = private.health(self.app, "typst")
        # Configuration, feature state, execution selection and plan are
        # deliberately outside this module and cannot alter the record health.
        import renorm_config
        catalog = renorm_config.Catalog(ROOT)
        config = catalog.default_config()
        config["features"]["pdf_preview"] = False
        config["dependencies"]["providers"]["typst"] = "shared"
        (self.app.CONFIG / "config.json").write_text(json.dumps(config))
        self.assertEqual(private.health(self.app, "typst"), before)
        self.assertStatus("typst", private.HEALTHY, "valid")

    def test_record_missing_files_is_broken_missing(self):
        root = self.save_release()["location"]
        import shutil
        shutil.rmtree(root)
        self.assertStatus("typst", private.BROKEN, "missing")
        self.assertTrue(private.has_record(self.app, "typst"))

    def test_record_incomplete_files_are_broken_incomplete(self):
        self.save_release(members=("typst", "LICENSE"))
        (private.expected_location(self.app, "typst", private.BACKEND_RELEASE)
         / "LICENSE").unlink()
        self.assertStatus("typst", private.BROKEN, "incomplete")

    def test_corrupt_content_is_broken_without_removing_record(self):
        self.save_release()
        entry = (private.expected_location(self.app, "typst", private.BACKEND_RELEASE)
                 / "typst")
        entry.write_text("#!/bin/sh\nprintf '%s\\n' 'tampered'\n")
        self.assertStatus("typst", private.BROKEN, "corrupt")
        self.assertTrue(private.has_record(self.app, "typst"))

    def test_pin_mismatch_is_broken(self):
        record = self.save_release()
        records = private.load(self.app)
        record = dict(record, pin="0" * 64)
        private.save(self.app, private.set_record(records, "typst", record))
        self.assertStatus("typst", private.BROKEN, "pin-mismatch")

    def test_symlink_replacement_is_broken_unsafe_path(self):
        self.save_release()
        entry = (private.expected_location(self.app, "typst", private.BACKEND_RELEASE)
                 / "typst")
        entry.unlink()
        entry.symlink_to("/bin/sh")
        self.assertStatus("typst", private.BROKEN, "unsafe-path")

    def test_unexpected_extra_file_affects_health_but_not_directory_ownership(self):
        self.save_release()
        root = private.expected_location(self.app, "typst", private.BACKEND_RELEASE)
        (root / "extra").write_text("extra content")
        self.assertStatus("typst", private.BROKEN, "corrupt")
        self.assertTrue((root / "extra").is_file())

    def test_mason_latest_resolves_once_and_repair_keeps_version(self):
        targets = private.mason_targets(self.app, ["pyright", "tinymist"])
        self.assertEqual(targets["pyright"], "latest")
        self.assertEqual(targets["tinymist"], "v0.15.14")
        record = self.save_mason(version="1.2.345")
        self.assertEqual(record["pin"], "1.2.345")
        self.assertStatus("pyright", private.HEALTHY)
        (Path(record["location"]) / "mason-receipt.json").unlink()
        self.assertStatus("pyright", private.BROKEN)
        self.assertEqual(private.mason_targets(self.app), {"pyright": "1.2.345"})
        with self.assertRaises(RuntimeError):
            self.save_mason(version="latest")
        with self.assertRaises(RuntimeError):
            self.save_mason(version="1.2.345", receipt_version="1.2.346")

    def test_mason_receipt_proves_health_and_invalid_receipt_is_broken(self):
        self.save_mason()
        self.assertStatus("pyright", private.HEALTHY, "valid")
        receipt = (private.expected_location(self.app, "pyright", private.BACKEND_MASON)
                   / "mason-receipt.json")
        receipt.write_text(json.dumps({"source": {"id": "pkg:github/example/pyright@9.9.9"}}))
        self.assertStatus("pyright", private.BROKEN, "receipt-invalid")

    def test_mason_missing_receipt_is_broken(self):
        self.save_mason()
        (private.expected_location(self.app, "pyright", private.BACKEND_MASON)
         / "mason-receipt.json").unlink()
        self.assertStatus("pyright", private.BROKEN, "receipt-invalid")

    def test_permission_denied_is_pending_not_broken(self):
        self.save_release()
        root = private.expected_location(self.app, "typst", private.BACKEND_RELEASE)
        root.chmod(0)
        self.addCleanup(root.chmod, 0o755)
        if os.geteuid() == 0:
            self.skipTest("root can read chmod 0 paths")
        self.assertStatus("typst", private.PENDING, "uninspectable")

    def test_pending_does_not_become_broken_and_is_not_modified(self):
        self.save_release()
        records_before = private.record_path(self.app).read_bytes()
        root = private.expected_location(self.app, "typst", private.BACKEND_RELEASE)
        root.chmod(0)
        self.addCleanup(root.chmod, 0o755)
        if os.geteuid() == 0:
            self.skipTest("root can read chmod 0 paths")
        first = private.health(self.app, "typst")
        second = private.health(self.app, "typst")
        self.assertEqual(first["status"], private.PENDING)
        self.assertEqual(first, second)
        self.assertEqual(private.record_path(self.app).read_bytes(), records_before)

    def test_old_schema_and_corrupt_file_rejected_read_only(self):
        path = private.record_path(self.app)
        for content in (
            json.dumps({"schema": 3, "installations": {}}),
            json.dumps({"schema": 4, "installations": {}}),
            "{not json",
            json.dumps({"schema": 5, "installations": {}, "selected": {}}),
        ):
            path.write_text(content)
            before = path.read_bytes()
            with self.assertRaises(private.FormatError):
                private.load(self.app)
            with self.assertRaises(private.FormatError):
                private.save(self.app, private.empty())
            self.assertEqual(path.read_bytes(), before)

    def test_symlink_record_file_is_rejected(self):
        target = self.base / "elsewhere.json"
        target.write_text(json.dumps(private.empty()))
        private.record_path(self.app).symlink_to(target)
        with self.assertRaises(private.FormatError):
            private.load(self.app)
        self.assertTrue(private.record_path(self.app).is_symlink())

    def test_records_are_atomic_and_private(self):
        self.save_release()
        path = private.record_path(self.app)
        info = path.lstat()
        self.assertTrue(stat.S_ISREG(info.st_mode))
        self.assertEqual(stat.S_IMODE(info.st_mode) & 0o077, 0)
        self.assertEqual(json.loads(path.read_text())["schema"], private.SCHEMA_VERSION)

    def test_removal_is_explicit_and_leaves_files_for_transaction(self):
        self.save_release()
        records = private.load(self.app)
        updated = private.drop_record(records, "typst")
        private.save(self.app, updated)
        state = self.assertStatus("typst", private.RESIDUAL, "unrecorded-directory")
        self.assertFalse(state["installed"])

    def test_startup_schema_check_rejects_old_record_and_legacy_state_read_only(self):
        import renorm_deps
        record = private.record_path(self.app)
        for old_schema in (3, 4):
            record.write_text(json.dumps({"schema": old_schema, "installations": {}}))
            before = record.read_bytes()
            with self.assertRaises(RuntimeError):
                renorm_deps.require_current_schema(self.app)
            self.assertEqual(record.read_bytes(), before)
        record.unlink()
        state = self.app.STATE / "dependencies.json"
        state.write_text(json.dumps({"apt": {}, "files": {}, "mason": {"ruff": {}}}))
        state_before = state.read_bytes()
        with self.assertRaises(RuntimeError):
            renorm_deps.require_current_schema(self.app)
        self.assertEqual(state.read_bytes(), state_before)



if __name__ == "__main__":
    unittest.main()
