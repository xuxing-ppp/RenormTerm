#!/usr/bin/env python3
"""Release reproducibility and isolated application registration."""

from contextlib import nullcontext
import gzip
import importlib.machinery
import importlib.util
import array
import fcntl
import io
import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import subprocess
import sys
import tarfile
import termios
import time
from tempfile import TemporaryDirectory, mkdtemp
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import renorm_deployment as deployment
import renorm_maintenance as maintenance
import renorm_managed as managed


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

    def test_release_files_include_every_renorm_lua_module(self):
        allowed = set((ROOT / "scripts/release-files.txt").read_text().splitlines())
        modules = {
            path.relative_to(ROOT).as_posix()
            for path in (ROOT / "config/nvim/lua/renorm").rglob("*.lua")
        }
        self.assertEqual(modules - allowed, set())
        with tarfile.open(self.archive) as tar:
            self.assertIn("renormterm/config/nvim/lua/renorm/clipboard.lua", tar.getnames())
            self.assertIn("renormterm/config/shell/readline_state.c", tar.getnames())
            self.assertIn("renormterm/bin/renorm_reclaim_verify.py", tar.getnames())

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
        app.verify_reclamation = Mock(return_value=True)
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

    def managed_options(self, **overrides):
        return SimpleNamespace(**({
            "dry_run": False, "yes": True, "local": False, "archives": None,
            "pilot": True, "preset": None, "mode": None, "dep": [], "feature": [],
            "language": [], "component": [], "update": False,
        } | overrides))

    def test_managed_first_deployment_and_repeat(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True), patch.object(
            app, "dependency_plan", return_value=(None, {}, {}, {})
        ) as plan, patch.object(app, "setup_runtime", return_value=None) as runtime:
            with patch.object(sys.stdin, "isatty", return_value=True), patch("builtins.input", return_value="n"):
                with self.assertRaisesRegex(RuntimeError, "Deployment cancelled"):
                    managed.deploy(app, self.managed_options(local=True, yes=False))
            self.assertFalse(managed.store(app).exists())
            managed.deploy(app, self.managed_options())
            recorded = app.MANIFEST.read_bytes()
            target = Path(app.manifest()["root"])
            self.assertEqual(target.parent, Path(env["XDG_DATA_HOME"]) / "renormterm-app/versions")
            self.assertEqual(app.ENTRY.resolve(), target / "bin/renorm")
            self.assertTrue(managed.owned(app, target, app.manifest()["artifact_id"]))
            self.assertEqual(app.manifest()["lifecycle"], managed.LIFECYCLE)
            self.assertFalse(managed.pending(app))
            with managed.using_root(app, target):
                self.assertEqual(deployment.inspect(app)["owner"], "renormterm")
            managed.deploy(app, self.managed_options())
            self.assertEqual(app.MANIFEST.read_bytes(), recorded)
            plan.assert_called_once()
            runtime.assert_called_once()

    def test_managed_refuses_unowned_links_and_version_directories(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True):
            app.ENTRY.parent.mkdir(parents=True)
            app.ENTRY.write_text("user executable")
            with self.assertRaisesRegex(RuntimeError, "Conflicting unowned path"):
                managed.deploy(app, self.managed_options())
            self.assertEqual(app.ENTRY.read_text(), "user executable")
            app.ENTRY.unlink()
            artifact = deployment.inspect(app)["artifact"]
            target = managed.version_path(app, artifact["artifact_id"])
            managed.private_directory(managed.store(app), create=True)
            managed.private_directory(target.parent, create=True)
            target.mkdir(mode=0o700)
            sentinel = target / "user data"
            sentinel.touch()
            with self.assertRaisesRegex(RuntimeError, "Conflicting unowned application directory"):
                managed.deploy(app, self.managed_options())
            self.assertTrue(sentinel.is_file())
            self.assertFalse(app.MANIFEST.exists())

    def checkout_fixture(self, app):
        previous = app.paths(self.checkout.resolve())
        for path, target in previous.items():
            app.replace_deployment_link(path, target)
        app.STATE.mkdir(mode=0o700)
        app.RUNTIME_DATA.mkdir(parents=True)
        stamp = app.RUNTIME_DATA / ".locks"
        stamp.write_text(app.lock_hash())
        app.MANIFEST.write_text(json.dumps({
            "root": str(self.checkout.resolve()), "revision": self.revision,
            "python": sys.executable, "links": {str(p): str(t) for p, t in previous.items()},
        }))
        app.MANIFEST.chmod(0o600)
        for path in (app.CONFIG / "config.json", app.STATE / "dependencies.json"):
            path.write_text('{"preserve": true}')
        (app.STATE / "managed").mkdir(mode=0o700)
        record = app.STATE / "managed/index.json"
        record.write_text('{"version":2,"workspaces":{},"terminals":{}}')
        return previous, (stamp, app.CONFIG / "config.json", app.STATE / "dependencies.json", record)

    def test_checkout_migration_blocks_active_state_and_preserves_data(self):
        env = self.isolated()
        app = self.load_app(env)
        previous, paths = self.checkout_fixture(app)
        original = {path: path.read_bytes() for path in (*paths, app.MANIFEST)}
        with patch.dict(os.environ, env, clear=True), patch.object(
            app.renorm_maintenance, "_uninstall_blockers", return_value=["detached workspace"]
        ) as blockers, patch.object(app, "runtime_repairs", return_value={}), patch.object(
            app, "setup_runtime", side_effect=AssertionError("migration must reuse the runtime")
        ), patch.object(app.Manager, "systemctl", return_value=SimpleNamespace(stdout="inactive")):
            with self.assertRaisesRegex(RuntimeError, "detached workspace"):
                managed.deploy(app, self.managed_options())
            self.assertEqual(app.MANIFEST.read_bytes(), original[app.MANIFEST])
            self.assertEqual(app.ENTRY.readlink(), previous[app.ENTRY])
            blockers.return_value = []
            managed.deploy(app, self.managed_options(dry_run=True))
            self.assertFalse(managed.store(app).exists())
            real_replace = app.replace_deployment_link

            def fail_last(path, target):
                if path == app.ENTRY and Path(target) != previous[app.ENTRY]:
                    raise OSError("interrupted link switch")
                real_replace(path, target)

            with patch.object(app, "replace_deployment_link", side_effect=fail_last):
                with self.assertRaisesRegex(OSError, "interrupted link switch"):
                    managed.deploy(app, self.managed_options())
            self.assertEqual(app.MANIFEST.read_bytes(), original[app.MANIFEST])
            self.assertEqual({p: p.readlink() for p in previous}, previous)
            self.assertFalse(managed.pending(app))
            managed.deploy(app, self.managed_options())
            self.assertNotEqual(app.ENTRY.readlink(), previous[app.ENTRY])
            self.assertTrue(self.checkout.is_dir())
            self.assertEqual(app.manifest()["python"], sys.executable)
            for path in paths:
                self.assertEqual(path.read_bytes(), original[path])

    def test_linux_migration_checks_detached_and_unverified_scope(self):
        env = self.isolated()
        app = self.load_app(env)
        previous, _paths = self.checkout_fixture(app)
        manager = SimpleNamespace(store=app.STATE / "managed", reaper="test-reaper")
        manager.locked = lambda: nullcontext({"workspaces": {"isolated": {}}, "terminals": {}})
        manager.systemctl = lambda *args: SimpleNamespace(stdout="inactive")
        migration = SimpleNamespace(_uninstall_blockers=lambda app, **_: [])
        with patch.object(app, "host", SimpleNamespace(MANAGED=True)), patch.object(
            app, "manager", return_value=manager
        ):
            for result in ({"12345"}, None):
                manager.scope = lambda *args: result
                with self.assertRaisesRegex(RuntimeError, "active or unverified"):
                    managed.check_inactive(app, migration)
        self.assertEqual(app.ENTRY.readlink(), previous[app.ENTRY])

    def test_verified_periodic_reaper_timer_is_not_a_preflight_blocker(self):
        env = self.isolated()
        app = self.load_app(env)
        app.manager()
        manager = SimpleNamespace(store=app.STATE / "managed", reaper="test-reaper")
        manager.store.mkdir(mode=0o700, parents=True, exist_ok=True)
        manager.locked = lambda: nullcontext({"workspaces": {}, "terminals": {}})
        manager.systemctl = lambda *args: SimpleNamespace(
            stdout="active" if args[-1].endswith(".timer") else "inactive")
        migration = SimpleNamespace(_uninstall_blockers=lambda app, **_: [])
        with patch.object(app, "host", SimpleNamespace(MANAGED=True)), patch.object(
                app, "manager", return_value=manager):
            managed.check_inactive(app, migration)

    def test_activation_recovery_uses_manifest_commit_point(self):
        env = self.isolated()
        app = self.load_app(env)
        previous, _paths = self.checkout_fixture(app)
        metadata = deployment.inspect(app)["artifact"]
        root = managed.stage(app, app.ROOT, metadata, dry_run=False)
        targets = app.paths(root)
        current = app.manifest()
        target_record = dict(current, root=str(root), application_owner="renormterm",
                             artifact_id=metadata["artifact_id"],
                             links={str(p): str(t) for p, t in targets.items()})
        record = deployment.canonical(target_record)
        replace = app.replace_file

        def interrupt_manifest(path, data, mode):
            if path == app.MANIFEST:
                raise OSError("manifest write interrupted")
            replace(path, data, mode)

        with patch.object(app, "replace_file", side_effect=interrupt_manifest):
            # Simulate process death by leaving the undo callbacks unrun.
            rollback = app.RollbackStack()
            with self.assertRaisesRegex(OSError, "interrupted"):
                managed.activate(app, current, targets, record, rollback, managed=True)
        self.assertTrue(managed.pending(app))
        with patch.object(managed, "check_inactive", side_effect=RuntimeError("active workspace")):
            with self.assertRaisesRegex(RuntimeError, "active workspace"):
                managed.recover(app)
        self.assertTrue(managed.pending(app))
        with patch.object(managed, "check_inactive"):
            managed.recover(app)
        self.assertEqual({p: p.readlink() for p in previous}, previous)
        self.assertEqual(app.manifest(), current)
        rollback = app.RollbackStack()
        managed.activate(app, current, targets, record, rollback, managed=True)
        self.assertTrue(managed.pending(app))
        managed.recover(app)
        self.assertEqual({p: p.readlink() for p in targets}, targets)
        self.assertEqual(app.manifest(), target_record)
        self.assertFalse(managed.pending(app))

    @unittest.skipIf(os.getuid() == 0, "bootstrap requires a non-root account")
    def test_shell_bootstrap_uses_tty_or_explicit_confirmation_and_verifies_download(self):
        env = self.isolated()
        user_bin = Path(env["HOME"]) / "bin"
        user_bin.mkdir()
        mock = user_bin / "curl"
        mock.write_text("""#!/bin/sh
if [ "${MOCK_DOWNLOAD_FAILURE:-}" ]; then exit 22; fi
while [ "$#" -gt 1 ]; do
    if [ "$1" = -o ]; then output=$2; shift; fi
    shift
done
case "$1" in
    */releases/latest) printf '%s' "https://github.com/xuxing-ppp/RenormTerm/releases/tag/v0.1.0" ;;
    */v0.1.0/renormterm-0.1.0.tar.gz) cp "$MOCK_ARCHIVE" "$output" ;;
    */v0.1.0/renormterm-0.1.0.tar.gz.sha256)
        if [ "${MOCK_BAD_HASH:-}" ]; then echo invalid > "$output"
        else cp "$MOCK_ARCHIVE.sha256" "$output"; fi ;;
    *) exit 22 ;;
esac
""")
        mock.chmod(0o700)
        env.update(PATH=str(user_bin) + ":" + env["PATH"], MOCK_ARCHIVE=str(self.archive))
        script = (ROOT / "install.sh").read_text()

        def run(*args, **overrides):
            return subprocess.run(["/bin/sh", "-s", "--", *args], input=script,
                                  env=dict(env, **overrides), cwd=env["HOME"],
                                  capture_output=True, text=True, start_new_session=True)

        without_tty = run("--archive", str(self.archive))
        self.assertIn("Pass --yes", without_tty.stderr)
        for flags in (("--yes", "--interactive"), ("--interactive", "--yes")):
            conflict = run("--archive", str(self.archive), *flags)
            self.assertIn("conflicting interaction options", conflict.stderr)
        for options in ([], ["--version", "0.1.0"], ["--archive", str(self.archive)]):
            result = run("--preset", "minimal", *options, "--dry-run", "--manual", "--pilot")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("renormterm-app/versions/", result.stdout)
        failed = run("--dry-run", MOCK_DOWNLOAD_FAILURE="1")
        self.assertIn("could not resolve", failed.stderr)
        bad = run("--version", "v0.1.0", "--yes", MOCK_BAD_HASH="1")
        self.assertIn("SHA-256 does not match", bad.stderr)
        marker = Path(env["HOME"]) / "executed-unverified-launcher"
        launcher = f"from pathlib import Path\nPath({str(marker)!r}).touch()\n".encode()
        for preserve_member_hash in (True, False):
            archive = Path(env["HOME"]) / "malformed.tar.gz"
            with tarfile.open(self.archive) as source, tarfile.open(archive, "w:gz") as target:
                for member in source:
                    content = source.extractfile(member).read()
                    if member.name == "renormterm/bin/renorm":
                        content = launcher
                    elif member.name == "renormterm/artifact.json" and not preserve_member_hash:
                        metadata = json.loads(content)
                        metadata["files"]["bin/renorm"]["sha256"] = deployment.sha256(launcher)
                        content = deployment.canonical(metadata)
                    member.size = len(content)
                    target.addfile(member, io.BytesIO(content))
            archive.with_name(archive.name + ".sha256").write_text(
                f"{deployment.sha256(archive.read_bytes())}  {archive.name}\n")
            result = run("--archive", str(archive), "--yes", "--dry-run")
            self.assertNotEqual(result.returncode, 0)
            expected = "file failed verification" if preserve_member_hash else "identity does not match"
            self.assertIn(expected, result.stderr)
            self.assertFalse(marker.exists())
        self.assertFalse((Path(env["XDG_DATA_HOME"]) / "renormterm-app").exists())
        self.assertFalse((Path(env["HOME"]) / ".local/bin/renorm").exists())

    def altered_artifact(self, label, member):
        path = self.checkout / member
        original = path.read_bytes()
        try:
            suffix = b"\n" if member.endswith(".json") else f"\n# {label}\n".encode()
            path.write_bytes(original + suffix)
            archive = self.build("local", label)
        finally:
            path.write_bytes(original)
        with tarfile.open(archive) as tar:
            tar.extractall(self.base / label, filter="data")
        return (self.base / label / "renormterm").resolve()

    def lifecycle_fixture(self, app):
        options = self.managed_options()
        with patch.object(app, "dependency_plan", return_value=(None, {}, {}, {})), patch.object(
            app, "setup_runtime", return_value=None
        ):
            managed.deploy(app, options)
        app.RUNTIME_DATA.mkdir(parents=True)
        (app.RUNTIME_DATA / "dependencies.json").write_text('{"selected": {}}')
        (app.RUNTIME_DATA / ".locks").write_text(app.lock_hash())
        app.renorm_config.save(app, app.renorm_config.Catalog(app.ROOT).default_config())
        return app.manifest()["artifact_id"]

    def test_managed_package_token_installing_uses_committed_manifest_evidence(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True), patch.object(managed, "check_inactive"):
            self.lifecycle_fixture(app)
            maintenance = app.renorm_maintenance
            digest = deployment.sha256(app.renorm_config.snapshot(app))
            txid = "a" * 32
            root = app.DATA / (".package-txn-" + txid)
            root.mkdir(parents=True)
            maintenance._write_package_journal(app, {
                "version": 1, "state": "installing", "txid": txid, "root": str(root),
                "base": digest, "target": digest,
                "entries": [], "shared": [], "private": [], "mason": [],
            })
            maintenance._write_package_token(app, {
                "version": 1, "state": "installing", "base": digest, "target": digest,
                "txid": txid,
                "manifest": deployment.sha256(app.MANIFEST.read_bytes()),
            })
            with managed.using_root(app, Path(app.manifest()["root"])), maintenance.locked(app):
                pass
            self.assertFalse(maintenance._package_journal(app).exists())
            self.assertFalse(maintenance._package_token(app).exists())
            self.assertFalse(root.exists())

    def test_managed_package_token_installing_before_manifest_stays_conservative(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True), patch.object(managed, "check_inactive"):
            self.lifecycle_fixture(app)
            maintenance = app.renorm_maintenance
            digest = deployment.sha256(app.renorm_config.snapshot(app))
            txid = "b" * 32
            root = app.DATA / (".package-txn-" + txid)
            root.mkdir(parents=True)
            maintenance._write_package_journal(app, {
                "version": 1, "state": "installing", "txid": txid, "root": str(root),
                "base": digest, "target": digest,
                "entries": [], "shared": [], "private": [], "mason": [],
            })
            maintenance._write_package_token(app, {
                "version": 1, "state": "installing", "base": digest, "target": digest,
                "txid": txid, "manifest": deployment.sha256(b"uncommitted manifest"),
            })
            with managed.using_root(app, Path(app.manifest()["root"])):
                with self.assertRaisesRegex(RuntimeError, "Cannot prove"):
                    with maintenance.locked(app):
                        pass
            self.assertTrue(maintenance._package_journal(app).exists())
            self.assertTrue(maintenance._package_token(app).exists())
            self.assertTrue(root.exists())

    def test_managed_package_token_before_manifest_restores_activation_and_keeps_evidence(self):
        env = self.isolated()
        app = self.load_app(env)
        target = self.altered_artifact("package-before-manifest", "config/tmux.conf")
        with patch.dict(os.environ, env, clear=True), patch.object(managed, "check_inactive"):
            self.lifecycle_fixture(app)
            maintenance = app.renorm_maintenance
            current = app.manifest()
            metadata = deployment.artifact_metadata(deployment.read_json(target, deployment.ARTIFACT))
            root = managed.stage(app, target, metadata, dry_run=False)
            targets = app.paths(root)
            info = dict(current, root=str(root), artifact_id=metadata["artifact_id"],
                        previous_artifact_id=current["artifact_id"],
                        links={str(path): str(dest) for path, dest in targets.items()})
            record = deployment.canonical(info)
            replace = app.replace_file

            def interrupt(path, data, mode):
                if path == app.MANIFEST:
                    raise OSError("manifest write interrupted")
                replace(path, data, mode)

            with patch.object(app, "replace_file", side_effect=interrupt):
                with self.assertRaisesRegex(OSError, "manifest write interrupted"):
                    managed.activate(app, current, targets, record, app.RollbackStack(), managed=True)
            self.assertTrue(managed.pending(app))
            digest = deployment.sha256(app.renorm_config.snapshot(app))
            txid = "c" * 32
            package_root = app.DATA / (".package-txn-" + txid)
            package_root.mkdir(parents=True)
            maintenance._write_package_journal(app, {
                "version": 1, "state": "installing", "txid": txid,
                "root": str(package_root), "base": digest, "target": digest,
                "entries": [], "shared": [], "private": [], "mason": [],
            })
            maintenance._write_package_token(app, {
                "version": 1, "state": "installing", "base": digest, "target": digest,
                "txid": txid, "manifest": deployment.sha256(record),
            })
            with managed.using_root(app, Path(current["root"])):
                with self.assertRaisesRegex(RuntimeError, "Cannot prove"):
                    with maintenance.locked(app):
                        pass
            self.assertFalse(managed.pending(app))
            self.assertEqual(app.manifest(), current)
            self.assertEqual({path: str(path.readlink()) for path in targets},
                             {path: str(dest) for path, dest in app.paths(Path(current["root"])).items()})
            self.assertTrue(maintenance._package_journal(app).exists())
            self.assertTrue(maintenance._package_token(app).exists())
            self.assertTrue(package_root.exists())

    def test_application_only_switch_rollback_retention_cleanup_and_uninstall(self):
        env = self.isolated()
        app = self.load_app(env)
        checked_versions = []

        def verification_failed(active):
            checked_versions.append(active.manifest()["artifact_id"])
            return False

        app.verify_reclamation.side_effect = verification_failed
        upgrades = [self.altered_artifact(label, "config/tmux.conf")
                    for label in ("second", "third", "fourth")]
        with patch.dict(os.environ, env, clear=True), patch.object(
            managed, "check_inactive"
        ) as activity, patch.object(app, "runtime_repairs", return_value={}), patch.object(
            managed, "runtime_compatible", return_value=True
        ):
            initial = self.lifecycle_fixture(app)
            self.assertEqual(checked_versions, [initial])
            config = app.renorm_config.snapshot(app)
            runtime = app.RUNTIME_DATA.stat().st_ino
            with patch.object(app, "setup_runtime", side_effect=AssertionError("application-only switch copied runtime")):
                with managed.using_root(app, upgrades[0]):
                    activity.side_effect = RuntimeError("active or detached workspace")
                    with self.assertRaisesRegex(RuntimeError, "detached"):
                        managed.deploy(app, self.managed_options(upgrade=True))
                    self.assertEqual(app.manifest()["artifact_id"], initial)
                    activity.side_effect = None
                    managed.deploy(app, self.managed_options(upgrade=True, dry_run=True))
                    self.assertEqual(checked_versions, [initial])
                    self.assertEqual(app.manifest()["artifact_id"], initial)
                    managed.deploy(app, self.managed_options(upgrade=True))
                second = app.manifest()["artifact_id"]
                self.assertEqual(app.manifest()["previous_artifact_id"], initial)
                with managed.using_root(app, Path(app.manifest()["root"])), patch.object(
                    app, "dependency_plan", return_value=(None, {}, {}, {})
                ), patch.object(app, "setup_runtime", return_value=None):
                    app.renorm_maintenance.install(app, self.managed_options())
                self.assertEqual(app.manifest()["previous_artifact_id"], initial)
                with managed.using_root(app, Path(app.manifest()["root"])):
                    managed.rollback_version(app, self.managed_options())
                self.assertEqual(app.manifest()["artifact_id"], initial)
                self.assertEqual(app.manifest()["previous_artifact_id"], second)
                self.assertEqual(checked_versions, [initial, second, second, initial])
                for target in upgrades[1:]:
                    with managed.using_root(app, target):
                        managed.deploy(app, self.managed_options(upgrade=True))
            current = app.manifest()
            self.assertEqual(app.RUNTIME_DATA.stat().st_ino, runtime)
            self.assertEqual(app.renorm_config.snapshot(app), config)
            versions = managed.store(app) / "versions"
            self.assertEqual({path.name for path in versions.iterdir()},
                             {current["artifact_id"], current["previous_artifact_id"]})
            # Publish an inactive artifact to exercise Cleanup. A user file
            # added under another version prevents automatic removal.
            extra = managed.stage(app, self.root,
                                  deployment.artifact_metadata(deployment.read_json(self.root, deployment.ARTIFACT)),
                                  dry_run=False)
            unowned = versions / ("0" * 64)
            unowned.mkdir()
            (unowned / "keep").touch()
            with managed.using_root(app, Path(current["root"])), patch.object(
                app.renorm_maintenance, "_uninstall_blockers", return_value=[]
            ), patch.object(app.renorm_maintenance, "activity", return_value={
                "sessions": [], "terminals": [], "previews": [], "unknown": False,
            }):
                clean = app.renorm_maintenance.plan_clean(app)
                self.assertIn(str(extra), [item["path"] for item in clean["items"]])
                selected = app.renorm_maintenance.select_clean(clean, [str(extra)])
                app.renorm_maintenance.apply_clean(app, selected)
                self.assertFalse(extra.exists())
                self.assertTrue(unowned.exists())
                plan = app.renorm_maintenance.plan_uninstall(app, keep={"runtime", "state"})
                self.assertEqual(sum(item["category"] == "application" for item in plan["items"]), 2)
                app.renorm_maintenance.apply_uninstall(app, plan)
            self.assertFalse(app.MANIFEST.exists())
            self.assertFalse(app.ENTRY.is_symlink())
            self.assertTrue((unowned / "keep").is_file())
            self.assertTrue(app.RUNTIME_DATA.exists())
            self.assertTrue(self.checkout.is_dir())

    def test_runtime_change_and_activation_failure_restore_both_generations(self):
        env = self.isolated()
        app = self.load_app(env)
        target = self.altered_artifact("changed-lock", "config/nvim/lazy-lock.json")
        with patch.dict(os.environ, env, clear=True), patch.object(
            managed, "check_inactive"
        ), patch.object(app, "runtime_repairs", return_value={}):
            initial = self.lifecycle_fixture(app)
            before = app.MANIFEST.read_bytes()
            old_lock = (app.RUNTIME_DATA / ".locks").read_text()
            deps = SimpleNamespace(
                saved=lambda: {"selected": {}}, catalog=app.renorm_config.Catalog(target),
                mason_receipts=lambda: {}, sync_mason_records=lambda *args, **kwargs: False,
            )

            def dependency_plan(options):
                self.assertTrue(options.dry_run and options.application_upgrade)
                options.plan_blockers = []
                options.mason_selection = []
                return deps, {}, {}, {}

            def prepare(*args, **kwargs):
                self.assertTrue(kwargs["prepare"])
                stage = Path(mkdtemp(prefix=".candidate-", dir=app.DATA))
                (stage / "runtime").mkdir()
                (stage / "runtime/.locks").write_text(app.lock_hash())
                return stage

            replace = app.replace_file

            def interrupted(path, data, mode):
                if path == app.MANIFEST and data != before:
                    raise OSError("manifest fault after runtime activation")
                replace(path, data, mode)

            with managed.using_root(app, target), patch.object(
                app, "dependency_plan", side_effect=dependency_plan
            ), patch.object(app, "check_multiplexer_switch"), patch.object(
                app, "setup_runtime", side_effect=prepare
            ) as runtime:
                with patch.object(app, "replace_file", side_effect=interrupted):
                    with self.assertRaisesRegex(OSError, "manifest fault"):
                        managed.deploy(app, self.managed_options(upgrade=True))
                self.assertEqual(app.MANIFEST.read_bytes(), before)
                self.assertEqual((app.RUNTIME_DATA / ".locks").read_text(), old_lock)
                self.assertFalse(managed.pending(app))
                managed.deploy(app, self.managed_options(upgrade=True))
                self.assertEqual(runtime.call_count, 2)
            self.assertNotEqual((app.RUNTIME_DATA / ".locks").read_text(), old_lock)
            self.assertEqual(app.manifest()["previous_artifact_id"], initial)
            self.assertFalse(list(app.DATA.glob(".candidate-*")))

    def test_interrupted_joint_activation_recovers_using_manifest_digest(self):
        env = self.isolated()
        app = self.load_app(env)
        target = self.altered_artifact("interrupted", "config/tmux.conf")
        with patch.dict(os.environ, env, clear=True), patch.object(managed, "check_inactive"):
            self.lifecycle_fixture(app)
            current = app.manifest()
            metadata = deployment.artifact_metadata(deployment.read_json(target, deployment.ARTIFACT))
            root = managed.stage(app, target, metadata, dry_run=False)
            targets = app.paths(root)
            info = dict(current, root=str(root), artifact_id=metadata["artifact_id"],
                        previous_artifact_id=current["artifact_id"],
                        links={str(path): str(dest) for path, dest in targets.items()})
            original = (app.RUNTIME_DATA / ".locks").read_bytes()
            for committed in (False, True):
                stage = Path(mkdtemp(prefix=".candidate-", dir=app.DATA))
                (stage / "runtime").mkdir()
                (stage / "runtime/.locks").write_text("staged runtime")
                evidence = managed.runtime_evidence(app, stage, (None, '{"mason": {}}'))
                undo = app.RollbackStack()
                replace = app.replace_file

                def interrupt(path, data, mode):
                    if path == app.MANIFEST:
                        raise OSError("process interrupted")
                    replace(path, data, mode)

                if committed:
                    managed.activate(app, current, targets, deployment.canonical(info), undo,
                                     managed=True, runtime=evidence)
                else:
                    with patch.object(app, "replace_file", side_effect=interrupt):
                        with self.assertRaisesRegex(OSError, "process interrupted"):
                            managed.activate(app, current, targets, deployment.canonical(info), undo,
                                             managed=True, runtime=evidence)
                self.assertTrue(managed.pending(app))
                managed.recover(app)
                self.assertEqual(app.manifest(), info if committed else current)
                self.assertEqual((app.RUNTIME_DATA / ".locks").read_bytes(),
                                 b"staged runtime" if committed else original)
                self.assertEqual(managed.dependency_receipt(app), '{"mason": {}}' if committed else None)
                self.assertFalse(stage.exists())
                self.assertFalse(managed.pending(app))


    def test_managed_reinstall_recovers_a_killed_runtime_config_and_receipt_commit(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True), patch.object(managed, "check_inactive"):
            self.lifecycle_fixture(app)
            config = app.renorm_config.Catalog(app.ROOT).default_config()
            config["features"]["git"] = True
            before_config = app.renorm_config.snapshot(app)
            old_runtime = (app.RUNTIME_DATA / ".locks").read_bytes()
            old_receipt = '{"mason": {"before": {}}}'
            new_receipt = '{"mason": {"after": {}}}'
            receipt = app.STATE / "dependencies.json"
            receipt.write_text(old_receipt)
            before_manifest = app.MANIFEST.read_bytes()
            root = Path(app.manifest()["root"])
            bashrc = app.HOME / ".bashrc"
            initial_bash = b"# Preserve the raw Bash startup bytes \xff"
            bashrc.write_bytes(initial_bash)
            bashrc.chmod(0o640)
            deps = SimpleNamespace(mason_receipts=dict)
            write = app.replace_file

            def prepare(*args, **kwargs):
                self.assertTrue(kwargs["prepare"])
                self.assertTrue(app.RUNTIME_DATA.is_dir())
                stage = Path(mkdtemp(prefix=".candidate-", dir=app.DATA))
                (stage / "runtime").mkdir()
                (stage / "runtime/.locks").write_text("new runtime")
                return stage

            for commit in (False, True):
                with self.subTest(commit=commit):
                    stop = app.MANIFEST if commit else bashrc

                    def kill_after(path, data, mode):
                        write(path, data, mode)
                        if path == stop:
                            os.kill(os.getpid(), signal.SIGKILL)

                    child = os.fork()
                    if child == 0:
                        try:
                            with managed.using_root(app, root), patch.object(
                                app, "dependency_plan", return_value=(deps, {}, {}, {})
                            ), patch.object(app, "setup_runtime", side_effect=prepare), patch.object(
                                managed, "staged_receipts", return_value=(old_receipt, new_receipt)
                            ), patch.object(app, "replace_file", side_effect=kill_after), patch.object(
                                app, "host", SimpleNamespace(LINUX=True, MANAGED=False)
                            ):
                                # The worker models the Linux Bash hook without accessing systemd.
                                with app.renorm_maintenance.locked(app):
                                    app.renorm_maintenance.install(
                                        app, self.managed_options(config_data=config, pilot=False))
                        except BaseException:
                            import traceback
                            traceback.print_exc()
                        finally:
                            os._exit(99)
                    _, status = os.waitpid(child, 0)
                    self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
                    self.assertTrue(managed.pending(app))
                    self.assertEqual(receipt.read_text(), new_receipt)
                    self.assertEqual(bashrc.read_bytes(), initial_bash + b"\n" + app.HOOK)
                    if not commit:
                        self.assertEqual(app.MANIFEST.read_bytes(), before_manifest)
                    with managed.using_root(app, root), app.renorm_maintenance.locked(app):
                        self.assertFalse(managed.pending(app))
                    self.assertEqual(receipt.read_text(), new_receipt if commit else old_receipt)
                    self.assertEqual(bashrc.read_bytes(),
                                     initial_bash + b"\n" + app.HOOK if commit else initial_bash)
                    self.assertEqual(bashrc.stat().st_mode & 0o777, 0o640)
                    self.assertEqual((app.RUNTIME_DATA / ".locks").read_bytes(),
                                     b"new runtime" if commit else old_runtime)
                    self.assertEqual(app.renorm_config.snapshot(app),
                                     (json.dumps(config, indent=2) + "\n").encode() if commit else before_config)
                    self.assertFalse(list(app.DATA.glob(".candidate-*")))

    def test_runtime_reuse_checks_required_recorded_tools_without_discovery(self):
        env = self.isolated()
        app = self.load_app(env)
        import renorm_deps
        app.RUNTIME_DATA.mkdir(parents=True)
        tool = app.RUNTIME_DATA / "core-tool"
        tool.touch(mode=0o700)
        selection = {"selected": {"core": "core-tool", "disabled": "missing"}}
        deps = SimpleNamespace(
            catalog=SimpleNamespace(required_tools=lambda *args: {"core", "compiler"}),
            names=["core", "disabled"], mason={"compiler": {"executable": "compiler"}},
            libraries={}, observation=nullcontext, mason_selection=lambda: ["compiler"],
            _mason_probe=lambda *args: ("valid", True),
        )
        with patch.object(renorm_deps, "Dependencies", return_value=deps):
            deps.check = lambda *args: ("invalid", "requires a newer version")
            self.assertFalse(managed.runtime_compatible(app, {}, selection))
            deps.check = lambda name, path: ("compatible", "") if path == tool else self.fail(name)
            self.assertFalse(managed.runtime_compatible(app, {}, {"selected": {}}))
            self.assertFalse(managed.runtime_compatible(app, {}, selection))
            wrapper = app.RUNTIME_DATA / "commands/core"
            wrapper.parent.mkdir()
            wrapper.write_text(renorm_deps.command_script("core", "core-tool"))
            wrapper.chmod(0o700)
            self.assertTrue(managed.runtime_compatible(app, {}, selection))
            deps._mason_probe = lambda *args: ("missing", False)
            self.assertFalse(managed.runtime_compatible(app, {}, selection))

    def test_uninstall_quarantine_rollback_failure_preserves_evidence_and_can_retry(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True), patch.object(managed, "check_inactive"), patch.object(
            app.renorm_maintenance, "_uninstall_blockers", return_value=[]
        ):
            self.lifecycle_fixture(app)
            root = Path(app.manifest()["root"])
            target = self.altered_artifact("uninstall-failure", "config/tmux.conf")
            extra = managed.stage(app, target, deployment.read_json(target, deployment.ARTIFACT), dry_run=False)
            with managed.using_root(app, root):
                plan = app.renorm_maintenance.plan_uninstall(app, keep={"runtime", "cache", "state"})
                journal = app.renorm_maintenance._clean_journal(app)
                rename = Path.rename
                renamed = []

                def fail_second(source, destination):
                    if source in {root, extra}:
                        if renamed:
                            raise OSError("second artifact rename failed")
                        renamed.append(source)
                    return rename(source, destination)

                actual_rename = os.rename

                def fail_restore(source, destination, **kwargs):
                    if "src_dir_fd" in kwargs:
                        raise OSError("rollback rename failed")
                    return actual_rename(source, destination, **kwargs)

                with patch.object(Path, "rename", fail_second), patch.object(os, "rename", fail_restore):
                    with self.assertRaisesRegex(RuntimeError, "rollback rename failed"):
                        app.renorm_maintenance.apply_uninstall(app, plan)
                self.assertFalse(app.MANIFEST.exists())
                self.assertFalse(app.ENTRY.is_symlink())
                self.assertEqual(json.loads(journal.read_text())["phase"], "staging")
                self.assertFalse(renamed[0].exists())
                with managed.using_root(app, self.checkout.resolve()):
                    app.clean(False)
                self.assertTrue(root.exists() and extra.exists())
                retry = app.renorm_maintenance.plan_uninstall(app)
                app.renorm_maintenance.apply_uninstall(app, retry)
                self.assertFalse(root.exists() or extra.exists() or journal.exists())
                self.assertTrue(app.RUNTIME_DATA.is_dir())

    def test_uninstall_prunes_empty_managed_store(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True), patch.object(managed, "check_inactive"), patch.object(
            app.renorm_maintenance, "_uninstall_blockers", return_value=[]
        ):
            self.lifecycle_fixture(app)
            store = managed.store(app)
            self.assertTrue(store.is_dir())
            with managed.using_root(app, Path(app.manifest()["root"])):
                plan = app.renorm_maintenance.plan_uninstall(app, keep={"runtime", "cache", "state"})
                app.renorm_maintenance.apply_uninstall(app, plan)
            self.assertFalse(store.exists())
            self.assertTrue(self.checkout.is_dir())

    def local_deploy_checkout(self):
        target = Path(mkdtemp(prefix="deploy-", dir=self.base)) / "src"
        shutil.copytree(self.checkout, target)
        script = target / "scripts/deploy-local.sh"
        script.write_bytes((ROOT / "scripts/deploy-local.sh").read_bytes())
        script.chmod(0o755)
        return target

    def test_local_deploy_runs_the_verified_installer(self):
        checkout = self.local_deploy_checkout()
        overlay = checkout / "config/tmux.conf"
        overlay.write_text(overlay.read_text() + "\n# local deploy\n")
        env = self.isolated()
        result = subprocess.run(
            ["/bin/sh", checkout / "scripts/deploy-local.sh", "--dry-run", "--manual", "--pilot"],
            env=env, cwd=checkout, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("renormterm-app/versions/", result.stdout)
        self.assertFalse((Path(env["XDG_DATA_HOME"]) / "renormterm-app").exists())
        self.assertEqual(list(Path(env["TMPDIR"]).glob("renorm-local.*")), [])

    def test_local_deploy_selects_first_migration_repeat_and_upgrade(self):
        checkout = self.local_deploy_checkout()
        overlay = checkout / "config/tmux.conf"
        overlay.write_text(overlay.read_text() + "\n# local deploy\n")
        (checkout / "install.sh").write_text("""#!/bin/sh
set -eu
: "${DEPLOY_LOG:?}"; : "${DEPLOY_ARCHIVE:?}"
archive=; previous=no
for arg in "$@"; do
    if [ "$previous" = yes ]; then archive=$arg; previous=no
    elif [ "$arg" = --archive ]; then previous=yes
    fi
done
[ -f "$archive" ] || exit 9
cp -- "$archive" "$DEPLOY_ARCHIVE"
printf '%s\\n' "$@" > "$DEPLOY_LOG"
""")
        env = self.isolated()
        env.update(DEPLOY_LOG=str(Path(env["TMPDIR"]) / "args"),
                   DEPLOY_ARCHIVE=str(Path(env["TMPDIR"]) / "artifact.tar.gz"))
        script = checkout / "scripts/deploy-local.sh"
        state = Path(env["XDG_STATE_HOME"]) / "renormterm/deployment.json"

        def run():
            result = subprocess.run(
                ["/bin/sh", script, "--dry-run", "--manual", "--pilot"],
                env=env, cwd=checkout, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            args = Path(env["DEPLOY_LOG"]).read_text().splitlines()
            self.assertTrue(Path(env["DEPLOY_ARCHIVE"]).is_file())
            built = Path(args[args.index("--archive") + 1])
            self.assertFalse(built.exists())
            return args

        first = run()
        self.assertNotIn("--upgrade", first)
        with tarfile.open(env["DEPLOY_ARCHIVE"]) as tar:
            metadata = json.load(tar.extractfile("renormterm/artifact.json"))
            self.assertTrue(metadata["dirty"])
            self.assertIn("# local deploy",
                          tar.extractfile("renormterm/config/tmux.conf").read().decode())
            identity = metadata["artifact_id"]

        state.parent.mkdir(parents=True)
        state.write_text(json.dumps({"application_owner": "renormterm", "artifact_id": identity}))
        self.assertNotIn("--upgrade", run())

        state.write_text(json.dumps({"application_owner": "renormterm", "artifact_id": "0" * 64}))
        self.assertIn("--upgrade", run())

        state.write_text(json.dumps({"root": str(checkout.resolve())}))
        self.assertNotIn("--upgrade", run())

        original = Path(env["TMPDIR"]) / "original-state/renormterm"
        original.mkdir(parents=True)
        (original / "deployment.json").write_text(
            json.dumps({"application_owner": "renormterm", "artifact_id": identity}))
        env["RENORM_ORIGINAL_XDG_STATE_HOME"] = str(original.parent)
        env["XDG_STATE_HOME"] = str(Path(env["TMPDIR"]) / "unused-state")
        self.assertNotIn("--upgrade", run())
        (original / "deployment.json").write_text(
            json.dumps({"application_owner": "renormterm", "artifact_id": "0" * 64}))
        self.assertIn("--upgrade", run())
        self.assertEqual(list(Path(env["TMPDIR"]).glob("renorm-local.*")), [])


    def test_preflight_blocker_prevents_any_reclamation(self):
        env = self.isolated()
        app = self.load_app(env)
        self.checkout_fixture(app)
        with patch.dict(os.environ, env, clear=True), \
                patch.object(app.renorm_maintenance, "deployment_reclaim") as reclaim, \
                patch.object(managed, "check_inactive", side_effect=RuntimeError("active workspace")):
            with self.assertRaisesRegex(RuntimeError, "active workspace"):
                managed.deploy(app, self.managed_options())
        reclaim.assert_not_called()

    def test_release_artifact_builds_and_runs_the_readline_helper(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("The Readline helper is Linux-only")
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True):
            manager = app.manager()
            helper = manager.readline_state_helper()
        self.assertIsNotNone(helper)
        self.assertTrue(Path(helper).is_file())
        state = Path(env["TMPDIR"]) / "readline-state"
        child_env = dict(env, TERM="xterm-256color", LD_PRELOAD=helper,
                         RENORM_READLINE_STATE=str(state))
        pid, descriptor = pty.fork()
        if not pid:
            try:
                os.execvpe("bash", ["bash", "--norc", "--noprofile", "-i"], child_env)
            finally:
                os._exit(127)
        try:
            def read_state(timeout=10):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    if state.is_file():
                        fields = state.read_text().split()
                        if len(fields) == 6 and fields[0] == "3":
                            return fields
                    time.sleep(.05)
                return None
            def fresh_clean(previous, timeout=10):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    fields = read_state(1)
                    if (fields and fields[3] == "0" and fields[5] == "0"
                            and state.is_file() and state.stat().st_mtime_ns > previous):
                        return fields
                    time.sleep(.02)
                return None
            self.assertIsNotNone(read_state(), "Readline helper did not publish initial state")
            for _ in range(2):
                before = state.stat().st_mtime_ns
                os.write(descriptor, b"\x03")
                fields = fresh_clean(before)
                self.assertIsNotNone(fields, "empty-prompt SIGINT did not republish a fresh clean state")
                self.assertEqual(fields[3], "0")
                self.assertEqual(fields[5], "0")
            os.write(descriptor, b"abc")
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                fields = read_state(1)
                if fields and int(fields[3]) > 0:
                    break
                time.sleep(.02)
            self.assertIsNotNone(fields, "Readline helper did not publish state")
            self.assertGreater(int(fields[3]), 0)
            os.write(descriptor, b"\x03")
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                fields = read_state(1)
                if fields and int(fields[3]) == 0 and int(fields[5]) == 0:
                    break
            self.assertIsNotNone(fields, "Readline helper did not clear state")
            self.assertEqual(fields[3], "0")
            self.assertEqual(fields[5], "0")
        finally:
            try:
                os.write(descriptor, b"\x15exit\r")
                time.sleep(.05)
            except OSError:
                pass
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass
            os.close(descriptor)

    def test_fresh_dry_run_does_not_create_management_state(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True), \
                patch.object(app.Manager, "systemctl",
                             return_value=SimpleNamespace(stdout="inactive", returncode=0)):
            managed.check_inactive(app, app.renorm_maintenance, dry_run=True)
        self.assertFalse((Path(env["XDG_STATE_HOME"]) / "renormterm/managed").exists())

    def test_cancelled_deployment_does_not_reclaim_or_change_reaper(self):
        env = self.isolated()
        app = self.load_app(env)
        self.checkout_fixture(app)
        with patch.dict(os.environ, env, clear=True), \
                patch.object(managed, "check_inactive"), \
                patch.object(app, "runtime_repairs", return_value={}), \
                patch.object(app.renorm_maintenance, "deployment_reclaim") as reclaim, \
                patch.object(app.renorm_maintenance, "reaper_quiescence") as quiesce, \
                patch.object(sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", return_value="n"):
            with self.assertRaisesRegex(RuntimeError, "Deployment cancelled"):
                managed.deploy(app, self.managed_options(yes=False))
        reclaim.assert_not_called()
        quiesce.assert_not_called()

    def test_installed_receipt_state_is_reported_before_worker_start(self):
        env = self.isolated()
        app = self.load_app(env)
        row = {"id": "f" * 32, "name": "Terminal", "workspace": "w" * 12,
               "task": "IDLE"}
        app.STATE.mkdir(mode=0o700, parents=True)
        app.MANIFEST.write_text(json.dumps({
            "root": "/tmp/installed-artifact", "lifecycle": managed.LIFECYCLE,
            "artifact_id": "a" * 64,
        }))
        host = Mock(wraps=app.host)
        host.DARWIN, host.LINUX, host.MANAGED = False, True, True
        with patch.dict(os.environ, env, clear=True), patch.object(app, "host", host), \
                patch.object(maintenance, "installed_reclaim_status",
                             return_value=("missing", "receipt not recorded", True)), \
                patch.object(maintenance.reclaim, "status",
                             side_effect=AssertionError("incoming receipt must not be used")):
            reason = maintenance.deployment_reclaim_reason(app, row)
        self.assertIn("installed reaper receipt is missing", reason)

    def test_deployment_reclaim_checks_live_pane_and_checkpoint_under_the_reaper_lock(self):
        app = self.load_app(self.isolated())
        control = app.manager()
        row = {"id": "e" * 32}
        pane = (False, False, 1, "/dev/null", False)
        host = SimpleNamespace(DARWIN=False, MANAGED=True)

        def diagnose(*args):
            fd = os.open(control.store, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
            return original_diagnose(*args)

        original_diagnose = maintenance.reclaim.diagnose
        with patch.object(app, "host", host), patch.object(app, "manager", return_value=control), \
                patch.object(control, "live", return_value={row["id"]: pane}), \
                patch.object(control, "scope", create=True, return_value={1}), \
                patch.object(maintenance.reclaim, "status", return_value=(True, "")), \
                patch.object(maintenance.reclaim, "diagnose", side_effect=diagnose):
            self.assertEqual(maintenance.deployment_reclaim_reason(app, row),
                             "the terminal is UNKNOWN (checkpoint_unreadable)")

    def test_deployment_preflight_only_clears_a_stale_blocker_for_verified_saved_rows(self):
        app = self.load_app(self.isolated())
        row = {"id": "f" * 32, "workspace": "project", "task": "IDLE"}
        store = app.STATE / "managed"
        store.mkdir(parents=True)
        control = SimpleNamespace(store=store, socket=store / "socket",
                                  live=lambda: {}, scope=lambda _: set(),
                                  locked=lambda: nullcontext({"workspaces": {"project": {"closed": True}}}),
                                  zellij_sessions=lambda **_: {}, terminals=Mock())
        host = SimpleNamespace(MANAGED=True)
        with patch.object(app, "host", host), patch.object(app, "manager", return_value=control), \
                patch.object(app, "manifest", return_value={"lifecycle": managed.LIFECYCLE}), \
                patch.object(maintenance, "activity", return_value={"previews": [], "unknown": False}), \
                patch.object(maintenance, "deployment_reclaim_reason",
                             return_value="the terminal pane is no longer live"):
            control.terminals.side_effect = [[row], [dict(row, task="Saved")]]
            self.assertEqual(maintenance._uninstall_blockers(app, defer_eligible=True), [])
            control.terminals.side_effect = [[row], []]
            self.assertIn("the terminal pane is no longer live",
                          maintenance._uninstall_blockers(app, defer_eligible=True)[0])

    def test_readline_fault_uses_bounded_backoff(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("The Readline helper is Linux-only")
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True):
            manager = app.manager()
            helper = manager.readline_state_helper()
        self.assertIsNotNone(helper)
        folder = Path(env["TMPDIR"]) / "readline-fault"
        folder.mkdir(mode=0o700)
        state = folder / "state"
        child_env = dict(env, TERM="xterm-256color", HOME=str(folder), LD_PRELOAD=helper,
                         RENORM_READLINE_STATE=str(state))
        pid, descriptor = pty.fork()
        if not pid:
            try:
                os.execvpe("bash", ["bash", "--norc", "--noprofile", "-i"], child_env)
            finally:
                os._exit(127)
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not state.is_file():
                time.sleep(.05)
            self.assertTrue(state.is_file(), "Readline helper did not publish initial state")
            folder.chmod(0o500)
            os.write(descriptor, b"echo FAULT-INPUT\r")
            time.sleep(.4)
            pending_fd = os.open(f"/proc/{pid}/fd/0", os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
            try:
                queued = array.array("i", [0])
                fcntl.ioctl(pending_fd, termios.FIONREAD, queued, True)
            finally:
                os.close(pending_fd)
            self.assertGreater(queued[0], 0, "The fault path consumed pending input")
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            first = int(fields[11]) + int(fields[12])
            time.sleep(1)
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            second = int(fields[11]) + int(fields[12])
            self.assertLess(second - first, 30, "EAGAIN path is busy-looping")
            folder.chmod(0o700)
            os.write(descriptor, b"\r")
            deadline = time.monotonic() + 5
            output = b""
            while time.monotonic() < deadline and b"FAULT-INPUT" not in output:
                ready, _, _ = select.select([descriptor], [], [], .1)
                if ready:
                    try:
                        output += os.read(descriptor, 65536)
                    except OSError:
                        break
            self.assertIn(b"FAULT-INPUT", output)
        finally:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass
            os.close(descriptor)
            folder.chmod(0o700)

    def test_darwin_dry_run_uses_fifo_wording(self):
        env = self.isolated()
        app = self.load_app(env)
        row = {"id": "9" * 32, "name": "Terminal", "workspace": "w" * 12,
               "task": "IDLE"}
        output = io.StringIO()
        host = Mock(wraps=app.host)
        host.DARWIN, host.LINUX, host.MANAGED = True, False, False
        with patch.dict(os.environ, env, clear=True), patch.object(app, "host", host), \
                patch.object(maintenance, "_uninstall_blockers", return_value=[]), \
                patch.object(maintenance, "deployment_eligible", return_value=[row]), \
                patch.object(maintenance, "deployment_reclaim_reason", return_value=None):
            with __import__("contextlib").redirect_stdout(output):
                managed.check_inactive(app, maintenance, dry_run=True)
        self.assertIn("cooperative FIFO release", output.getvalue())
        self.assertNotIn("installed reaper", output.getvalue())
        self.assertNotIn("freeze", output.getvalue())

    def test_installed_reaper_unit_requires_matching_executable_and_arguments(self):
        installed = "/opt/renorm"
        entry = installed + "/bin/renorm"
        output = (
            f"ExecStart={{ path=/usr/bin/true ; argv[]=/usr/bin/true {entry} _reap_terminals automatic ; }}\n"
            f"ExecStopPost={{ path=/usr/bin/true ; argv[]=/usr/bin/true {entry} _thaw_terminal ; }}\n"
        )
        control = SimpleNamespace(
            reaper="test-reaper",
            systemctl=Mock(return_value=SimpleNamespace(returncode=0, stdout=output)))
        self.assertFalse(maintenance._installed_reaper_unit(control, installed))

        output = (
            f"ExecStart={{ path={entry} ; argv[]={entry} _reap_terminals automatic ; }}\n"
            f"ExecStopPost={{ path={entry} ; argv[]={entry} _thaw_terminal ; }}\n"
        )
        control.systemctl.return_value.stdout = output
        self.assertTrue(maintenance._installed_reaper_unit(control, installed))

    def test_reaper_quiescence_does_not_restore_after_manifest_commit(self):
        env = self.isolated()
        app = self.load_app(env)
        control = SimpleNamespace(reaper="test-reaper", store=Path(env["XDG_STATE_HOME"]) / "renormterm/managed",
                                  systemctl=Mock(return_value=SimpleNamespace(returncode=0, stdout="inactive")),
                                  worker_args=Mock(return_value=[]))
        old = {"artifact_id": "a" * 64, "root": str(self.root), "application_owner": "renormterm"}
        new = {"artifact_id": "b" * 64, "root": str(self.root), "application_owner": "renormterm"}
        fake = SimpleNamespace(host=SimpleNamespace(DARWIN=False, MANAGED=True),
                               manager=Mock(return_value=control),
                               manifest=Mock(side_effect=[old, new]))
        with patch.object(maintenance, "_unit_active", side_effect=[True, False, False]), \
                patch.object(maintenance, "_wait_service_inactive", return_value=True), \
                patch.object(maintenance, "_reaper_timer_snapshot", return_value={
                    "active": "30s", "inactive": None, "runtime": "8s", "timeout": "2s"}), \
                patch.object(maintenance, "_installed_reaper_unit", return_value=True), \
                patch.object(maintenance, "_restore_reaper_timer") as restore:
            with self.assertRaisesRegex(RuntimeError, "recover"):
                with maintenance.reaper_quiescence(fake):
                    raise RuntimeError("recover failed")
        restore.assert_not_called()

    def test_reaper_quiescence_does_not_restore_with_journal_or_link_drift(self):
        env = self.isolated()
        app = self.load_app(env)
        state = Path(env["XDG_STATE_HOME"]) / "renormterm"
        state.mkdir(mode=0o700, parents=True)
        control = SimpleNamespace(reaper="test-reaper", store=state / "managed",
                                  systemctl=Mock(return_value=SimpleNamespace(returncode=0, stdout="inactive")),
                                  worker_args=Mock(return_value=[]))
        old = {"artifact_id": "a" * 64, "root": str(self.root), "application_owner": "renormterm",
               "links": {"entry": "old"}}
        fake = SimpleNamespace(host=SimpleNamespace(DARWIN=False, MANAGED=True),
                               manager=Mock(return_value=control),
                               manifest=Mock(return_value=old), STATE=state,
                               paths=Mock(return_value={}))
        (state / managed.JOURNAL).write_text("{}")
        with patch.object(maintenance, "_unit_active", side_effect=[True, False, False]), \
                patch.object(maintenance, "_wait_service_inactive", return_value=True), \
                patch.object(maintenance, "_reaper_timer_snapshot", return_value={
                    "active": "30s", "inactive": None, "runtime": "8s", "timeout": "2s"}), \
                patch.object(maintenance, "_installed_reaper_unit", return_value=True), \
                patch.object(maintenance.deployment, "read_json",
                             return_value={"artifact_id": "a" * 64}), \
                patch.object(maintenance, "_restore_reaper_timer") as restore:
            with self.assertRaisesRegex(RuntimeError, "recover"):
                with maintenance.reaper_quiescence(fake):
                    raise RuntimeError("recover failed")
        restore.assert_not_called()

        (state / managed.JOURNAL).unlink()
        with patch.object(maintenance, "_unit_active", side_effect=[True, False, False]), \
                patch.object(maintenance, "_wait_service_inactive", return_value=True), \
                patch.object(maintenance, "_reaper_timer_snapshot", return_value={
                    "active": "30s", "inactive": None, "runtime": "8s", "timeout": "2s"}), \
                patch.object(maintenance, "_installed_reaper_unit", return_value=True), \
                patch.object(maintenance.deployment, "read_json",
                             return_value={"artifact_id": "a" * 64}), \
                patch.object(maintenance, "_old_deployment_links_match", return_value=False), \
                patch.object(maintenance, "_restore_reaper_timer") as restore:
            with self.assertRaisesRegex(RuntimeError, "recover"):
                with maintenance.reaper_quiescence(fake):
                    raise RuntimeError("recover failed")
        restore.assert_not_called()

    def test_closed_idle_and_active_timer_survive_managed_activation(self):
        env = self.isolated()
        app = self.load_app(env)
        target = self.altered_artifact("timer-upgrade", "config/tmux.conf")
        control = SimpleNamespace(
            reaper="test-reaper", store=app.STATE / "managed",
            systemctl=Mock(return_value=SimpleNamespace(returncode=0, stdout="inactive")),
            worker_args=Mock(return_value=[]))
        host = Mock(wraps=app.host)
        host.DARWIN, host.LINUX, host.MANAGED = False, True, True
        with patch.dict(os.environ, env, clear=True), patch.object(
                managed, "check_inactive"), patch.object(
                app, "runtime_repairs", return_value={}), patch.object(
                managed, "runtime_compatible", return_value=True), patch.object(
                app, "setup_runtime", return_value=None), patch.object(
                app, "host", host), patch.object(app, "manager", return_value=control), \
                patch.object(maintenance, "deployment_reclaim") as reclaim, \
                patch.object(maintenance, "_unit_active", side_effect=[True, False, False]), \
                patch.object(maintenance, "_wait_service_inactive", return_value=True), \
                patch.object(maintenance, "_reaper_timer_snapshot", return_value={
                    "active": "30s", "inactive": None, "runtime": "8s", "timeout": "2s"}), \
                patch.object(maintenance, "_installed_reaper_unit", return_value=True), \
                patch.object(maintenance, "_restore_reaper_timer") as restore:
            initial = self.lifecycle_fixture(app)
            with managed.using_root(app, target):
                managed.deploy(app, self.managed_options(upgrade=True))
            self.assertNotEqual(app.manifest()["artifact_id"], initial)
            reclaim.assert_called_once_with(app)
        restore.assert_not_called()

    def test_artifact_lifecycle_reads_the_target_declaration(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "bin").mkdir()
            (root / "bin/renorm_managed.py").write_text("LIFECYCLE = 1\n")
            (root / "bin/renorm_manage.py").write_text("LIFECYCLE = renorm_managed.LIFECYCLE\n")
            self.assertEqual(managed.artifact_lifecycle(root), 1)
            (root / "bin/renorm_managed.py").write_text("LIFECYCLE = 2\n")
            (root / "bin/renorm_manage.py").write_text("LIFECYCLE = 2\n")
            self.assertEqual(managed.artifact_lifecycle(root), managed.LIFECYCLE)

    def test_deployment_reclaim_without_terminals_never_starts_units(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True):
            app.STATE.mkdir(mode=0o700, parents=True)
            app.MANIFEST.write_text(json.dumps({
                "application_owner": "renormterm", "artifact_id": "a" * 64,
                "root": str(self.root), "lifecycle": managed.LIFECYCLE,
            }))
            with patch.object(maintenance, "deployment_terminal_rows",
                              return_value=(app.manager(), [])), \
                    patch.object(maintenance.sp, "run") as run, \
                    patch.object(app.Manager, "systemctl") as systemctl:
                maintenance.deployment_reclaim(app)
            run.assert_not_called()
            systemctl.assert_not_called()

    def test_darwin_reclaim_reason_skips_linux_evidence(self):
        app = self.load_app(self.isolated())
        row = {"id": "d" * 32, "name": "Terminal", "workspace": "w" * 12,
               "task": "IDLE"}
        with patch.object(app.host, "DARWIN", True), \
                patch.object(app.host, "MANAGED", False), \
                patch.object(maintenance.reclaim, "status",
                             side_effect=AssertionError("Linux receipt used on macOS")):
            self.assertIsNone(maintenance.deployment_reclaim_reason(app, row))

    def test_deployment_reclaim_invalid_receipt_is_explicit_without_units(self):
        env = self.isolated()
        app = self.load_app(env)
        row = {"id": "b" * 32, "name": "Terminal", "workspace": "w" * 12,
               "task": "IDLE"}
        host = Mock(wraps=app.host)
        host.DARWIN, host.LINUX, host.MANAGED = False, True, True
        with patch.dict(os.environ, env, clear=True), patch.object(app, "host", host):
            app.STATE.mkdir(mode=0o700, parents=True)
            app.MANIFEST.write_text(json.dumps({
                "application_owner": "renormterm", "artifact_id": "a" * 64,
                "root": str(self.root), "lifecycle": managed.LIFECYCLE,
            }))
            with patch.object(maintenance, "deployment_terminal_rows",
                              return_value=(app.manager(), [row])), \
                    patch.object(maintenance, "deployment_eligible_rows",
                                 return_value=[row]), \
                    patch.object(maintenance, "deployment_reclaim_reason",
                                 return_value="automatic reclamation is unavailable: receipt invalid"), \
                    patch.object(maintenance.sp, "run") as run, \
                    patch.object(app.Manager, "systemctl") as systemctl:
                with self.assertRaisesRegex(RuntimeError, "automatic reclamation is unavailable"):
                    maintenance.deployment_reclaim(app)
            run.assert_not_called()
            systemctl.assert_not_called()

    def test_check_inactive_dry_run_does_not_claim_verified_reclaim(self):
        env = self.isolated()
        app = self.load_app(env)
        row = {"id": "e" * 32, "name": "Terminal", "workspace": "w" * 12,
               "task": "IDLE"}
        output = io.StringIO()
        host = Mock(wraps=app.host)
        host.DARWIN, host.LINUX, host.MANAGED = False, True, False
        with patch.dict(os.environ, env, clear=True), patch.object(app, "host", host), \
                patch.object(maintenance, "_uninstall_blockers", return_value=[]), \
                patch.object(maintenance, "deployment_eligible", return_value=[row]), \
                patch.object(maintenance, "deployment_reclaim_reason", return_value=None):
            with __import__("contextlib").redirect_stdout(output):
                managed.check_inactive(app, maintenance, dry_run=True)
        self.assertIn("Would attempt to reclaim terminal", output.getvalue())
        self.assertIn("receipt validation", output.getvalue())

    def test_check_inactive_dry_run_marks_unverified_reclaim_as_retained(self):
        env = self.isolated()
        app = self.load_app(env)
        row = {"id": "c" * 32, "name": "Terminal", "workspace": "w" * 12,
               "task": "IDLE"}
        output = io.StringIO()
        with patch.dict(os.environ, env, clear=True), \
                patch.object(maintenance, "_uninstall_blockers", return_value=[]), \
                patch.object(maintenance, "deployment_eligible", return_value=[row]), \
                patch.object(maintenance, "deployment_reclaim_reason",
                             return_value="the Bash Readline editing buffer is not empty"), \
                patch.object(app.Manager, "systemctl",
                             return_value=SimpleNamespace(stdout="inactive", returncode=0)):
            with __import__("contextlib").redirect_stdout(output):
                managed.check_inactive(app, maintenance, dry_run=True)
        self.assertIn("Would retain terminal", output.getvalue())
        self.assertIn("Readline editing buffer", output.getvalue())


if __name__ == "__main__":
    unittest.main()
