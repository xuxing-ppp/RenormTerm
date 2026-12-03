#!/usr/bin/env python3
"""Release reproducibility and isolated application registration."""

import gzip
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import renorm_deployment as deployment


class DistributionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory(prefix="rtd-", dir="/tmp")
        cls.addClassCleanup(temp.cleanup)
        cls.base = Path(temp.name)
        cls.checkout = cls.base / "src"
        cls.checkout.mkdir()
        extra = ["scripts/release-files.txt", "scripts/package_release.py"]
        allowed = (ROOT / extra[0]).read_text().splitlines()
        for name in allowed + extra:
            destination = cls.checkout / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, destination)
        subprocess.run(["git", "init", "-q", str(cls.checkout)], check=True)
        deployment.git(cls.checkout, "add", "--", ".")
        deployment.git(cls.checkout, "-c", "user.name=Test", "-c", "user.email=test@example.org",
                       "-c", "commit.gpgsign=false", "commit", "-qm", "Distribution fixture")
        cls.revision = deployment.git(cls.checkout, "rev-parse", "HEAD").decode().strip()
        cls.archive = cls.build("official", "release")
        with tarfile.open(cls.archive) as tar:
            tar.extractall(cls.base / "relocated", filter="data")
        cls.root = (cls.base / "relocated/renormterm").resolve()

    @classmethod
    def build(cls, mode, folder):
        args = ["--version", "0.1.0", "--revision", cls.revision] if mode == "official" else []
        result = cls.package("build", "--" + mode, "--output-dir", cls.base / folder, *args)
        return Path(result.stdout.strip())

    @classmethod
    def package(cls, *args, check=True):
        return subprocess.run(
            [sys.executable, "-B", cls.checkout / "scripts/package_release.py", *args],
            check=check, capture_output=True, text=True, cwd=cls.base,
        )

    def test_official_ignores_worktree_and_local_records_dirty_payload(self):
        clean = self.build("local", "clean")
        overlay = self.checkout / "config/tmux.conf"
        original = overlay.read_bytes()
        secret = self.checkout / "bin/not-for-release.py"
        try:
            secret.write_text("test sentinel")
            self.assertEqual(clean.read_bytes(), self.build("local", "ignored").read_bytes())
            overlay.write_bytes(original + b"\n# Local change\n")
            dirty = self.build("local", "dirty")
            self.assertNotEqual(clean.name, dirty.name)
            self.assertEqual(self.archive.read_bytes(), self.build("official", "repeat").read_bytes())
            for archive, expected in ((clean, False), (dirty, True)):
                with tarfile.open(archive) as tar:
                    meta = deployment.artifact_metadata(json.load(tar.extractfile("renormterm/artifact.json")))
                    self.assertIs(meta["dirty"], expected)
                    self.assertEqual(meta["revision"], self.revision)
                    self.assertNotIn("renormterm/bin/not-for-release.py", tar.getnames())
            allowlist = self.checkout / "scripts/release-files.txt"
            original_allowlist = allowlist.read_bytes()
            try:
                allowlist.write_text("invalid local allowlist\n")
                self.assertEqual(self.archive.read_bytes(), self.build("official", "pinned").read_bytes())
            finally:
                allowlist.write_bytes(original_allowlist)
        finally:
            overlay.write_bytes(original)
            secret.unlink(missing_ok=True)

    def test_verify_rejects_invalid_archive_and_payload(self):
        self.package("verify", self.archive)
        bad = self.base / "bad.tar.gz"
        with tarfile.open(bad, "w:gz") as target, tarfile.open(self.archive) as source:
            for member in source:
                data = source.extractfile(member).read()
                if member.name.endswith("/config/tmux.conf"):
                    data = b"x" + data[1:]
                target.addfile(member, io.BytesIO(data))
        checksum = bad.with_suffix(".gz.sha256")
        checksum.write_text(f"{deployment.sha256(bad.read_bytes())}  {bad.name}\n")
        result = self.package("verify", bad, check=False)
        self.assertIn("failed verification", result.stderr)
        bad.write_bytes(gzip.compress(b"failure"))
        result = self.package("verify", bad, check=False)
        self.assertIn("SHA-256 does not match", result.stderr)

    def isolated(self):
        temp = TemporaryDirectory(prefix="env-", dir=self.base)
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        values = {"HOME": root / "h", "TMPDIR": root / "t",
                  "XDG_CONFIG_HOME": root / "conf", "XDG_DATA_HOME": root / "d",
                  "XDG_STATE_HOME": root / "s", "XDG_CACHE_HOME": root / "c",
                  "XDG_RUNTIME_DIR": root / "r"}
        for path in values.values():
            path.mkdir(mode=0o700)
        return dict({key: str(path) for key, path in values.items()},
                    PATH=os.defpath, RENORM_PYTHON=sys.executable, TERM="xterm-256color")

    def test_relocated_cli_and_install_plan(self):
        env = self.isolated()
        for name in (".git", "tests", "scripts"):
            self.assertFalse((self.root / name).exists())
        for args in (("--help",), ("manage", "--help"),
                     ("manage", "install", "--dry-run", "--manual", "--pilot")):
            result = subprocess.run(
                [sys.executable, "-B", self.root / "bin/renorm", *args], env=env, cwd=env["HOME"],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Configuration: minimal", result.stdout)
        self.assertFalse((Path(env["HOME"]) / ".local/bin/renorm").exists())
        doctor = subprocess.run(
            [sys.executable, "-B", self.root / "bin/renorm", "manage", "doctor"],
            env=env, cwd=env["HOME"], capture_output=True, text=True,
        )
        self.assertIn("Application ownership: user", doctor.stdout)
        self.assertIn("Deployment: unregistered", doctor.stdout)
        self.assertNotIn("Traceback", doctor.stderr)

    def load_app(self, env):
        loader = importlib.machinery.SourceFileLoader("distribution_fixture", str(self.root / "bin/renorm"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        app = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, env, clear=True):
            sys.modules[loader.name] = app
            loader.exec_module(app)
        self.addCleanup(sys.modules.pop, loader.name)
        return app

    def test_checkout_legacy_manifest_and_external_ownership(self):
        current = {"root": str(self.checkout.resolve()), "revision": self.revision, "links": {}}
        app = SimpleNamespace(ROOT=self.checkout.resolve(), manifest=lambda: current)
        source = deployment.inspect(app)
        self.assertEqual(source["owner"], "checkout")
        self.assertTrue(source["registered"])
        self.assertEqual(deployment.revision_info(app, source)["revision"], self.revision)
        marker = app.ROOT / deployment.OWNER
        try:
            marker.write_text('{"owner":"external"}')
            external = deployment.inspect(app)
            self.assertEqual(external["owner"], "external")
            with self.assertRaisesRegex(RuntimeError, "externally managed"):
                deployment.check_install(app, current, external)
        finally:
            marker.unlink(missing_ok=True)

    def test_registration_preserves_user_ownership_and_rolls_back_on_failure(self):
        env = self.isolated()
        app = self.load_app(env)
        options = SimpleNamespace(dry_run=False, local=True, archives=None, pilot=True)
        original = app.replace_file

        def fail_manifest(path, data, mode):
            if path == app.MANIFEST:
                raise OSError("manifest write failure")
            return original(path, data, mode)

        with patch.dict(os.environ, env, clear=True), patch.object(
            deployment, "git", side_effect=AssertionError("An artifact must not query application Git")
        ), patch.object(app, "dependency_plan", return_value=(None, {}, {}, {})), patch.object(
            app, "setup_runtime", return_value=None
        ):
            with patch.object(app, "replace_file", side_effect=fail_manifest):
                with self.assertRaisesRegex(OSError, "manifest write failure"):
                    app.renorm_maintenance.install(app, options)
            self.assertFalse(app.ENTRY.is_symlink())
            self.assertFalse(app.MANIFEST.exists())
            with app.renorm_maintenance.locked(app):
                app.renorm_maintenance.install(app, options)
            self.assertEqual(app.ENTRY.resolve(), self.root / "bin/renorm")
            self.assertEqual(app.manifest()["application_owner"], "user")
            self.assertTrue(deployment.inspect(app)["registered"])
            self.assertEqual(app.renorm_maintenance.locked_update_blockers(app), [])
            current = app.manifest()
            app.MANIFEST.write_text(json.dumps(dict(current, artifact_id="0" * 64)))
            with self.assertRaisesRegex(RuntimeError, "different application or artifact"):
                app.renorm_maintenance.install(app, options)
            app.MANIFEST.write_text(json.dumps(current))
            with patch.object(app.renorm_maintenance, "_uninstall_blockers", return_value=[]):
                plan = app.renorm_maintenance.plan_uninstall(app)
                app.renorm_maintenance.apply_uninstall(app, plan)
            self.assertFalse(app.ENTRY.is_symlink())
            self.assertFalse(app.MANIFEST.exists())
            self.assertTrue((self.root / "bin/renorm").is_file())
            deployment.verify_tree(self.root, deployment.inspect(app)["artifact"])


if __name__ == "__main__":
    unittest.main()
