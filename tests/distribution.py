#!/usr/bin/env python3
"""Release reproducibility and isolated application registration."""

from contextlib import nullcontext, redirect_stderr, redirect_stdout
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
import socket
import stat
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
import renorm_manage as manage
import renorm_managed as managed


def run_in_pty(argv, env, cwd, commands, timeout=20):
    binary = shutil.which(argv[0], path=env.get("PATH")) or argv[0]
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.chdir(cwd)
            os.execve(binary, argv, env)
        finally:
            os._exit(127)
    output = bytearray()
    status = None
    try:
        os.write(fd, commands.encode())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready = select.select([fd], [], [], 0.05)[0]
            if ready:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    chunk = b""
                if chunk:
                    output.extend(chunk[-8192:])
            done, value = os.waitpid(pid, os.WNOHANG)
            if done:
                status = value
                break
        if status is None:
            os.kill(pid, signal.SIGKILL)
            _, status = os.waitpid(pid, 0)
    finally:
        os.close(fd)
    return os.waitstatus_to_exitcode(status), bytes(output)


class DistributionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory(prefix="rtd-", dir="/var/tmp")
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
            self.assertIn("renormterm/bin/renorm_process.py", tar.getnames())
            self.assertNotIn("renormterm/config/shell/readline_state.c", tar.getnames())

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

    def test_build_rejects_application_source_above_minimum_python_syntax(self):
        path = self.checkout / "bin/renorm_config.py"
        original = path.read_bytes()
        try:
            path.write_bytes(original + b"\ntype _FutureAlias = int\n")
            result = self.package("build", "--local", "--output-dir",
                                  str(self.base / "syntax-reject"), check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("not compatible with Python 3.11+", result.stderr)
        finally:
            path.write_bytes(original)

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
        runtime_root = root / "r"
        if sys.platform == "darwin":
            runtime = TemporaryDirectory(prefix="rr-", dir="/private/tmp")
            self.addCleanup(runtime.cleanup)
            runtime_root = Path(runtime.name).resolve() / "r"
        values = {"HOME": root / "h", "TMPDIR": root / "t",
                  "XDG_CONFIG_HOME": root / "conf", "XDG_DATA_HOME": root / "d",
                  "XDG_STATE_HOME": root / "s", "XDG_CACHE_HOME": root / "c",
                  "XDG_RUNTIME_DIR": runtime_root}
        for path in values.values():
            path.mkdir(mode=0o700)
        return dict({key: str(path) for key, path in values.items()},
                    PATH=os.defpath, RENORM_PYTHON=sys.executable, TERM="xterm-256color")

    def test_relocated_cli_and_install_plan(self):
        env = self.isolated()
        for name in (".git", "tests", "scripts"):
            self.assertFalse((self.root / name).exists())
        for args in (("--help",), ("manage", "--help"),
                     ("manage", "install", "--dry-run", "--pilot")):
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

    def load_app(self, env, root=None, name="distribution_fixture"):
        path = str((Path(root) if root is not None else self.root) / "bin/renorm_app.py")
        loader = importlib.machinery.SourceFileLoader(name, path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        app = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, env, clear=True):
            sys.modules[loader.name] = app
            loader.exec_module(app)
        self.addCleanup(sys.modules.pop, loader.name, None)
        return app

    def build_edited_artifact(self, label, edits):
        originals = {}
        try:
            for name, content in edits.items():
                path = self.checkout / name
                originals[name] = (path.read_bytes(), path.stat().st_mode)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content if isinstance(content, bytes) else content.encode())
                path.chmod(0o755 if name == "bin/renorm" else 0o644)
            return self.build("local", label)
        finally:
            for name, (data, mode) in originals.items():
                path = self.checkout / name
                path.write_bytes(data)
                path.chmod(mode)

    def build_official_edited(self, label, edits, *, version="0.1.0"):
        root = Path(mkdtemp(prefix=label + "-", dir=self.base)) / "src"
        shutil.copytree(self.checkout, root)
        for name, content in edits.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode())
            path.chmod(0o755 if name == "bin/renorm" else 0o644)
        deployment.git(root, "add", "--", ".")
        deployment.git(root, "-c", "user.name=Test", "-c", "user.email=test@example.org",
                       "-c", "commit.gpgsign=false", "commit", "-qm", label)
        revision = deployment.git(root, "rev-parse", "HEAD").decode().strip()
        output = self.base / (label + "-output")
        result = subprocess.run(
            [sys.executable, "-B", str(root / "scripts/package_release.py"),
             "build", "--official", "--version", version, "--revision", revision,
             "--output-dir", str(output)],
            check=True, capture_output=True, text=True, cwd=self.base)
        return Path(result.stdout.strip())

    def minimal_runtime_edits(self, extra=None):
        catalog = json.loads((self.checkout / "deps/catalog.json").read_text())
        catalog["core"] = []
        catalog["install"] = []
        edits = {
            "deps/catalog.json": json.dumps(catalog, indent=2) + "\n",
            "deps/apt.txt": "",
        }
        if extra:
            edits.update(extra)
        return edits

    def minimal_dependency_edits(self, *, core=(), features=(), releases=(),
                                 mason=None, apt=()):
        catalog = json.loads((self.checkout / "deps/catalog.json").read_text())
        catalog["core"] = list(core)
        catalog["install"] = []
        for feature in features:
            catalog["features"].append(feature)
        for name, info in (mason or {}).items():
            catalog.setdefault("mason", {})[name] = info
        tools = json.loads((self.checkout / "deps/tools.json").read_text())
        for release in releases:
            for entries in tools.values():
                if isinstance(entries, list):
                    entries.append(dict(release))
        return {
            "deps/catalog.json": json.dumps(catalog, indent=2) + "\n",
            "deps/tools.json": json.dumps(tools, indent=2) + "\n",
            "deps/apt.txt": "".join(f"{name} {name}\n" for name in apt),
        }

    def replace_declaration(self, relative, name, value):
        import re
        text = (self.checkout / relative).read_text()
        replacement = f"{name} = {value}" if value is not None else ""
        updated, count = re.subn(rf"^{name} = [0-9]+$", replacement, text,
                                 count=1, flags=re.M)
        self.assertEqual(count, 1)
        return updated

    def extract_artifact(self, archive, prefix="extracted-"):
        target = Path(mkdtemp(prefix=prefix, dir=self.base))
        with tarfile.open(archive) as tar:
            tar.extractall(target, filter="data")
        return target / "renormterm"

    def artifact_metadata(self, archive):
        with tarfile.open(archive) as tar:
            return deployment.artifact_metadata(
                json.load(tar.extractfile("renormterm/artifact.json")))

    @staticmethod
    def write_native_fixture(runtime, app_root):
        native = runtime / "native"
        native.mkdir(mode=0o700, parents=True, exist_ok=True)
        helper = native / "renorm-macos"
        helper.write_text("#!/bin/sh\nexit 0\n")
        helper.chmod(0o755)
        (native / ".source").write_text(
            deployment.sha256((Path(app_root) / "bin/renorm_macos.swift").read_bytes()))

    def install_minimal_deployment(self, env, archive):
        active_root = self.extract_artifact(archive, "active-")
        app = self.load_app(env, root=active_root, name="deployed_active_fixture")
        with patch.dict(os.environ, env, clear=True), \
                patch.object(app, "dependency_plan", return_value=(None, {}, {}, {})), \
                patch.object(app, "setup_runtime", return_value=None):
            managed.deploy(app, self.managed_options())
            config = app.renorm_config.Catalog(app.ROOT).default_config()
            config["features"] = {name: False for name in config["features"]}
            config["languages"] = {name: {role: False for role in roles}
                                   for name, roles in config["languages"].items()}
            config["preset"] = "custom"
            app.renorm_config.save(app, config)
            app.RUNTIME_DATA.mkdir(parents=True, exist_ok=True)
            (app.RUNTIME_DATA / "dependencies.json").write_text(json.dumps({
                "schema": 4, "selected": {}, "verified": {}, "releases": {}},
                indent=2) + "\n")
            (app.RUNTIME_DATA / ".locks").write_text(app.lock_hash())
            (app.RUNTIME_DATA / ".locks").chmod(0o600)
            if app.host.DARWIN:
                self.write_native_fixture(app.RUNTIME_DATA, app.ROOT)
        return app

    def persistent_snapshot(self, env):
        snapshot = {}
        for key in ("XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                    "XDG_CACHE_HOME", "XDG_RUNTIME_DIR"):
            base = Path(env[key])
            if not base.exists() and not base.is_symlink():
                continue
            for path in sorted(base.rglob("*")):
                rel = (key, str(path.relative_to(base)))
                info = path.lstat()
                if stat.S_ISLNK(info.st_mode):
                    value = ("link", os.readlink(path))
                elif stat.S_ISDIR(info.st_mode):
                    value = ("dir", stat.S_IMODE(info.st_mode))
                elif stat.S_ISREG(info.st_mode):
                    value = ("file", stat.S_IMODE(info.st_mode), path.read_bytes())
                elif stat.S_ISSOCK(info.st_mode):
                    value = ("socket",)
                else:
                    value = ("other", stat.S_IFMT(info.st_mode))
                snapshot[rel] = value
        return snapshot

    def run_active_cli(self, env, *args, timeout=90):
        entry = Path(env["HOME"]) / ".local/bin/renorm"
        return subprocess.run([sys.executable, "-B", str(entry), *args], env=env,
                              cwd=env["HOME"], capture_output=True, text=True,
                              timeout=timeout)

    def manifest_record(self, env):
        return json.loads((Path(env["XDG_STATE_HOME"]) / "renormterm/deployment.json").read_text())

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
            self.assertFalse((Path(env["HOME"]) / ".bashrc").exists())
            self.assertFalse((Path(env["HOME"]) / ".profile").exists())
            from renorm_config import Catalog, save
            save(app, Catalog(self.root).default_config())
            self.assertEqual(app.ENTRY.resolve(), self.root / "bin/renorm")
            self.assertEqual(app.manifest()["application_owner"], "user")
            self.assertTrue(deployment.inspect(app)["registered"])
            deps = SimpleNamespace(saved=lambda: {"selected": {}})
            with patch.object(
                app, "dependency_plan",
                return_value=(deps, {}, {"zellij": ("private", "zellij")}, {}),
            ), patch.object(app.renorm_maintenance, "activity", return_value={
                "status": "active", "sessions": ["renormterm-live"], "terminals": [],
                "unknown": False,
            }) as activity:
                with self.assertRaisesRegex(RuntimeError, "Close running RenormTerm work"):
                    app.renorm_maintenance.install(app, options)
            activity.assert_called_once()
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
            self.assertNotIn("lifecycle", app.manifest())
            self.assertFalse(managed.pending(app))
            with managed.using_root(app, target):
                self.assertEqual(deployment.inspect(app)["owner"], "renormterm")
            from renorm_config import Catalog, save
            save(app, Catalog(app.ROOT).default_config())
            managed.deploy(app, self.managed_options())
            self.assertEqual(app.MANIFEST.read_bytes(), recorded)
            plan.assert_called_once()
            runtime.assert_called_once()

    def format_fixture(self, *, index=3, config=2, schema=3):
        root = Path(mkdtemp(prefix="formats-", dir=self.base))
        (root / "bin").mkdir(parents=True)
        declarations = {
            "renorm_managed.py": ("INDEX_VERSION", index),
            "renorm_config.py": ("CONFIG_VERSION", config),
            "renorm_deps.py": ("DEPENDENCY_SCHEMA_VERSION", schema),
        }
        for filename, (name, value) in declarations.items():
            content = f"# target\n{name} = {value}\n" if value is not None else "# target\n"
            (root / "bin" / filename).write_text(content)
        return root

    def test_artifact_index_version_reads_the_target_declaration(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "bin").mkdir()
            target = root / "bin/renorm_managed.py"
            target.write_text("INDEX_VERSION = 2\n")
            self.assertEqual(managed.artifact_index_version(root), 2)
            target.write_text("no declaration\n")
            self.assertEqual(managed.artifact_index_version(root), 1)
            config = root / "bin/renorm_config.py"
            config.write_text("CONFIG_VERSION = 2\n")
            self.assertEqual(managed.artifact_config_version(root), 2)
            config.write_text("no declaration\n")
            self.assertEqual(managed.artifact_config_version(root), 1)
            deps = root / "bin/renorm_deps.py"
            deps.write_text("DEPENDENCY_SCHEMA_VERSION = 3\n")
            self.assertEqual(managed.artifact_dependency_schema_version(root), 3)
            deps.write_text("no declaration\n")
            self.assertEqual(managed.artifact_dependency_schema_version(root), 1)

    def test_legacy_gate_rejects_before_state_creation(self):
        env = self.isolated()
        app = self.load_app(env)
        app.CONFIG.mkdir(parents=True)
        (app.CONFIG / "config.json").write_text(json.dumps({
            "version": 1, "preset": "minimal", "features": {},
            "languages": {}, "dependencies": {"default": "auto", "overrides": {}},
            "retain": [], "python": {"mode": "auto", "path": None}}))
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(RuntimeError, "cannot be upgraded directly"):
                managed.deploy(app, self.managed_options())
            self.assertFalse(app.STATE.exists())

    def test_legacy_gate_rejects_current_config_with_legacy_recovery_before_changes(self):
        env = self.isolated()
        app = self.load_app(env)
        app.CONFIG.mkdir(parents=True)
        (app.CONFIG / "config.json").write_text(json.dumps(
            app.renorm_config.Catalog(app.ROOT).default_config(), indent=2) + "\n")
        recovery = app.STATE / "managed"
        recovery.mkdir(mode=0o700, parents=True)
        index = recovery / "index.json"
        index.write_text('{"version":2,"workspaces":{},"terminals":{}}')
        layout = recovery / "renormterm-example" / "layout.json"
        layout.parent.mkdir(mode=0o700)
        layout.write_text('{"version":3,"tabs":[],"files":[]}')
        before = {path: path.read_bytes() for path in (app.CONFIG / "config.json", index, layout)}
        root = Path(env["XDG_STATE_HOME"]) / "renormterm"
        before_tree = sorted((str(path.relative_to(root)),
                              path.read_bytes() if path.is_file() else None)
                             for path in root.rglob("*"))
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError) as caught:
                managed.deploy(app, self.managed_options())
        message = str(caught.exception)
        self.assertIn("incompatible format", message)
        self.assertIn("cannot be upgraded directly", message)
        self.assertIn("release notes", message.lower())
        self.assertNotIn("v0.1.0", message)
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        after_tree = sorted((str(path.relative_to(root)),
                             path.read_bytes() if path.is_file() else None)
                            for path in root.rglob("*"))
        self.assertEqual(after_tree, before_tree)
        self.assertFalse(app.MANIFEST.exists())
        self.assertFalse(app.ENTRY.exists() or app.ENTRY.is_symlink())
        self.assertFalse(managed.store(app).exists())
        self.assertFalse((app.STATE / managed.JOURNAL).exists())

    def test_installer_help_does_not_advertise_removed_migration_option(self):
        for installer in (ROOT / "install.sh", self.root / "install.sh"):
            with self.subTest(installer=str(installer)):
                result = subprocess.run(["/bin/sh", str(installer), "--help"],
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("--migrate-legacy", result.stdout)
                self.assertIn("--pilot", result.stdout)

    def test_legacy_gate_defers_to_pending_activation_recovery(self):
        env = self.isolated()
        app = self.load_app(env)
        app.CONFIG.mkdir(parents=True)
        (app.CONFIG / "config.json").write_text(json.dumps({
            "version": 1, "preset": "minimal", "features": {},
            "languages": {}, "dependencies": {"default": "auto", "overrides": {}},
            "retain": [], "python": {"mode": "auto", "path": None}}))
        app.STATE.mkdir(parents=True)
        (app.STATE / managed.JOURNAL).write_text("{}")
        with patch.dict(os.environ, env, clear=True):
            managed._legacy_gate(app, self.managed_options(), prepare=False)

    def test_change_version_rejects_target_without_current_index(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True):
            self.lifecycle_fixture(app)
            current = app.manifest()
            target = self.format_fixture(index=2)
            with patch.object(managed, "check_inactive") as inactive, \
                    patch.object(managed, "stage") as staging:
                with self.assertRaisesRegex(RuntimeError, "current project index"):
                    managed.change_version(app, current, target, {"artifact_id": "a" * 64},
                                           SimpleNamespace(dry_run=False), app.renorm_maintenance)
            inactive.assert_not_called()
            staging.assert_not_called()

    def test_change_version_rejects_unsupported_config_format_before_activity(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True):
            self.lifecycle_fixture(app)
            current = app.manifest()
            target = self.format_fixture(config=1)
            with patch.object(managed, "check_inactive") as inactive, \
                    patch.object(managed, "stage") as staging:
                with self.assertRaisesRegex(RuntimeError, "dependency configuration format"):
                    managed.change_version(app, current, target, {"artifact_id": "a" * 64},
                                           SimpleNamespace(dry_run=False), app.renorm_maintenance)
            inactive.assert_not_called()
            staging.assert_not_called()

    def test_change_version_requires_exact_persisted_format_versions(self):
        cases = (
            ("project index", "index", 2),
            ("project index", "index", 4),
            ("project index", "index", None),
            ("dependency configuration", "config", 1),
            ("dependency configuration", "config", 3),
            ("dependency configuration", "config", None),
            ("runtime dependency metadata schema", "schema", 2),
            ("runtime dependency metadata schema", "schema", 4),
            ("runtime dependency metadata schema", "schema", None),
        )
        for label, field, value in cases:
            with self.subTest(label=label, field=field, value=value):
                env = self.isolated()
                app = self.load_app(env)
                with patch.dict(os.environ, env, clear=True):
                    self.lifecycle_fixture(app)
                    current = app.manifest()
                    target = self.format_fixture(**{field: value})
                    with patch.object(managed, "check_inactive") as inactive, \
                            patch.object(managed, "stage") as staging:
                        with self.assertRaisesRegex(RuntimeError, label):
                            managed.change_version(
                                app, current, target, {"artifact_id": "a" * 64},
                                SimpleNamespace(dry_run=False), app.renorm_maintenance)
                    inactive.assert_not_called()
                    staging.assert_not_called()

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
        if app.host.DARWIN:
            self.write_native_fixture(app.RUNTIME_DATA, app.ROOT)
        app.MANIFEST.write_text(json.dumps({
            "root": str(self.checkout.resolve()), "revision": self.revision,
            "python": sys.executable, "links": {str(p): str(t) for p, t in previous.items()},
        }))
        app.MANIFEST.chmod(0o600)
        for path in (app.CONFIG / "config.json", app.STATE / "dependencies.json"):
            if path.name == "config.json":
                from renorm_config import Catalog
                path.write_text(json.dumps(Catalog(self.checkout).default_config(), indent=2) + "\n")
            else:
                path.write_text('{"preserve": true}')
        (app.STATE / "managed").mkdir(mode=0o700)
        record = app.STATE / "managed/index.json"
        record.write_text('{"version":3,"workspaces":{},"terminals":{}}')
        return previous, (stamp, app.CONFIG / "config.json", app.STATE / "dependencies.json", record)

    def test_migration_config_rolls_back_before_manifest_commit(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True), patch.object(managed, "check_inactive"):
            self.lifecycle_fixture(app)
            current = app.manifest()
            root = Path(current["root"])
            targets = app.paths(root)
            old = json.dumps({
                "version": 1, "preset": "minimal", "features": {},
                "languages": {}, "dependencies": {"default": "auto", "overrides": {}},
                "retain": [], "python": {"mode": "auto", "path": None}}).encode()
            app.CONFIG.mkdir(parents=True, exist_ok=True)
            (app.CONFIG / "config.json").write_bytes(old)
            new = (json.dumps(app.renorm_config.Catalog(app.ROOT).default_config(),
                              indent=2) + "\n").encode()
            entry = managed.activation_file(app, "config", new, expected_data=old)
            info = dict(current, links={str(path): str(dest)
                                        for path, dest in targets.items()})
            record = deployment.canonical(info)
            replace = app.replace_file

            failure = {"done": False}

            def fail_manifest(path, data, mode):
                if path == app.MANIFEST and not failure["done"]:
                    failure["done"] = True
                    raise OSError("manifest write interrupted")
                replace(path, data, mode)

            with patch.object(app, "replace_file", side_effect=fail_manifest):
                with app.RollbackStack() as rollback:
                    with self.assertRaisesRegex(OSError, "manifest write interrupted"):
                        managed.activate(app, current, targets, record, rollback,
                                         managed=True, files={"config": entry})
            self.assertEqual((app.CONFIG / "config.json").read_bytes(), old)
            self.assertEqual(app.manifest(), current)
            self.assertFalse(managed.pending(app))
            self.assertEqual({path: str(path.readlink()) for path in targets},
                             {path: str(dest) for path, dest in targets.items()})

    def test_migration_config_rejects_changed_source_before_replacement(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True), patch.object(managed, "check_inactive"):
            self.lifecycle_fixture(app)
            current = app.manifest()
            root = Path(current["root"])
            targets = app.paths(root)
            old = (json.dumps({
                "version": 1, "preset": "minimal", "features": {},
                "languages": {}, "dependencies": {"default": "auto", "overrides": {}},
                "retain": [], "python": {"mode": "auto", "path": None}}).encode())
            app.CONFIG.mkdir(parents=True, exist_ok=True)
            path = app.CONFIG / "config.json"
            path.write_bytes(old)
            new = (json.dumps(app.renorm_config.Catalog(app.ROOT).default_config(),
                              indent=2) + "\n").encode()
            entry = managed.activation_file(app, "config", new, expected_data=old)
            path.write_bytes(old + b"\n")
            info = dict(current, links={str(path): str(dest)
                                        for path, dest in targets.items()})
            with self.assertRaisesRegex(RuntimeError, "file changed during activation"):
                managed.activate(app, current, targets, deployment.canonical(info),
                                 app.RollbackStack(), managed=True, files={"config": entry})
            self.assertEqual(path.read_bytes(), old + b"\n")
            self.assertFalse(managed.pending(app))

    def test_migration_config_commits_through_manifest_recovery(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True), patch.object(managed, "check_inactive"):
            self.lifecycle_fixture(app)
            current = app.manifest()
            root = Path(current["root"])
            targets = app.paths(root)
            old = (json.dumps({
                "version": 1, "preset": "minimal", "features": {},
                "languages": {}, "dependencies": {"default": "auto", "overrides": {}},
                "retain": [], "python": {"mode": "auto", "path": None}}).encode())
            app.CONFIG.mkdir(parents=True, exist_ok=True)
            (app.CONFIG / "config.json").write_bytes(old)
            new = (json.dumps(app.renorm_config.Catalog(app.ROOT).default_config(),
                              indent=2) + "\n").encode()
            entry = managed.activation_file(app, "config", new, expected_data=old)
            info = dict(current, links={str(path): str(dest)
                                        for path, dest in targets.items()})
            rollback = app.RollbackStack()
            managed.activate(app, current, targets, deployment.canonical(info), rollback,
                             managed=True, files={"config": entry})
            self.assertTrue(managed.pending(app))
            self.assertEqual((app.CONFIG / "config.json").read_bytes(), new)
            managed.recover(app)
            self.assertFalse(managed.pending(app))
            self.assertEqual((app.CONFIG / "config.json").read_bytes(), new)
            self.assertEqual(app.manifest()["links"],
                             {str(path): str(dest) for path, dest in targets.items()})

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
            self.assertNotIn("python", app.manifest())
            for path in paths:
                self.assertEqual(path.read_bytes(), original[path])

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
            result = run("--preset", "minimal", *options, "--dry-run", "--pilot")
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

    def altered_artifact(self, label, member, *, edit=None):
        path = self.checkout / member
        original = path.read_bytes()
        try:
            if edit is not None:
                content = edit(original)
            else:
                suffix = b"\n" if member.endswith(".json") else f"\n# {label}\n".encode()
                content = original + suffix
            path.write_bytes(content)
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
        (app.RUNTIME_DATA / "dependencies.json").write_text('{"schema": 4, "selected": {}, "verified": {}, "releases": {}}')
        (app.RUNTIME_DATA / ".locks").write_text(app.lock_hash())
        app.renorm_config.save(app, app.renorm_config.Catalog(app.ROOT).default_config())
        return app.manifest()["artifact_id"]

    def test_application_only_upgrades_reuse_runtime_with_missing_optional_tools(self):
        env = self.isolated()
        base = self.build_edited_artifact(
            "reuse-base",
            self.minimal_runtime_edits({"config/tmux.conf": b"# base\n"}))
        app = self.install_minimal_deployment(env, base)
        config = app.renorm_config.Catalog(app.ROOT).default_config()
        for name in config["features"]:
            config["features"][name] = False
        for language in config["languages"].values():
            for role in language:
                language[role] = False
        config["languages"]["latex"] = {"lsp": True, "formatter": True, "linter": True}
        config["preset"] = "custom"
        app.renorm_config.save(app, config)

        def target(label):
            archive = self.build_edited_artifact(
                label, self.minimal_runtime_edits({
                    "config/tmux.conf": f"# {label}\n".encode()}))
            root = self.extract_artifact(archive, label)
            metadata = deployment.artifact_metadata(
                deployment.read_json(root, deployment.ARTIFACT))
            return root, metadata

        first, first_meta = target("reuse-first")
        second, second_meta = target("reuse-second")
        runtime = app.RUNTIME_DATA
        inode = runtime.stat().st_ino
        before = {
            str(path.relative_to(runtime)): (
                os.readlink(path) if path.is_symlink()
                else path.read_bytes() if path.is_file() else None)
            for path in sorted(runtime.rglob("*"))
        }
        options = SimpleNamespace(dry_run=False, yes=True, archives=None)
        with patch.dict(os.environ, env, clear=True), \
                patch.object(managed, "check_inactive"), \
                patch.object(app, "dependency_plan",
                             side_effect=AssertionError("reused runtime was replanned")), \
                patch.object(app, "setup_runtime",
                             side_effect=AssertionError("reused runtime was staged")):
            for index, (root, metadata) in enumerate(((first, first_meta),
                                                      (second, second_meta)), 1):
                output = io.StringIO()
                with redirect_stdout(output):
                    managed.change_version(app, app.manifest(), root, metadata,
                                           options, app.renorm_maintenance)
                self.assertIn("Reuse the current private runtime.", output.getvalue())
                self.assertNotIn("Dependency plan:", output.getvalue())
                self.assertEqual(app.manifest()["artifact_id"], metadata["artifact_id"])
                self.assertEqual(runtime.stat().st_ino, inode)
                self.assertFalse(list(app.DATA.glob(".candidate-*")))
                after = {
                    str(path.relative_to(runtime)): (
                        os.readlink(path) if path.is_symlink()
                        else path.read_bytes() if path.is_file() else None)
                    for path in sorted(runtime.rglob("*"))
                }
                self.assertEqual(after, before, f"runtime changed on upgrade {index}")

    def test_application_upgrade_recovers_missing_private_mason_targets(self):
        env = self.isolated()
        app = self.load_app(env)
        archive = self.build("local", "upgrade-target")
        target = self.base / "upgrade-target-root"
        with tarfile.open(archive) as tar:
            tar.extractall(target, filter="data")
        target = target / "renormterm"
        metadata = deployment.artifact_metadata(deployment.read_json(target, deployment.ARTIFACT))
        catalog_init = app.renorm_config.Catalog.__init__

        def no_core(instance, root):
            catalog_init(instance, root)
            instance.core = []

        with patch.dict(os.environ, env, clear=True), \
                patch.object(app.renorm_config.Catalog, "__init__", no_core), \
                patch.object(managed, "check_inactive"), \
                patch.object(app, "editor_check"), patch.object(app, "install_lazy"), \
                patch.object(app, "runtime_repairs",
                             return_value={"lua_launcher": False,
                                           "native_source": None}), \
                patch.object(app.renorm_config.Catalog, "runtime_tools",
                             lambda _catalog, _config, _platform: {"pyright"}):
            self.lifecycle_fixture(app)
            runtime = app.RUNTIME_DATA
            package = runtime / "mason/packages/pyright"
            package.mkdir(parents=True)
            (package / "mason-receipt.json").write_text(json.dumps({
                "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
            for name in ("pyright", "pyright-langserver"):
                path = package / name
                path.write_text("#!/bin/sh\nprintf '%s\\n' 'pyright 1.1.414'\n")
                path.chmod(0o755)
                link = runtime / "mason/bin" / name
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(f"../packages/pyright/{name}")
            deps = app.renorm_deps.Dependencies(app)
            deps.sync_mason_records(["pyright"], before={},
                                    packages=deps.mason_receipts())
            saved = json.loads((runtime / "dependencies.json").read_text())
            saved.setdefault("selected", {})["pyright"] = "mason/bin/pyright-langserver"
            (runtime / "dependencies.json").write_text(json.dumps(saved))
            (runtime / "mason-selected.txt").write_text("pyright\n")
            config = app.renorm_config.Catalog(app.ROOT).default_config()
            config["languages"]["python"]["lsp"] = True
            config["preset"] = "custom"
            config["dependencies"]["overrides"]["pyright"] = "private"
            app.renorm_config.save(app, config)
            current = app.manifest()
            options = SimpleNamespace(dry_run=False, yes=True, archives=None)
            managed.change_version(app, current, target, metadata, options,
                                   app.renorm_maintenance)
        saved = json.loads((app.RUNTIME_DATA / "dependencies.json").read_text())
        self.assertEqual(saved["selected"]["pyright"],
                         "mason/bin/pyright-langserver")
        self.assertTrue(app.renorm_deps.command_matches(
            app.RUNTIME_DATA, "pyright", "mason/bin/pyright"))
        self.assertEqual(app.manifest()["revision"], metadata["revision"])
        self.assertTrue(package.is_dir())

    def test_fresh_deployment_preserves_private_mason_targets(self):
        env = self.isolated()
        app = self.load_app(env)
        runtime = app.RUNTIME_DATA
        runtime.mkdir(parents=True)
        app.STATE.mkdir(parents=True)
        package = runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        for name in ("pyright", "pyright-langserver"):
            path = package / name
            path.write_text("#!/bin/sh\nprintf '%s\\n' 'pyright 1.1.414'\n")
            path.chmod(0o755)
            link = runtime / "mason/bin" / name
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(f"../packages/pyright/{name}")
        deps = app.renorm_deps.Dependencies(app)
        deps.sync_mason_records(["pyright"], before={},
                                packages=deps.mason_receipts())
        # Ownership records are not a selection: record the applied target too.
        (runtime / "dependencies.json").write_text(json.dumps({
            "schema": 4, "selected": {"pyright": "mason/bin/pyright-langserver"},
            "verified": {}, "releases": {}}))
        (runtime / "mason-selected.txt").write_text("pyright\n")
        config = app.renorm_config.Catalog(app.ROOT).default_config()
        config["languages"]["python"]["lsp"] = True
        config["preset"] = "custom"
        config["dependencies"]["overrides"]["pyright"] = "private"
        app.renorm_config.save(app, config)
        catalog_init = app.renorm_config.Catalog.__init__

        def no_core(instance, root):
            catalog_init(instance, root)
            instance.core = []

        with patch.dict(os.environ, env, clear=True), \
                patch.object(app.renorm_config.Catalog, "__init__", no_core), \
                patch.object(managed, "check_inactive"), \
                patch.object(app, "editor_check"), patch.object(app, "install_lazy"), \
                patch.object(app, "runtime_repairs",
                             return_value={"lua_launcher": False,
                                           "native_source": None}):
            managed.deploy(app, self.managed_options())
        saved = json.loads((runtime / "dependencies.json").read_text())
        self.assertEqual(saved["selected"]["pyright"],
                         "mason/bin/pyright-langserver")
        self.assertEqual((runtime / "mason-selected.txt").read_text(), "pyright\n")
        self.assertTrue(app.renorm_deps.command_matches(
            runtime, "pyright", "mason/bin/pyright"))
        self.assertTrue(app.MANIFEST.is_file())
        self.assertTrue(package.is_dir())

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

    def test_application_only_switch_cleanup_legacy_previous_and_uninstall(self):
        env = self.isolated()
        app = self.load_app(env)
        upgrades = [self.altered_artifact(label, "config/tmux.conf")
                    for label in ("second", "third", "fourth")]
        with patch.dict(os.environ, env, clear=True), patch.object(
            managed, "check_inactive"
        ) as activity, patch.object(app, "runtime_repairs", return_value={}), patch.object(
            managed, "runtime_compatible", return_value=True
        ):
            initial = self.lifecycle_fixture(app)
            initial_path = managed.version_path(app, initial)
            config = app.renorm_config.snapshot(app)
            runtime = app.RUNTIME_DATA.stat().st_ino
            with patch.object(app, "setup_runtime", side_effect=AssertionError("application-only switch copied runtime")):
                active_root = Path(app.manifest()["root"])
                with managed.using_root(app, active_root):
                    activity.side_effect = RuntimeError("active or detached workspace")
                    with self.assertRaisesRegex(RuntimeError, "detached"):
                        managed.upgrade_artifact(app, upgrades[0], self.managed_options())
                    self.assertEqual(app.manifest()["artifact_id"], initial)
                    activity.side_effect = None
                    managed.upgrade_artifact(app, upgrades[0],
                                             self.managed_options(dry_run=True))
                    self.assertEqual(app.manifest()["artifact_id"], initial)
                    managed.upgrade_artifact(app, upgrades[0], self.managed_options())
                second = app.manifest()["artifact_id"]
                self.assertNotEqual(second, initial)
                self.assertNotIn("previous_artifact_id", app.manifest())
                self.assertFalse(initial_path.exists(), "successful switch retained the old version")
                versions = managed.store(app) / "versions"
                self.assertEqual({path.name for path in versions.iterdir()}, {second})
                with managed.using_root(app, Path(app.manifest()["root"])), patch.object(
                    app, "dependency_plan", return_value=(None, {}, {}, {})
                ), patch.object(app, "setup_runtime", return_value=None):
                    app.renorm_maintenance.install(app, self.managed_options())
                self.assertNotIn("previous_artifact_id", app.manifest())
                for target in upgrades[1:]:
                    with managed.using_root(app, Path(app.manifest()["root"])):
                        managed.upgrade_artifact(app, target, self.managed_options())
                    self.assertNotIn("previous_artifact_id", app.manifest())
            current = app.manifest()
            self.assertEqual(app.RUNTIME_DATA.stat().st_ino, runtime)
            self.assertEqual(app.renorm_config.snapshot(app), config)
            versions = managed.store(app) / "versions"
            self.assertEqual({path.name for path in versions.iterdir()}, {current["artifact_id"]})
            # Existing development manifests may carry the old field. It is ignored
            # by cleanup and dropped by the next successful switch without migration.
            legacy = managed.stage(
                app, self.root,
                deployment.artifact_metadata(deployment.read_json(self.root, deployment.ARTIFACT)),
                dry_run=False)
            manifest = app.manifest()
            manifest["previous_artifact_id"] = legacy.name
            write = app.replace_file
            write(app.MANIFEST, deployment.canonical(manifest), 0o600)
            # Publish an inactive artifact and leave a user file in another version.
            unowned = versions / ("0" * 64)
            unowned.mkdir()
            (unowned / "keep").touch()
            with managed.using_root(app, Path(current["root"])), patch.object(
                app.renorm_maintenance, "_uninstall_blockers", return_value=[]
            ), patch.object(app.renorm_maintenance, "activity", return_value={
                "status": "inactive", "sessions": [], "terminals": [], "unknown": False,
            }):
                clean = app.renorm_maintenance.plan_clean(app)
                self.assertIn(str(legacy), [item["path"] for item in clean["items"]])
                selected = app.renorm_maintenance.select_clean(clean, [str(legacy)])
                app.renorm_maintenance.apply_clean(app, selected)
                self.assertFalse(legacy.exists())
                self.assertTrue(unowned.exists())
                plan = app.renorm_maintenance.plan_uninstall(app)
                self.assertTrue(any(item["category"] == "application" for item in plan["items"]))
                app.renorm_maintenance.apply_uninstall(app, plan)
            self.assertFalse(app.MANIFEST.exists())
            self.assertFalse(app.ENTRY.is_symlink())
            self.assertTrue((unowned / "keep").is_file())
            self.assertFalse(app.RUNTIME_DATA.exists())
            self.assertTrue(self.checkout.is_dir())

    def test_runtime_change_and_activation_failure_restore_both_generations(self):
        env = self.isolated()
        app = self.load_app(env)
        target = self.altered_artifact("changed-lock", "config/nvim/lazy-lock.json")
        target_meta = deployment.artifact_metadata(
            deployment.read_json(target, deployment.ARTIFACT))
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

            with managed.using_root(app, Path(app.manifest()["root"])), patch.object(
                app, "dependency_plan", side_effect=dependency_plan
            ), patch.object(
                app, "setup_runtime", side_effect=prepare
            ) as runtime:
                with patch.object(app, "replace_file", side_effect=interrupted):
                    with self.assertRaisesRegex(OSError, "manifest fault"):
                        managed.upgrade_artifact(app, target, self.managed_options())
                self.assertEqual(app.MANIFEST.read_bytes(), before)
                self.assertEqual((app.RUNTIME_DATA / ".locks").read_text(), old_lock)
                self.assertFalse(managed.pending(app))
                managed.upgrade_artifact(app, target, self.managed_options())
                self.assertEqual(runtime.call_count, 2)
            self.assertNotEqual((app.RUNTIME_DATA / ".locks").read_text(), old_lock)
            self.assertEqual(app.manifest()["artifact_id"], target_meta["artifact_id"])
            self.assertNotIn("previous_artifact_id", app.manifest())
            self.assertFalse(list(app.DATA.glob(".candidate-*")))

    def test_application_upgrades_reconcile_changed_runtime_inputs(self):
        def changed_private_pin(data):
            document = json.loads(data)
            for releases in document.values():
                if not isinstance(releases, list):
                    continue
                for release in releases:
                    if isinstance(release, dict) and release.get("name") == "nvim":
                        release["sha256"] = "0" * 64
            return (json.dumps(document, indent=2) + "\n").encode()

        for label, member in (
            ("pin-tools", "deps/tools.json"),
            ("mason-lock", "deps/mason.txt"),
            ("plugin-lock", "config/nvim/lazy-lock.json"),
        ):
            with self.subTest(member=member):
                env = self.isolated()
                app = self.load_app(env)
                target = self.altered_artifact(
                    "reconcile-" + label, member,
                    edit=changed_private_pin if label == "pin-tools" else None)
                if label == "pin-tools":
                    releases = json.loads((target / "deps/tools.json").read_text())
                    nvim = next(item for values in releases.values()
                                if isinstance(values, list)
                                for item in values
                                if isinstance(item, dict) and item.get("name") == "nvim")
                    self.assertEqual(nvim["sha256"], "0" * 64)
                with patch.dict(os.environ, env, clear=True), patch.object(
                    managed, "check_inactive"
                ), patch.object(app, "runtime_repairs", return_value={}):
                    self.lifecycle_fixture(app)
                    deps = SimpleNamespace(
                        saved=lambda: {"selected": {}},
                        catalog=app.renorm_config.Catalog(target),
                        mason_receipts=lambda: {},
                        sync_mason_records=lambda *args, **kwargs: False,
                    )
                    plans, prepared = [], []

                    def dependency_plan(options):
                        plans.append(options.application_upgrade)
                        self.assertTrue(options.dry_run and options.application_upgrade)
                        options.plan_blockers = []
                        options.mason_selection = []
                        return deps, {}, {}, {}

                    def prepare(*args, **kwargs):
                        self.assertTrue(kwargs["prepare"])
                        prepared.append(kwargs["prepare"])
                        stage = Path(mkdtemp(prefix=".candidate-", dir=app.DATA))
                        (stage / "runtime").mkdir()
                        (stage / "runtime/.locks").write_text(
                            f"reconciled-{len(prepared)}")
                        return stage

                    with patch.object(app, "dependency_plan", side_effect=dependency_plan), \
                            patch.object(app, "setup_runtime", side_effect=prepare) as runtime:
                        with managed.using_root(app, Path(app.manifest()["root"])):
                            managed.upgrade_artifact(app, target, self.managed_options())
                        self.assertEqual(runtime.call_count, 1)
                        self.assertEqual(plans, [True])
                        self.assertEqual((app.RUNTIME_DATA / ".locks").read_text(),
                                         "reconciled-1")
                        self.assertEqual(app.manifest()["artifact_id"],
                                         deployment.artifact_metadata(
                                             deployment.read_json(target, deployment.ARTIFACT))["artifact_id"])

    def upgrade_fake_app(self, env, archive):
        app = self.install_minimal_deployment(env, archive)
        patches = [
            patch.dict(os.environ, env, clear=True),
            patch.object(managed, "check_inactive"),
            patch.object(app, "editor_check", lambda *args, **kwargs: None),
            patch.object(app, "install_lazy", lambda *args, **kwargs: None),
        ]
        from contextlib import ExitStack
        stack = ExitStack()
        for item in patches:
            stack.enter_context(item)
        self.addCleanup(stack.close)
        return app

    def upgrade_target(self, app, archive, **options):
        root = self.extract_artifact(archive, "target-")
        with managed.using_root(app, Path(app.manifest()["root"])):
            return managed.upgrade_artifact(
                app, root, self.managed_options(**options))

    def write_private_tool(self, app, name, pin):
        import renorm_deps
        path = app.RUNTIME_DATA / "tools" / name / name
        path.parent.mkdir(parents=True)
        path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{name} 1.0'\n")
        path.chmod(0o755)
        wrapper = app.RUNTIME_DATA / "commands" / name
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(renorm_deps.command_script(
            name, str(path.relative_to(app.RUNTIME_DATA))))
        wrapper.chmod(0o755)
        selection = app.Manager.read_json(app.RUNTIME_DATA / "dependencies.json")
        selection["selected"][name] = str(path.relative_to(app.RUNTIME_DATA))
        selection["releases"][name] = pin
        selection["verified"][name] = renorm_deps.signature(path)
        (app.RUNTIME_DATA / "dependencies.json").write_text(
            json.dumps(selection, indent=2) + "\n")
        return path

    def test_upgrade_uses_platform_core_from_production_catalog(self):
        env = self.isolated()
        app = self.load_app(env)
        config = app.renorm_config.Catalog(app.ROOT).default_config()
        config["features"] = dict.fromkeys(config["features"], False)
        config["languages"] = {name: dict.fromkeys(roles, False)
                               for name, roles in config["languages"].items()}
        expected = {"nvim", "zellij", "rg", "fd", "git"}
        if not app.host.DARWIN:
            expected.update(("gio", "systemctl", "systemd-run"))
        tools = Path(env["HOME"]) / "tools"
        tools.mkdir()
        for name in expected:
            (tools / name).touch(mode=0o700)
        config["dependencies"]["overrides"] = dict.fromkeys(expected, "shared")
        options = maintenance._install_options(config, dry_run=True)
        options.application_upgrade = True
        options.application_base_config = config
        checked = set()

        def evidence(deps, name, path, **kwargs):
            checked.add(name)
            self.assertEqual(path, tools / name)
            return {"ok": True, "version": "fixture", "error": ""}

        with patch.dict(os.environ, env, clear=True), \
                patch.object(app.renorm_deps.Dependencies, "public_path", return_value=[tools]), \
                patch.object(app.renorm_deps.Dependencies, "candidate_evidence", evidence):
            _, selected, _, _ = app.dependency_plan(options)
            self.assertEqual(set(selected), expected)
            self.assertFalse(options.plan_blockers)
            runtime = app.RUNTIME_DATA
            runtime.mkdir(parents=True)
            choices = {name: str(path) for name, path in selected.items()}
            selection = {"schema": 4, "selected": choices, "verified": {}, "releases": {}}
            app.renorm_deps.write_selection(runtime, choices, selection)
            checked.clear()
            self.assertIsNone(managed.core_runtime_error(app, config, app.DATA))
            self.assertEqual(checked, expected)
            checked.clear()
            with patch.object(app.renorm_deps.Dependencies, "check", return_value=("ok", "")):
                self.assertTrue(managed.runtime_compatible(app, config, selection))
            self.assertEqual(checked, expected)
            (runtime / "commands/git").unlink()
            self.assertIn("git", managed.core_runtime_error(app, config, app.DATA))

    def test_application_upgrade_installs_added_core_private_and_reuses_shared(self):
        env = self.isolated()
        old_archive = self.build_edited_artifact(
            "deps-old-core", self.minimal_dependency_edits())
        app = self.upgrade_fake_app(env, old_archive)
        release = {"name": "legacy-core", "url": "https://example.invalid/legacy-core.tar.gz",
                   "sha256": "a" * 64, "members": ["legacy-core"]}
        new_archive = self.build_edited_artifact(
            "deps-new-core",
            self.minimal_dependency_edits(
                core=["legacy-core", "legacy-shared"], releases=[release],
                apt=["legacy-core", "legacy-shared"]))
        shared_bin = self.base / "shared-bin"
        shared_bin.mkdir()
        shared = shared_bin / "legacy-shared"
        shared.write_text("#!/bin/sh\nprintf '%s\\n' 'legacy-shared 1.0'\n")
        shared.chmod(0o755)
        def unpack(deps, name, target, archive=None):
            target.mkdir(parents=True)
            path = target / name
            path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{name} 1.0'\n")
            path.chmod(0o755)
            return path
        with patch.dict(os.environ, {"PATH": f"{shared_bin}:{env['PATH']}"}), \
                patch.object(app.renorm_deps.Dependencies, "unpack", unpack):
            self.upgrade_target(app, new_archive)
        selection = json.loads((app.RUNTIME_DATA / "dependencies.json").read_text())
        self.assertEqual(selection["selected"]["legacy-core"], "tools/legacy-core/legacy-core")
        self.assertEqual(selection["selected"]["legacy-shared"], str(shared))
        self.assertEqual(selection["releases"]["legacy-core"], "a" * 64)
        self.assertTrue(app.renorm_deps.command_matches(
            app.RUNTIME_DATA, "legacy-core", "tools/legacy-core/legacy-core"))
        self.assertTrue(app.renorm_deps.command_matches(
            app.RUNTIME_DATA, "legacy-shared", str(shared)))

    def test_application_upgrade_blocks_missing_or_incompatible_new_core_shared(self):
        env = self.isolated()
        old_archive = self.build_edited_artifact(
            "deps-old-shared", self.minimal_dependency_edits())
        app = self.upgrade_fake_app(env, old_archive)
        new_archive = self.build_edited_artifact(
            "deps-new-shared",
            self.minimal_dependency_edits(core=["legacy-shared"],
                                          apt=["legacy-shared"]))
        snapshot = self.persistent_snapshot(env)
        with self.assertRaisesRegex(RuntimeError, "legacy-shared"):
            self.upgrade_target(app, new_archive, dry_run=True)
        self.assertEqual(self.persistent_snapshot(env), snapshot)
        bad = self.base / "bad-shared"
        bad.mkdir()
        path = bad / "legacy-shared"
        path.write_text("#!/bin/sh\nexit 1\n")
        path.chmod(0o755)
        with patch.dict(os.environ, {"PATH": f"{bad}:{env['PATH']}"}):
            with self.assertRaisesRegex(RuntimeError, "legacy-shared"):
                self.upgrade_target(app, new_archive)
        self.assertEqual(self.persistent_snapshot(env), snapshot)

    def test_application_upgrade_rejects_incompatible_core_shared_with_historical_selected(self):
        import renorm_deps
        env = self.isolated()
        compatibility = json.loads(
            (self.checkout / "deps/compatibility.json").read_text())
        old_edits = self.minimal_dependency_edits(
            core=["legacy-shared"], apt=["legacy-shared"])
        compatibility["legacy-shared"] = {"version": "--version", "minimum": "1.0"}
        old_edits["deps/compatibility.json"] = json.dumps(compatibility, indent=2) + "\n"
        old_archive = self.build_edited_artifact("deps-old-compatible-shared", old_edits)
        app = self.upgrade_fake_app(env, old_archive)
        shared_bin = self.base / "shared-compat-bin"
        shared_bin.mkdir()
        shared = shared_bin / "legacy-shared"
        shared.write_text("#!/bin/sh\nprintf '%s\\n' 'legacy-shared 1.0'\n")
        shared.chmod(0o755)
        selection = app.Manager.read_json(app.RUNTIME_DATA / "dependencies.json")
        selection["selected"]["legacy-shared"] = str(shared)
        (app.RUNTIME_DATA / "dependencies.json").write_text(
            json.dumps(selection, indent=2) + "\n")
        wrapper = app.RUNTIME_DATA / "commands/legacy-shared"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(renorm_deps.command_script("legacy-shared", str(shared)))
        wrapper.chmod(0o755)
        new_edits = self.minimal_dependency_edits(
            core=["legacy-shared"], apt=["legacy-shared"])
        compatibility["legacy-shared"] = {"version": "--version", "minimum": "2.0"}
        new_edits["deps/compatibility.json"] = json.dumps(compatibility, indent=2) + "\n"
        new_archive = self.build_edited_artifact(
            "deps-new-incompatible-shared", new_edits)
        with patch.dict(os.environ, {"PATH": f"{shared_bin}:{env['PATH']}"}):
            config = app.renorm_config.load(
                app, app.renorm_config.Catalog(app.ROOT))
            self.assertEqual(
                app.renorm_deps.Dependencies(app).resolve(
                    "legacy-shared", config, probe=True)["status"],
                "compatible")
            manifest = app.MANIFEST.read_bytes()
            config_before = (app.CONFIG / "config.json").read_bytes()
            selection_before = (app.RUNTIME_DATA / "dependencies.json").read_bytes()
            with self.assertRaisesRegex(RuntimeError, "legacy-shared"):
                self.upgrade_target(app, new_archive)
            self.assertEqual(app.MANIFEST.read_bytes(), manifest)
            self.assertEqual((app.CONFIG / "config.json").read_bytes(), config_before)
            self.assertEqual((app.RUNTIME_DATA / "dependencies.json").read_bytes(),
                             selection_before)
            self.assertTrue(shared.is_file())
            self.assertTrue(wrapper.is_file())

    def test_application_upgrade_preserves_valid_optional_and_drops_missing_selection(self):
        env = self.isolated()
        old_archive = self.build_edited_artifact(
            "deps-old-optional-selection",
            self.minimal_dependency_edits(
                features=[
                    {"id": "legacy_optional", "name": "Legacy Optional",
                     "tools": ["legacy-opt", "missing-opt"],
                     "platforms": ["linux", "darwin"]},
                    {"id": "new_optional_marker", "name": "New Optional Marker",
                     "tools": [], "platforms": ["linux", "darwin"]},
                ]))
        app = self.upgrade_fake_app(env, old_archive)
        optional_bin = self.base / "optional-bin"
        optional_bin.mkdir()
        optional = optional_bin / "legacy-opt"
        optional.write_text("#!/bin/sh\nprintf '%s\\n' 'legacy-opt 1.0'\n")
        optional.chmod(0o755)
        selection = app.Manager.read_json(app.RUNTIME_DATA / "dependencies.json")
        selection["selected"]["legacy-opt"] = str(optional)
        selection["selected"]["missing-opt"] = str(optional_bin / "missing-opt")
        (app.RUNTIME_DATA / "dependencies.json").write_text(
            json.dumps(selection, indent=2) + "\n")
        new_archive = self.build_edited_artifact(
            "deps-new-optional-selection",
            self.minimal_dependency_edits(
                features=[
                    {"id": "legacy_optional", "name": "Legacy Optional",
                     "tools": ["legacy-opt", "missing-opt"],
                     "platforms": ["linux", "darwin"]},
                    {"id": "new_optional_marker", "name": "New Optional Marker",
                     "tools": [], "platforms": ["linux", "darwin"]},
                    {"id": "added_optional_marker", "name": "Added Optional",
                     "tools": [], "platforms": ["linux", "darwin"]},
                ]))
        with patch.dict(os.environ, {"PATH": f"{optional_bin}:{env['PATH']}"}):
            self.upgrade_target(app, new_archive)
        selection = json.loads((app.RUNTIME_DATA / "dependencies.json").read_text())
        self.assertEqual(selection["selected"]["legacy-opt"], str(optional))
        self.assertNotIn("missing-opt", selection["selected"])

    def test_application_upgrade_rejects_incompatible_staged_core_before_commit(self):
        env = self.isolated()
        old_archive = self.build_edited_artifact(
            "deps-old-staged-core", self.minimal_dependency_edits())
        app = self.upgrade_fake_app(env, old_archive)
        release = {"name": "legacy-core",
                   "url": "https://example.invalid/legacy-core.tar.gz",
                   "sha256": "5" * 64, "members": ["legacy-core"]}
        compatibility = json.loads(
            (self.checkout / "deps/compatibility.json").read_text())
        compatibility["legacy-core"] = {"version": "--version", "minimum": "2.0"}
        new_edits = self.minimal_dependency_edits(
            core=["legacy-core"], releases=[release], apt=["legacy-core"])
        new_edits["deps/compatibility.json"] = json.dumps(compatibility, indent=2) + "\n"
        new_archive = self.build_edited_artifact(
            "deps-new-staged-core", new_edits)
        def unpack(deps, name, target, archive=None):
            target.mkdir(parents=True)
            path = target / name
            path.write_text("#!/bin/sh\nprintf '%s\\n' 'legacy-core 1.0'\n")
            path.chmod(0o755)
            return path
        manifest = app.MANIFEST.read_bytes()
        config_before = (app.CONFIG / "config.json").read_bytes()
        selection_before = (app.RUNTIME_DATA / "dependencies.json").read_bytes()
        with patch.object(app.renorm_deps.Dependencies, "unpack", unpack):
            with self.assertRaisesRegex(
                    RuntimeError, "Target Core dependencies are not compatible after staging"):
                self.upgrade_target(app, new_archive)
        self.assertEqual(app.MANIFEST.read_bytes(), manifest)
        self.assertEqual((app.CONFIG / "config.json").read_bytes(), config_before)
        self.assertEqual((app.RUNTIME_DATA / "dependencies.json").read_bytes(),
                         selection_before)
        self.assertFalse((app.RUNTIME_DATA / "tools/legacy-core").exists())
        self.assertFalse(managed.pending(app))

    def test_application_upgrade_does_not_install_added_optional_dependencies(self):
        env = self.isolated()
        old_archive = self.build_edited_artifact(
            "deps-old-opt", self.minimal_dependency_edits())
        app = self.upgrade_fake_app(env, old_archive)
        release = {"name": "legacy-opt", "url": "https://example.invalid/legacy-opt.tar.gz",
                   "sha256": "b" * 64, "members": ["legacy-opt"]}
        new_archive = self.build_edited_artifact(
            "deps-new-opt",
            self.minimal_dependency_edits(
                features=[{"id": "legacy_optional", "name": "Legacy Optional",
                           "tools": ["legacy-opt", "legacy-opt-mason", "legacy-opt-shared"],
                           "platforms": ["linux", "darwin"]}],
                releases=[release],
                mason={"legacy-opt-mason": {"label": "Legacy Mason",
                                            "executable": "legacy-opt-mason"}},
                apt=["legacy-opt", "legacy-opt-shared"]))
        with patch.object(app.renorm_deps.Dependencies, "unpack",
                          side_effect=AssertionError("optional dependency was installed")):
            self.upgrade_target(app, new_archive)
        selection = json.loads((app.RUNTIME_DATA / "dependencies.json").read_text())
        for name in ("legacy-opt", "legacy-opt-mason", "legacy-opt-shared"):
            self.assertNotIn(name, selection["selected"])
        self.assertFalse((app.RUNTIME_DATA / "tools/legacy-opt").exists())
        self.assertFalse((app.RUNTIME_DATA / "mason/packages/legacy-opt-mason").exists())

    def test_application_upgrade_removes_deleted_private_release_config_and_records(self):
        import renorm_deps
        env = self.isolated()
        release = {"name": "legacy-priv", "url": "https://example.invalid/legacy-priv.tar.gz",
                   "sha256": "c" * 64, "members": ["legacy-priv"]}
        old_archive = self.build_edited_artifact(
            "deps-old-private",
            self.minimal_dependency_edits(
                features=[{"id": "legacy_private", "name": "Legacy Private",
                           "tools": ["legacy-priv"], "platforms": ["linux", "darwin"]}],
                releases=[release], apt=["legacy-priv"]))
        app = self.upgrade_fake_app(env, old_archive)
        config = app.renorm_config.load(app, app.renorm_config.Catalog(app.ROOT))
        config["features"]["legacy_private"] = True
        config["dependencies"]["overrides"]["legacy-priv"] = "shared"
        app.renorm_config.save(app, config)
        path = self.write_private_tool(app, "legacy-priv", "c" * 64)
        records = {"apt": {}, "files": {
            "legacy-priv": {"directory": str(path.parent), "sha256": "c" * 64,
                            "files": {}}},
            "private_files": {"legacy-priv": {"archive_sha256": "c" * 64}},
            "mason": {}, "transactions": []}
        (app.STATE / "dependencies.json").write_text(json.dumps(records, indent=2) + "\n")
        new_archive = self.build_edited_artifact(
            "deps-new-private", self.minimal_dependency_edits())
        snapshot = self.persistent_snapshot(env)
        self.upgrade_target(app, new_archive, dry_run=True)
        self.assertEqual(self.persistent_snapshot(env), snapshot)
        self.upgrade_target(app, new_archive)
        self.assertFalse((app.RUNTIME_DATA / "tools/legacy-priv").exists())
        self.assertFalse((app.RUNTIME_DATA / "commands/legacy-priv").exists())
        selection = json.loads((app.RUNTIME_DATA / "dependencies.json").read_text())
        for section in ("selected", "verified", "releases"):
            self.assertNotIn("legacy-priv", selection.get(section, {}))
        state = json.loads((app.STATE / "dependencies.json").read_text())
        self.assertNotIn("legacy-priv", state.get("files", {}))
        self.assertNotIn("legacy-priv", state.get("private_files", {}))
        saved = json.loads((app.CONFIG / "config.json").read_text())
        self.assertNotIn("legacy-priv", saved["dependencies"]["overrides"])
        self.assertNotIn("legacy_private", saved["features"])

    def test_application_upgrade_preserves_modified_or_unverified_private_release(self):
        env = self.isolated()
        releases = [
            {"name": "modified-priv", "url": "https://example.invalid/modified-priv.tar.gz",
             "sha256": "3" * 64, "members": ["modified-priv"]},
            {"name": "unverified-priv", "url": "https://example.invalid/unverified-priv.tar.gz",
             "sha256": "4" * 64, "members": ["unverified-priv"]},
        ]
        old_archive = self.build_edited_artifact(
            "deps-old-ownership",
            self.minimal_dependency_edits(
                features=[{"id": "legacy_private", "name": "Legacy Private",
                           "tools": ["modified-priv", "unverified-priv"],
                           "platforms": ["linux", "darwin"]}],
                releases=releases, apt=["modified-priv", "unverified-priv"]))
        app = self.upgrade_fake_app(env, old_archive)
        modified = self.write_private_tool(app, "modified-priv", "3" * 64)
        modified.write_text(modified.read_text() + "\n# replaced by user\n")
        unverified = self.write_private_tool(app, "unverified-priv", "4" * 64)
        selection_path = app.RUNTIME_DATA / "dependencies.json"
        selection = json.loads(selection_path.read_text())
        del selection["verified"]["unverified-priv"]
        selection_path.write_text(json.dumps(selection, indent=2) + "\n")
        new_archive = self.build_edited_artifact(
            "deps-new-ownership", self.minimal_dependency_edits())
        self.upgrade_target(app, new_archive)
        self.assertTrue(modified.is_file())
        self.assertIn("replaced by user", modified.read_text())
        self.assertTrue(unverified.is_file())
        selection = json.loads(selection_path.read_text())
        for name in ("modified-priv", "unverified-priv"):
            self.assertNotIn(name, selection["selected"])
            self.assertNotIn(name, selection["releases"])

    def test_application_upgrade_removes_owned_mason_and_preserves_manual_package(self):
        env = self.isolated()
        old_archive = self.build_edited_artifact(
            "deps-old-mason",
            self.minimal_dependency_edits(
                mason={
                    "legacy-owned": {"label": "Legacy Owned", "executable": "legacy-owned"},
                    "legacy-manual": {"label": "Legacy Manual", "executable": "legacy-manual"},
                }))
        app = self.upgrade_fake_app(env, old_archive)
        deps = app.renorm_deps.Dependencies(app)
        packages = {}
        for name in ("legacy-owned", "legacy-manual"):
            package = app.RUNTIME_DATA / "mason/packages" / name
            package.mkdir(parents=True)
            executable = package / name
            executable.write_text(f"#!/bin/sh\nprintf '%s\\n' '{name} 1.0'\n")
            executable.chmod(0o755)
            (package / "mason-receipt.json").write_text(json.dumps({
                "source": {"id": f"pkg:github/example/{name}@1.0"}}))
            link = app.RUNTIME_DATA / "mason/bin" / name
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(f"../packages/{name}/{name}")
            packages[name] = package
        deps = app.renorm_deps.Dependencies(app)
        meta = deps.mason_receipts()["legacy-owned"]
        deps.records["mason"] = {"legacy-owned": {key: meta[key] for key in
                                                 ("source", "version", "receipt_sha256")}}
        deps.store()
        (app.RUNTIME_DATA / "mason-selected.txt").write_text("legacy-owned\nlegacy-manual\n")
        new_archive = self.build_edited_artifact(
            "deps-new-mason", self.minimal_dependency_edits())
        self.upgrade_target(app, new_archive)
        self.assertFalse(packages["legacy-owned"].exists())
        self.assertFalse((app.RUNTIME_DATA / "mason/bin/legacy-owned").is_symlink())
        self.assertTrue(packages["legacy-manual"].is_dir())
        self.assertTrue((app.RUNTIME_DATA / "mason/bin/legacy-manual").is_symlink())
        state = json.loads((app.STATE / "dependencies.json").read_text())
        self.assertNotIn("legacy-owned", state.get("mason", {}))
        self.assertNotIn("legacy-owned",
                         (app.RUNTIME_DATA / "mason-selected.txt").read_text())

    def test_application_upgrade_removes_deleted_shared_references_only(self):
        env = self.isolated()
        old_archive = self.build_edited_artifact(
            "deps-old-shared-del",
            self.minimal_dependency_edits(
                features=[{"id": "legacy_shared", "name": "Legacy Shared",
                           "tools": ["legacy-shared"], "platforms": ["linux", "darwin"]}],
                apt=["legacy-shared"]))
        app = self.upgrade_fake_app(env, old_archive)
        config = app.renorm_config.load(app, app.renorm_config.Catalog(app.ROOT))
        config["dependencies"]["overrides"]["legacy-shared"] = "shared"
        app.renorm_config.save(app, config)
        external_dir = self.base / "external-shared"
        external_dir.mkdir()
        external = external_dir / "legacy-shared"
        external.write_text("#!/bin/sh\nprintf '%s\\n' 'legacy-shared 1.0'\n")
        external.chmod(0o755)
        selection = app.Manager.read_json(app.RUNTIME_DATA / "dependencies.json")
        selection["selected"]["legacy-shared"] = str(external)
        (app.RUNTIME_DATA / "dependencies.json").write_text(
            json.dumps(selection, indent=2) + "\n")
        wrapper = app.RUNTIME_DATA / "commands/legacy-shared"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text("#!/bin/sh\n")
        wrapper.chmod(0o755)
        new_archive = self.build_edited_artifact(
            "deps-new-shared-del", self.minimal_dependency_edits())
        self.upgrade_target(app, new_archive)
        self.assertTrue(external.is_file())
        self.assertFalse(wrapper.exists())
        selection = json.loads((app.RUNTIME_DATA / "dependencies.json").read_text())
        self.assertNotIn("legacy-shared", selection["selected"])
        saved = json.loads((app.CONFIG / "config.json").read_text())
        self.assertNotIn("legacy-shared", saved["dependencies"]["overrides"])

    def test_application_upgrade_replaces_core_dependency_and_rolls_back_install_failure(self):
        env = self.isolated()
        old_release = {"name": "legacy-old", "url": "https://example.invalid/legacy-old.tar.gz",
                       "sha256": "e" * 64, "members": ["legacy-old"]}
        old_archive = self.build_edited_artifact(
            "deps-old-replace",
            self.minimal_dependency_edits(
                core=["legacy-old"], releases=[old_release], apt=["legacy-old"]))
        app = self.upgrade_fake_app(env, old_archive)
        config = app.renorm_config.load(app, app.renorm_config.Catalog(app.ROOT))
        config["dependencies"]["overrides"]["legacy-old"] = "private"
        app.renorm_config.save(app, config)
        old_path = self.write_private_tool(app, "legacy-old", "e" * 64)
        new_release = {"name": "legacy-new", "url": "https://example.invalid/legacy-new.tar.gz",
                       "sha256": "f" * 64, "members": ["legacy-new"]}
        new_archive = self.build_edited_artifact(
            "deps-new-replace",
            self.minimal_dependency_edits(
                core=["legacy-new"], releases=[new_release], apt=["legacy-new"]))
        manifest = app.MANIFEST.read_bytes()
        config_before = (app.CONFIG / "config.json").read_bytes()
        selection_before = (app.RUNTIME_DATA / "dependencies.json").read_bytes()
        with patch.object(app.renorm_deps.Dependencies, "unpack",
                          side_effect=OSError("install failed")):
            with self.assertRaisesRegex(OSError, "install failed"):
                self.upgrade_target(app, new_archive)
        self.assertEqual(app.MANIFEST.read_bytes(), manifest)
        self.assertEqual((app.CONFIG / "config.json").read_bytes(), config_before)
        self.assertEqual((app.RUNTIME_DATA / "dependencies.json").read_bytes(),
                         selection_before)
        self.assertTrue(old_path.is_file())
        self.assertFalse(list(app.DATA.glob(".candidate-*")))
        self.assertFalse(managed.pending(app))
        def unpack(deps, name, target, archive=None):
            target.mkdir(parents=True)
            path = target / name
            path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{name} 2.0'\n")
            path.chmod(0o755)
            return path
        with patch.object(app.renorm_deps.Dependencies, "unpack", unpack):
            self.upgrade_target(app, new_archive)
        self.assertFalse((app.RUNTIME_DATA / "tools/legacy-old").exists())
        self.assertTrue((app.RUNTIME_DATA / "tools/legacy-new/legacy-new").is_file())
        selection = json.loads((app.RUNTIME_DATA / "dependencies.json").read_text())
        self.assertNotIn("legacy-old", selection["selected"])
        self.assertEqual(selection["selected"]["legacy-new"], "tools/legacy-new/legacy-new")
        self.assertEqual(selection["releases"]["legacy-new"], "f" * 64)
        saved = json.loads((app.CONFIG / "config.json").read_text())
        self.assertEqual(saved["dependencies"]["overrides"], {})

    def test_application_upgrade_refreshes_private_pin_and_preserves_provider_config(self):
        env = self.isolated()
        old_release = {"name": "pin-tool", "url": "https://example.invalid/pin-tool-1.tar.gz",
                       "sha256": "1" * 64, "members": ["pin-tool"]}
        old_archive = self.build_edited_artifact(
            "deps-old-pin",
            self.minimal_dependency_edits(
                core=["pin-tool"], releases=[old_release], apt=["pin-tool"]))
        app = self.upgrade_fake_app(env, old_archive)
        config = app.renorm_config.load(app, app.renorm_config.Catalog(app.ROOT))
        config["dependencies"]["overrides"]["pandoc"] = "shared"
        app.renorm_config.save(app, config)
        path = self.write_private_tool(app, "pin-tool", "1" * 64)
        new_release = {"name": "pin-tool", "url": "https://example.invalid/pin-tool-2.tar.gz",
                       "sha256": "2" * 64, "members": ["pin-tool"]}
        new_archive = self.build_edited_artifact(
            "deps-new-pin",
            self.minimal_dependency_edits(
                core=["pin-tool"], releases=[new_release], apt=["pin-tool"]))
        def unpack(deps, name, target, archive=None):
            target.mkdir(parents=True)
            path = target / name
            path.write_text("#!/bin/sh\nprintf '%s\\n' 'pin-tool 2.0'\n")
            path.chmod(0o755)
            return path
        with patch.object(app.renorm_deps.Dependencies, "unpack", unpack):
            self.upgrade_target(app, new_archive)
        selection = json.loads((app.RUNTIME_DATA / "dependencies.json").read_text())
        self.assertEqual(selection["selected"]["pin-tool"], "tools/pin-tool/pin-tool")
        self.assertEqual(selection["releases"]["pin-tool"], "2" * 64)
        self.assertIn("2.0", (app.RUNTIME_DATA / "tools/pin-tool/pin-tool").read_text())
        saved = json.loads((app.CONFIG / "config.json").read_text())
        self.assertEqual(saved["dependencies"]["overrides"], {"pandoc": "shared"})

    def test_application_upgrade_rolls_back_failed_dependency_cleanup(self):
        env = self.isolated()
        release = {"name": "legacy-priv", "url": "https://example.invalid/legacy-priv.tar.gz",
                   "sha256": "d" * 64, "members": ["legacy-priv"]}
        old_archive = self.build_edited_artifact(
            "deps-old-rollback",
            self.minimal_dependency_edits(
                features=[{"id": "legacy_private", "name": "Legacy Private",
                           "tools": ["legacy-priv"], "platforms": ["linux", "darwin"]}],
                releases=[release], apt=["legacy-priv"]))
        app = self.upgrade_fake_app(env, old_archive)
        config = app.renorm_config.load(app, app.renorm_config.Catalog(app.ROOT))
        config["dependencies"]["overrides"]["legacy-priv"] = "private"
        app.renorm_config.save(app, config)
        path = self.write_private_tool(app, "legacy-priv", "d" * 64)
        (app.STATE / "dependencies.json").write_text(json.dumps({
            "apt": {}, "files": {}, "mason": {}, "transactions": []}) + "\n")
        new_archive = self.build_edited_artifact(
            "deps-new-rollback", self.minimal_dependency_edits())
        manifest = app.MANIFEST.read_bytes()
        config_before = (app.CONFIG / "config.json").read_bytes()
        selection_before = (app.RUNTIME_DATA / "dependencies.json").read_bytes()
        replace = app.replace_file
        def fail_manifest(file_path, data, mode):
            if file_path == app.MANIFEST and data != manifest:
                raise OSError("manifest write interrupted")
            return replace(file_path, data, mode)
        with patch.object(app, "replace_file", side_effect=fail_manifest):
            with self.assertRaisesRegex(OSError, "manifest write interrupted"):
                self.upgrade_target(app, new_archive)
        self.assertEqual(app.MANIFEST.read_bytes(), manifest)
        self.assertEqual((app.CONFIG / "config.json").read_bytes(), config_before)
        self.assertEqual((app.RUNTIME_DATA / "dependencies.json").read_bytes(),
                         selection_before)
        self.assertTrue(path.is_file())
        self.assertTrue((app.RUNTIME_DATA / "commands/legacy-priv").is_file())
        self.assertFalse(managed.pending(app))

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
                                # The worker exercises shell-hook activation without accessing systemd.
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

    def test_existing_managed_upgrade_preserves_hooks_until_install_refreshes(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True), patch.object(managed, "check_inactive"):
            self.lifecycle_fixture(app)
            manifest = app.manifest()
            manifest.pop("shell_hooks", None)
            bashrc = app.HOME / ".bashrc"
            bashrc.parent.mkdir(parents=True, exist_ok=True)
            bashrc.write_bytes(b"# user bash\n" + app.LEGACY_BASH_HOOK)
            zshrc = app.HOME / ".zshrc"
            zshrc.write_bytes(b"# user zsh\n")
            manifest["bash_hook"] = {
                "path": str(bashrc.resolve()), "separator": False, "created": False}
            app.replace_file(app.MANIFEST, deployment.canonical(manifest), 0o600)
            target = self.altered_artifact("legacy-hook-upgrade", "config/tmux.conf")
            with managed.using_root(app, Path(app.manifest()["root"])), \
                    patch.object(app, "runtime_repairs", return_value={}), \
                    patch.object(managed, "runtime_compatible", return_value=True):
                managed.upgrade_artifact(app, target, self.managed_options())
            switched = app.manifest()
            self.assertEqual(switched["bash_hook"], manifest["bash_hook"])
            self.assertNotIn("shell_hooks", switched)
            self.assertFalse((app.HOME / ".profile").exists())
            self.assertEqual(bashrc.read_bytes(), b"# user bash\n" + app.LEGACY_BASH_HOOK)
            self.assertEqual(zshrc.read_bytes(), b"# user zsh\n")

            options = self.managed_options(pilot=False)
            with managed.using_root(app, Path(switched["root"])), \
                    patch.object(app, "dependency_plan", return_value=(None, {}, {}, {})), \
                    patch.object(app, "setup_runtime", return_value=None):
                with app.renorm_maintenance.locked(app):
                    app.renorm_maintenance.install(app, options)
            refreshed = app.manifest()
            self.assertNotIn("bash_hook", refreshed)
            hooks = {item["path"] for item in refreshed["shell_hooks"]}
            self.assertIn(str(bashrc.resolve()), hooks)
            self.assertIn(str(zshrc.resolve()), hooks)
            self.assertEqual(bashrc.read_bytes(), b"# user bash\n" + app.BASH_HOOK)
            self.assertEqual(zshrc.read_bytes(), b"# user zsh\n" + app.ZSH_HOOK)

    def test_zdotdir_change_fails_safe_during_shell_hook_recovery(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True), patch.object(managed, "check_inactive"):
            self.lifecycle_fixture(app)
            current = app.manifest()
            target = self.altered_artifact("zdotdir-recovery", "config/tmux.conf")
            metadata = deployment.artifact_metadata(
                deployment.read_json(target, deployment.ARTIFACT))
            root = managed.stage(app, target, metadata, dry_run=False)
            targets = app.paths(root)
            info = dict(current, root=str(root), artifact_id=metadata["artifact_id"],
                        links={str(path): str(dest) for path, dest in targets.items()})
            zdot_a = self.base / "zdot-a"
            zdot_b = self.base / "zdot-b"
            zdot_a.mkdir()
            zdot_b.mkdir()
            zsh_b = zdot_b / ".zshrc"
            zsh_b.write_bytes(b"user-b\n")
            zsh_a = zdot_a / ".zshrc"
            replace = app.replace_file

            def interrupt_manifest(path, data, mode):
                if path == app.MANIFEST:
                    raise OSError("manifest write interrupted")
                replace(path, data, mode)

            with patch.dict(os.environ, {"ZDOTDIR": str(zdot_a)}):
                entry = managed.activation_file(app, "shell_zshrc", app.ZSH_HOOK, 0o600)
                with patch.object(app, "replace_file", side_effect=interrupt_manifest):
                    with self.assertRaisesRegex(OSError, "manifest write interrupted"):
                        managed.activate(
                            app, current, targets, deployment.canonical(info),
                            app.RollbackStack(), managed=True, files={"shell_zshrc": entry})
            self.assertTrue(managed.pending(app))
            self.assertEqual(zsh_a.read_bytes(), app.ZSH_HOOK)
            with patch.dict(os.environ, {"ZDOTDIR": str(zdot_b)}):
                with self.assertRaisesRegex(RuntimeError, "ZDOTDIR"):
                    managed.recover(app)
            self.assertTrue(managed.pending(app))
            self.assertEqual(zsh_a.read_bytes(), app.ZSH_HOOK)
            self.assertEqual(zsh_b.read_bytes(), b"user-b\n")
            with patch.dict(os.environ, {"ZDOTDIR": str(zdot_a)}):
                managed.recover(app)
            self.assertFalse(managed.pending(app))
            self.assertFalse(zsh_a.exists())
            self.assertEqual(app.manifest(), current)
            self.assertEqual(zsh_b.read_bytes(), b"user-b\n")

    def test_runtime_reuse_checks_required_recorded_tools_without_discovery(self):
        env = self.isolated()
        app = self.load_app(env)
        import renorm_deps
        app.RUNTIME_DATA.mkdir(parents=True)
        tool = app.RUNTIME_DATA / "core-tool"
        tool.touch(mode=0o700)
        compiler = app.RUNTIME_DATA / "mason/bin/compiler"
        compiler.parent.mkdir(parents=True)
        compiler.touch(mode=0o700)
        compiler_version = app.RUNTIME_DATA / "mason/bin/compiler-version"
        compiler_version.touch(mode=0o700)
        selection = {"schema": 4, "selected": {
            "core": "core-tool", "compiler": "mason/bin/compiler",
            "disabled": "missing"}}
        deps = SimpleNamespace(
            app=SimpleNamespace(RUNTIME_DATA=app.RUNTIME_DATA, ROOT=ROOT,
                                STATE=app.STATE, CACHE=app.CACHE),
            catalog=SimpleNamespace(
                core=["core"], runtime_tools=lambda *args: {
                    "core", "compiler", "optional-tool", "optional-mason"}),
            names=["core", "optional-tool", "disabled"],
            mason={"compiler": {"executable": "compiler",
                                "version_executable": "compiler-version"},
                   "optional-mason": {"executable": "optional-mason"}},
            releases={}, libraries={}, observation=nullcontext,
            mason_selection=lambda: ["compiler"],
            _mason_probe=lambda *args: ("valid", True),
            configured_policy=lambda config, name: "private",
            managed_resolved=lambda path: Path(path).is_relative_to(app.RUNTIME_DATA),
            mason_target_error=lambda name, path, runtime=None: "",
            resolve=lambda name, config: {
                "target": (tool if name == "core" else compiler
                           if name == "compiler" else None),
                "effective": "private" if name in ("core", "compiler") else None,
                "error": "" if name in ("core", "compiler") else "missing"},
        )
        import renorm_validation
        with patch.object(renorm_deps, "Dependencies", return_value=deps), \
                patch.object(renorm_validation, "_mason_receipt_error", return_value=""):
            deps.check = lambda *args: ("invalid", "requires a newer version")
            self.assertFalse(managed.runtime_compatible(app, {}, selection))
            deps.check = lambda name, path: ("compatible", "") if path == tool else self.fail(name)
            self.assertFalse(managed.runtime_compatible(
                app, {}, {"schema": 4, "selected": {}}))
            self.assertFalse(managed.runtime_compatible(
                app, {}, {"selected": selection["selected"]}))
            self.assertFalse(managed.runtime_compatible(
                app, {}, {"schema": 2, "selected": selection["selected"]}))
            self.assertFalse(managed.runtime_compatible(
                app, {}, {"schema": 4, "selected": {"core": None}}))
            self.assertFalse(managed.runtime_compatible(app, {}, selection))
            wrapper = app.RUNTIME_DATA / "commands/core"
            wrapper.parent.mkdir()
            wrapper.write_text(renorm_deps.command_script("core", "core-tool"))
            wrapper.chmod(0o700)
            for alias in ("compiler", "compiler-version"):
                path = app.RUNTIME_DATA / "commands" / alias
                path.write_text(renorm_deps.command_script(alias, f"mason/bin/{alias}"))
                path.chmod(0o700)
            self.assertTrue(managed.runtime_compatible(app, {}, selection))
            # Core must remain recorded even when optional tools are absent.
            self.assertFalse(managed.runtime_compatible(
                app, {}, {"schema": 4, "selected": {"compiler": "mason/bin/compiler"}}))
            # A recorded non-core dependency remains strictly validated.
            broken = {"schema": 4, "selected": dict(
                selection["selected"], compiler="mason/bin/missing")}
            self.assertFalse(managed.runtime_compatible(app, {}, broken))
            # A broken required companion wrapper prevents reuse.
            companion = app.RUNTIME_DATA / "commands/compiler-version"
            companion.write_text(renorm_deps.command_script(
                "compiler-version", "/missing/compiler-version"))
            companion.chmod(0o700)
            self.assertFalse(managed.runtime_compatible(app, {}, selection))
            companion.write_text(renorm_deps.command_script(
                "compiler-version", "mason/bin/compiler-version"))
            companion.chmod(0o700)
            # A valid Private Mason fallback is accepted under a Shared preference.
            deps.configured_policy = lambda config, name: "shared"
            self.assertTrue(managed.runtime_compatible(app, {}, selection))
            # Invalid Private provenance from the resolver rejects the runtime.
            deps.resolve = lambda name, config: {
                "target": tool if name == "core" else None,
                "effective": "private" if name == "core" else None,
                "error": "" if name == "core" else "ownership record is missing"}
            self.assertFalse(managed.runtime_compatible(app, {}, selection))
            # Legal uninstalled optional non-core tools do not block reuse.
            self.assertTrue(managed.runtime_compatible(app, {}, {
                "schema": 4, "selected": {"core": "core-tool"}}))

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
                plan = app.renorm_maintenance.plan_uninstall(app, keep_config=True)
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
                self.assertFalse(app.RUNTIME_DATA.exists())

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
                plan = app.renorm_maintenance.plan_uninstall(app, keep_config=True)
                app.renorm_maintenance.apply_uninstall(app, plan)
            self.assertFalse(store.exists())
            self.assertTrue(self.checkout.is_dir())

    def test_upgrade_cli_switches_versions_cleans_old_and_noops(self):
        env = self.isolated()
        active_archive = self.build_edited_artifact(
            "minimal-active", self.minimal_runtime_edits())
        candidate_archive = self.build_edited_artifact(
            "minimal-candidate",
            self.minimal_runtime_edits({
                "config/tmux.conf": (self.checkout / "config/tmux.conf").read_bytes()
                                    + b"\n# compatible candidate\n",
            }))
        active_meta = self.artifact_metadata(active_archive)
        candidate_meta = self.artifact_metadata(candidate_archive)
        self.assertNotEqual(active_meta["artifact_id"], candidate_meta["artifact_id"])
        self.install_minimal_deployment(env, active_archive)
        self.assertEqual(self.manifest_record(env)["artifact_id"], active_meta["artifact_id"])
        before = self.persistent_snapshot(env)
        versions = Path(env["XDG_DATA_HOME"]) / "renormterm-app/versions"

        noop = self.run_active_cli(env, "manage", "upgrade", "--archive",
                                   str(active_archive), "--yes")
        self.assertEqual(noop.returncode, 0, noop.stdout + noop.stderr)
        self.assertIn("Already active", noop.stdout)
        self.assertEqual(self.persistent_snapshot(env), before)
        noop_dry = self.run_active_cli(env, "manage", "upgrade", "--archive",
                                       str(active_archive), "--dry-run")
        self.assertEqual(noop_dry.returncode, 0, noop_dry.stdout + noop_dry.stderr)
        self.assertIn("Already active", noop_dry.stdout)
        self.assertEqual(self.persistent_snapshot(env), before)

        dry = self.run_active_cli(env, "manage", "upgrade", "--archive",
                                  str(candidate_archive), "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("Upgrade application:", dry.stdout)
        self.assertIn("Reuse the current private runtime.", dry.stdout)
        self.assertEqual(self.persistent_snapshot(env), before)
        self.assertEqual(list(Path(env["TMPDIR"]).glob("renorm-install.*")), [])

        upgraded = self.run_active_cli(env, "manage", "upgrade", "--archive",
                                       str(candidate_archive), "--yes")
        self.assertEqual(upgraded.returncode, 0, upgraded.stdout + upgraded.stderr)
        record = self.manifest_record(env)
        self.assertEqual(record["artifact_id"], candidate_meta["artifact_id"])
        self.assertNotIn("previous_artifact_id", record)
        self.assertEqual({path.name for path in versions.iterdir()},
                         {candidate_meta["artifact_id"]})
        entry = Path(env["HOME"]) / ".local/bin/renorm"
        self.assertEqual(entry.resolve(),
                         managed.version_path(
                             SimpleNamespace(DATA=Path(env["XDG_DATA_HOME"]) / "renormterm"),
                             candidate_meta["artifact_id"]).joinpath("bin/renorm").resolve())
        after_upgrade = self.persistent_snapshot(env)

        # A compatible older release can be selected again (downgrade).
        downgraded = self.run_active_cli(env, "manage", "upgrade", "--archive",
                                         str(active_archive), "--yes")
        self.assertEqual(downgraded.returncode, 0,
                         downgraded.stdout + downgraded.stderr)
        record = self.manifest_record(env)
        self.assertEqual(record["artifact_id"], active_meta["artifact_id"])
        self.assertEqual({path.name for path in versions.iterdir()},
                         {active_meta["artifact_id"]})
        self.assertEqual(entry.resolve(), Path(record["root"]) / "bin/renorm")
        self.assertEqual(list(Path(env["TMPDIR"]).glob("renorm-install.*")), [])

    def test_upgrade_same_version_different_artifact_switches(self):
        env = self.isolated()
        first_archive = self.build_edited_artifact(
            "same-version-first", self.minimal_runtime_edits())
        second_archive = self.build_edited_artifact(
            "same-version-second",
            self.minimal_runtime_edits({
                "config/tmux.conf": (self.checkout / "config/tmux.conf").read_bytes()
                                    + b"\n# same version, different artifact\n",
            }))
        first = self.artifact_metadata(first_archive)
        second = self.artifact_metadata(second_archive)
        self.assertEqual(first["version"], second["version"])
        self.assertNotEqual(first["artifact_id"], second["artifact_id"])
        self.install_minimal_deployment(env, first_archive)
        result = self.run_active_cli(env, "manage", "upgrade", "--archive",
                                     str(second_archive), "--yes")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        record = self.manifest_record(env)
        self.assertEqual(record["artifact_id"], second["artifact_id"])
        versions = Path(env["XDG_DATA_HOME"]) / "renormterm-app/versions"
        self.assertEqual({path.name for path in versions.iterdir()},
                         {second["artifact_id"]})

    def test_incompatible_target_never_executes_entry_and_preserves_state(self):
        env = self.isolated()
        active_archive = self.build_edited_artifact(
            "minimal-active", self.minimal_runtime_edits())
        self.install_minimal_deployment(env, active_archive)
        sentinel = Path(env["HOME"]) / "incompatible-entry-ran"
        sentinel_code = (
            f"#!/usr/bin/env python3\nfrom pathlib import Path\n"
            f"Path({str(sentinel)!r}).touch()\n"
        )
        target_archive = self.build_edited_artifact(
            "incompatible-index",
            self.minimal_runtime_edits({
                "bin/renorm": sentinel_code,
                "bin/renorm_managed.py": self.replace_declaration(
                    "bin/renorm_managed.py", "INDEX_VERSION", 2),
            }))
        before = self.persistent_snapshot(env)
        for flags in (("--dry-run",), ("--yes",)):
            with self.subTest(flags=flags):
                result = self.run_active_cli(
                    env, "manage", "upgrade", "--archive", str(target_archive), *flags)
                self.assertNotEqual(result.returncode, 0)
                text = result.stdout + result.stderr
                self.assertIn("project index", text)
                self.assertNotIn("Cannot verify workspace activity", text)
                self.assertFalse(sentinel.exists())
                self.assertEqual(self.persistent_snapshot(env), before)
                self.assertEqual(list(Path(env["TMPDIR"]).glob("renorm-install.*")), [])

    def test_activity_blocks_delegated_upgrade_when_live_or_unverifiable(self):
        env = self.isolated()
        active_archive = self.build_edited_artifact(
            "minimal-active", self.minimal_runtime_edits())
        candidate_archive = self.build_edited_artifact(
            "minimal-candidate",
            self.minimal_runtime_edits({
                "config/tmux.conf": (self.checkout / "config/tmux.conf").read_bytes()
                                    + b"\n# compatible candidate\n",
            }))
        app = self.install_minimal_deployment(env, active_archive)
        runtime_root = Path(app.zellij_env(False)["ZELLIJ_SOCKET_DIR"])
        self.assertEqual(runtime_root, Path(env["XDG_RUNTIME_DIR"]) / "renormterm")
        self.assertFalse(runtime_root.is_relative_to(app.host.runtime_base()))
        runtime_root.mkdir(mode=0o700)
        version_root = runtime_root / "contract_version_1"
        version_root.mkdir(mode=0o700)
        socket_path = version_root / "renormterm-active"
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(socket_path))
        listener.listen(4)
        self.addCleanup(listener.close)
        server = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time; time.sleep(60)",
             "--server", str(socket_path)],
            env=dict(os.environ, ZELLIJ_SESSION_NAME="renormterm-active"),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        before = self.persistent_snapshot(env)
        try:
            active = self.run_active_cli(
                env, "manage", "upgrade", "--archive", str(candidate_archive), "--dry-run")
            self.assertNotEqual(active.returncode, 0)
            self.assertIn("sessions: renormterm-active", active.stdout + active.stderr)
            self.assertEqual(self.persistent_snapshot(env), before)
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)

        listener.close()
        socket_path.unlink()
        version_root.rmdir()
        version_root.symlink_to(Path(env["XDG_RUNTIME_DIR"]) / "missing-version")
        before = self.persistent_snapshot(env)
        unknown = self.run_active_cli(
            env, "manage", "upgrade", "--archive", str(candidate_archive), "--dry-run")
        self.assertNotEqual(unknown.returncode, 0)
        self.assertIn("unverified process state", unknown.stdout + unknown.stderr)
        self.assertEqual(self.persistent_snapshot(env), before)

    def test_deploy_local_managed_upgrade_uses_active_compatibility_boundary(self):
        env = self.isolated()
        active_archive = self.build_edited_artifact(
            "minimal-active", self.minimal_runtime_edits())
        self.install_minimal_deployment(env, active_archive)
        checkout = self.local_deploy_checkout()
        import re
        target = checkout / "bin/renorm_managed.py"
        original = target.read_text()
        updated, count = re.subn(r"^INDEX_VERSION = 3$", "INDEX_VERSION = 2",
                                 original, count=1, flags=re.M)
        self.assertEqual(count, 1)
        target.write_text(updated)
        sentinel = Path(env["HOME"]) / "deploy-local-target-ran"
        (checkout / "bin/renorm").write_text(
            f"#!/usr/bin/env python3\nfrom pathlib import Path\n"
            f"Path({str(sentinel)!r}).touch()\n")
        (checkout / "bin/renorm").chmod(0o755)
        before = self.persistent_snapshot(env)
        for flags in (("--dry-run", "--pilot"), ("--yes", "--pilot")):
            with self.subTest(flags=flags):
                result = subprocess.run(
                    ["/bin/sh", str(checkout / "scripts/deploy-local.sh"), *flags],
                    env=env, cwd=checkout, capture_output=True, text=True, timeout=120)
                self.assertNotEqual(result.returncode, 0)
                text = result.stdout + result.stderr
                self.assertIn("project index", text)
                self.assertNotIn("Cannot verify workspace activity", text)
                self.assertFalse(sentinel.exists())
                self.assertEqual(self.persistent_snapshot(env), before)
                self.assertEqual(list(Path(env["TMPDIR"]).glob("renorm-local.*")), [])
                self.assertEqual(list(Path(env["TMPDIR"]).glob("renorm-install.*")), [])

    def test_delegated_upgrade_rejects_stale_active_before_recovery(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True):
            self.lifecycle_fixture(app)
            stale = managed.version_path(app, "0" * 64)
            with managed.using_root(app, stale), \
                    patch.object(managed, "recover", side_effect=AssertionError("recovery")), \
                    patch.object(managed, "stage", side_effect=AssertionError("staging")), \
                    patch.object(managed, "check_inactive", side_effect=AssertionError("activity")):
                with self.assertRaisesRegex(RuntimeError, "active|deployment record"):
                    managed.upgrade_artifact(app, self.checkout, self.managed_options())

    def test_legacy_target_deploy_upgrade_entry_is_rejected(self):
        env = self.isolated()
        active_archive = self.build_edited_artifact(
            "minimal-active", self.minimal_runtime_edits())
        candidate_archive = self.build_edited_artifact(
            "minimal-candidate",
            self.minimal_runtime_edits({
                "config/tmux.conf": (self.checkout / "config/tmux.conf").read_bytes()
                                    + b"\n# compatible candidate\n",
            }))
        self.install_minimal_deployment(env, active_archive)
        target_root = self.extract_artifact(candidate_archive, "legacy-target-")
        before = self.persistent_snapshot(env)
        result = subprocess.run(
            [sys.executable, "-B", str(target_root / "bin/renorm"),
             "manage", "deploy", "--upgrade", "--yes"],
            env=env, cwd=env["HOME"], capture_output=True, text=True, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--upgrade", result.stderr)
        self.assertEqual(self.persistent_snapshot(env), before)

    def test_checkout_migration_checks_target_formats_before_bootstrap(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True):
            self.checkout_fixture(app)
        sentinel = Path(env["HOME"]) / "checkout-target-ran"
        sentinel_code = (
            f"#!/usr/bin/env python3\nfrom pathlib import Path\n"
            f"Path({str(sentinel)!r}).touch()\n"
        )
        incompatible = self.build_edited_artifact(
            "checkout-incompatible",
            {
                "bin/renorm": sentinel_code,
                "bin/renorm_managed.py": self.replace_declaration(
                    "bin/renorm_managed.py", "INDEX_VERSION", 2),
            })
        before = self.persistent_snapshot(env)
        result = subprocess.run(
            ["/bin/sh", str(self.root / "install.sh"), "--archive", str(incompatible),
             "--dry-run"],
            env=env, cwd=env["HOME"], capture_output=True, text=True, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Project Index", result.stderr)
        self.assertFalse(sentinel.exists())
        self.assertEqual(self.persistent_snapshot(env), before)
        self.assertEqual(list(Path(env["TMPDIR"]).glob("renorm-install.*")), [])

        compatible = self.build_edited_artifact(
            "checkout-compatible",
            {"config/tmux.conf": (self.checkout / "config/tmux.conf").read_bytes()
                                 + b"\n# checkout compatible target\n"})
        before = self.persistent_snapshot(env)
        result = subprocess.run(
            ["/bin/sh", str(self.root / "install.sh"), "--archive", str(compatible),
             "--dry-run"],
            env=env, cwd=env["HOME"], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("renormterm-app/versions/", result.stdout)
        self.assertEqual(self.persistent_snapshot(env), before)
        self.assertEqual(list(Path(env["TMPDIR"]).glob("renorm-install.*")), [])

    def test_upgrade_verifies_source_matches_verified_artifact(self):
        env = self.isolated()
        active_archive = self.build_edited_artifact(
            "minimal-active", self.minimal_runtime_edits())
        candidate_archive = self.build_edited_artifact(
            "minimal-candidate",
            self.minimal_runtime_edits({
                "config/tmux.conf": (self.checkout / "config/tmux.conf").read_bytes()
                                    + b"\n# compatible candidate\n",
            }))
        app = self.install_minimal_deployment(env, active_archive)
        target_root = self.extract_artifact(candidate_archive, "source-target-")
        target_meta = self.artifact_metadata(candidate_archive)
        with patch.dict(os.environ, env, clear=True):
            managed.stage(app, target_root, target_meta, dry_run=False)
        active_root = Path(app.manifest()["root"])
        before = self.persistent_snapshot(env)
        with patch.dict(os.environ, env, clear=True), \
                managed.using_root(app, active_root):
            self.assertEqual(managed.upgrade_artifact(
                app, target_root, self.managed_options(dry_run=True)), 0)
            self.assertEqual(self.persistent_snapshot(env), before)
            catalog = target_root / "deps/catalog.json"
            catalog.write_text('{"tampered": true}\n')
            with patch.object(managed, "check_inactive",
                              side_effect=AssertionError("activity")), \
                    patch.object(managed, "migrate_config",
                                 side_effect=AssertionError("config")), \
                    patch.object(app, "dependency_plan",
                                 side_effect=AssertionError("runtime")):
                with self.assertRaisesRegex(RuntimeError, "verification"):
                    managed.upgrade_artifact(app, target_root,
                                             self.managed_options(dry_run=True))
            self.assertEqual(self.persistent_snapshot(env), before)

    def test_installed_upgrade_recovers_after_launcher_switch(self):
        env = self.isolated()
        original = self.build_edited_artifact("pending-old", self.minimal_runtime_edits())
        candidate = self.build_edited_artifact("pending-new", self.minimal_runtime_edits({
            "config/tmux.conf": "# pending upgrade\n"}))
        app = self.install_minimal_deployment(env, original)
        current = app.manifest()
        metadata = self.artifact_metadata(candidate)
        root = managed.stage(app, self.extract_artifact(candidate), metadata, dry_run=False)
        targets = app.paths(root)
        info = dict(current, root=str(root), artifact_id=metadata["artifact_id"],
                    links={str(path): str(dest) for path, dest in targets.items()})
        replace = app.replace_file

        def interrupt(path, data, mode):
            if path == app.MANIFEST:
                raise OSError("interrupted before commit")
            replace(path, data, mode)

        with patch.object(app, "replace_file", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "interrupted before commit"):
                managed.activate(app, current, targets, deployment.canonical(info),
                                 app.RollbackStack(), managed=True)
        self.assertEqual(app.ENTRY.resolve(), root / "bin/renorm")
        self.assertEqual(app.manifest(), current)
        journal = app.STATE / managed.JOURNAL
        saved = journal.read_bytes()
        journal.write_text(json.dumps(dict(json.loads(saved), old_manifest="0" * 64)))
        rejected = self.run_active_cli(env, "manage", "upgrade", "--archive", candidate, "--yes")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("active RenormTerm installation", rejected.stderr)
        self.assertEqual(app.manifest(), current)
        journal.write_bytes(saved)
        before = self.persistent_snapshot(env)
        dry = self.run_active_cli(env, "manage", "upgrade", "--archive", candidate, "--dry-run")
        self.assertNotEqual(dry.returncode, 0)
        self.assertEqual(self.persistent_snapshot(env), before)
        retry = self.run_active_cli(env, "manage", "upgrade", "--archive", candidate, "--yes")
        self.assertEqual(retry.returncode, 0, retry.stdout + retry.stderr)
        self.assertFalse(managed.pending(app))
        self.assertEqual(app.manifest()["root"], str(root))
        self.assertEqual({path: path.readlink() for path in targets}, targets)
        self.assertFalse(Path(current["root"]).exists())

    def test_expected_root_allows_pending_activation_recovery(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True), \
                patch.object(managed, "check_inactive"):
            self.lifecycle_fixture(app)
            current = app.manifest()
            target = self.altered_artifact("pending-recovery", "config/tmux.conf")
            metadata = deployment.artifact_metadata(
                deployment.read_json(target, deployment.ARTIFACT))
            root = managed.stage(app, target, metadata, dry_run=False)
            targets = app.paths(root)
            info = dict(current, root=str(root), artifact_id=metadata["artifact_id"],
                        links={str(path): str(dest) for path, dest in targets.items()})
            record = deployment.canonical(info)
            replace = app.replace_file

            def interrupt(path, data, mode):
                if path == app.MANIFEST:
                    raise OSError("manifest write interrupted")
                replace(path, data, mode)

            with patch.object(app, "replace_file", side_effect=interrupt):
                with self.assertRaisesRegex(OSError, "manifest write interrupted"):
                    managed.activate(app, current, targets, record,
                                     app.RollbackStack(), managed=True)
            self.assertTrue(managed.pending(app))
            active_root = Path(current["root"])
            with managed.using_root(app, active_root):
                with app.renorm_maintenance.locked(app, expected_root=active_root):
                    pass
            self.assertFalse(managed.pending(app))
            self.assertEqual(app.manifest(), current)
            self.assertEqual({path: str(path.readlink()) for path in targets},
                             {path: str(dest) for path, dest in
                              app.paths(active_root).items()})

    @unittest.skipIf(os.getuid() == 0, "bootstrap requires a non-root account")
    def test_upgrade_version_downgrade_noop_and_v010_rejection(self):
        env = self.isolated()
        active_archive = self.build_official_edited(
            "version-active", self.minimal_runtime_edits(), version="0.1.0")
        active_meta = self.artifact_metadata(active_archive)
        self.install_minimal_deployment(env, active_archive)
        self.assertEqual(self.manifest_record(env)["artifact_id"], active_meta["artifact_id"])
        candidate_archive = self.build_edited_artifact(
            "version-switch-candidate",
            self.minimal_runtime_edits({
                "config/tmux.conf": (self.checkout / "config/tmux.conf").read_bytes()
                                    + b"\n# version switch candidate\n",
            }))
        candidate_meta = self.artifact_metadata(candidate_archive)
        upgraded = self.run_active_cli(env, "manage", "upgrade", "--archive",
                                       str(candidate_archive), "--yes")
        self.assertEqual(upgraded.returncode, 0, upgraded.stdout + upgraded.stderr)
        self.assertEqual(self.manifest_record(env)["artifact_id"],
                         candidate_meta["artifact_id"])
        versions = Path(env["XDG_DATA_HOME"]) / "renormterm-app/versions"
        self.assertEqual({path.name for path in versions.iterdir()},
                         {candidate_meta["artifact_id"]})

        user_bin = Path(env["HOME"]) / "mock-bin"
        user_bin.mkdir()
        mock = user_bin / "curl"
        mock.write_text("""#!/bin/sh
while [ "$#" -gt 1 ]; do
    if [ "$1" = -o ]; then output=$2; shift; fi
    shift
done
case "$1" in
    */releases/latest) printf '%s' "https://github.com/xuxing-ppp/RenormTerm/releases/tag/v0.1.0" ;;
    */v0.1.0/renormterm-0.1.0.tar.gz) cp "$MOCK_ARCHIVE" "$output" ;;
    */v0.1.0/renormterm-0.1.0.tar.gz.sha256) cp "$MOCK_ARCHIVE.sha256" "$output" ;;
    *) exit 22 ;;
esac
""")
        mock.chmod(0o700)
        env["PATH"] = str(user_bin) + ":" + env["PATH"]
        env["MOCK_ARCHIVE"] = str(active_archive)
        before = self.persistent_snapshot(env)
        dry = self.run_active_cli(env, "manage", "upgrade", "--version", "0.1.0", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("Upgrade application:", dry.stdout)
        self.assertEqual(self.persistent_snapshot(env), before)

        downgraded = self.run_active_cli(env, "manage", "upgrade", "--version", "0.1.0",
                                         "--yes")
        self.assertEqual(downgraded.returncode, 0,
                         downgraded.stdout + downgraded.stderr)
        record = self.manifest_record(env)
        self.assertEqual(record["artifact_id"], active_meta["artifact_id"])
        self.assertEqual({path.name for path in versions.iterdir()},
                         {active_meta["artifact_id"]})
        noop_before = self.persistent_snapshot(env)
        noop = self.run_active_cli(env, "manage", "upgrade", "--version", "0.1.0",
                                   "--yes")
        self.assertEqual(noop.returncode, 0, noop.stdout + noop.stderr)
        self.assertIn("Already active", noop.stdout)
        self.assertEqual(self.persistent_snapshot(env), noop_before)

        legacy_target = self.build_edited_artifact(
            "legacy-v010-target",
            self.minimal_runtime_edits({
                "bin/renorm_managed.py": self.replace_declaration(
                    "bin/renorm_managed.py", "INDEX_VERSION", None),
                "bin/renorm_config.py": self.replace_declaration(
                    "bin/renorm_config.py", "CONFIG_VERSION", None),
                "bin/renorm_deps.py": self.replace_declaration(
                    "bin/renorm_deps.py", "DEPENDENCY_SCHEMA_VERSION", None),
            }))
        blocked = self.run_active_cli(env, "manage", "upgrade", "--archive",
                                      str(legacy_target), "--yes")
        self.assertNotEqual(blocked.returncode, 0)
        text = blocked.stdout + blocked.stderr
        self.assertIn("project index", text)
        self.assertEqual(self.persistent_snapshot(env), noop_before)

    def test_uninstall_cli_confirmation_keep_config_and_shell_hooks(self):
        env = self.isolated()
        archive = self.build_edited_artifact(
            "uninstall-cli", self.minimal_runtime_edits())
        app = self.install_minimal_deployment(env, archive)
        config_dir = Path(env["XDG_CONFIG_HOME"]) / "renormterm"
        config_path = config_dir / "config.json"
        settings = config_dir / "settings.json"
        local = config_dir / "local.lua"
        settings.write_text('{"version": 1, "menu_theme": "light"}\n')
        local.write_text("-- keep this customization\n")
        lock = config_dir / "settings.lock"
        lock.write_text("")
        bashrc = Path(env["HOME"]) / ".bashrc"
        bashrc.write_bytes(b"export USER_SETTING=1\n" + app.LEGACY_BASH_HOOK + b"# tail\n")
        zshrc = Path(env["HOME"]) / ".zshrc"
        zshrc.write_bytes(b"# manual\n" + app.ZSH_HOOK)
        manifest_path = Path(env["XDG_STATE_HOME"]) / "renormterm/deployment.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["bash_hook"] = {"path": str(bashrc.resolve()),
                                 "separator": False, "created": False}
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
        project = Path(env["HOME"]) / "project/file.txt"
        project.parent.mkdir()
        project.write_text("project")
        shared = Path(env["HOME"]) / "shared/tool"
        shared.parent.mkdir()
        shared.write_text("shared")
        before = self.persistent_snapshot(env)

        overlap = dict(env, XDG_CACHE_HOME=env["XDG_CONFIG_HOME"])
        for flags in (("--dry-run",), ("--yes",), ("--keep-config", "--yes")):
            blocked = self.run_active_cli(overlap, "manage", "uninstall", *flags)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn("overlap", blocked.stderr)
            self.assertEqual(self.persistent_snapshot(env), before)
            self.assertTrue(app.ENTRY.is_symlink())

        dry = self.run_active_cli(env, "manage", "uninstall", "--dry-run",
                                  "--keep-config")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("--keep-config", dry.stdout)
        self.assertEqual(self.persistent_snapshot(env), before)
        denied = self.run_active_cli(env, "manage", "uninstall", "--keep-config")
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("Use --yes", denied.stderr)
        self.assertEqual(self.persistent_snapshot(env), before)

        removed = self.run_active_cli(env, "manage", "uninstall",
                                      "--keep-config", "--yes")
        self.assertEqual(removed.returncode, 0, removed.stdout + removed.stderr)
        self.assertFalse(manifest_path.exists())
        self.assertFalse((Path(env["HOME"]) / ".local/bin/renorm").is_symlink())
        self.assertTrue(config_path.is_file())
        self.assertTrue(settings.is_file())
        self.assertEqual(settings.read_text(),
                         '{"version": 1, "menu_theme": "light"}\n')
        self.assertEqual(local.read_text(), "-- keep this customization\n")
        self.assertFalse(lock.exists())
        self.assertFalse((config_dir / "nvim").is_symlink())
        self.assertEqual(bashrc.read_bytes(), b"export USER_SETTING=1\n# tail\n")
        self.assertEqual(zshrc.read_bytes(), b"# manual\n" + app.ZSH_HOOK)
        self.assertFalse((Path(env["XDG_DATA_HOME"]) / "renormterm/runtime").exists())
        self.assertFalse((Path(env["XDG_DATA_HOME"]) / "renormterm-app").exists())
        self.assertEqual(project.read_text(), "project")
        self.assertEqual(shared.read_text(), "shared")

        # Default uninstall removes user configuration too.
        self.install_minimal_deployment(env, archive)
        settings.write_text('{"version": 1}\n')
        local.write_text("-- remove this too\n")
        removed = self.run_active_cli(env, "manage", "uninstall", "--yes")
        self.assertEqual(removed.returncode, 0, removed.stdout + removed.stderr)
        self.assertFalse(manifest_path.exists())
        self.assertFalse((config_dir / "config.json").exists())
        self.assertFalse(settings.exists())
        self.assertFalse(local.exists())
        self.assertEqual(project.read_text(), "project")
        self.assertEqual(shared.read_text(), "shared")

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
            ["/bin/sh", checkout / "scripts/deploy-local.sh", "--dry-run", "--pilot"],
            env=env, cwd=checkout, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("renormterm-app/versions/", result.stdout)
        self.assertFalse((Path(env["XDG_DATA_HOME"]) / "renormterm-app").exists())
        self.assertEqual(list(Path(env["TMPDIR"]).glob("renorm-local.*")), [])

    def test_local_deploy_selects_first_migration_and_active_upgrade_entry(self):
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
        env.update(DEPLOY_LOG=str(Path(env["TMPDIR"]) / "install-args"),
                   ACTIVE_LOG=str(Path(env["TMPDIR"]) / "active-args"),
                   DEPLOY_ARCHIVE=str(Path(env["TMPDIR"]) / "artifact.tar.gz"))
        script = checkout / "scripts/deploy-local.sh"
        state = Path(env["XDG_STATE_HOME"]) / "renormterm/deployment.json"
        entry = Path(env["HOME"]) / ".local/bin/renorm"
        entry.parent.mkdir(parents=True)
        probe = checkout / "bin/renorm"
        probe.write_text("""import os, shutil, sys
args = sys.argv[1:]
archive = args[args.index("--archive") + 1]
shutil.copyfile(archive, os.environ["DEPLOY_ARCHIVE"])
open(os.environ["ACTIVE_LOG"], "w").write("\\n".join(args))
""")
        probe.chmod(0o755)
        install_log = Path(env["DEPLOY_LOG"])
        active_log = Path(env["ACTIVE_LOG"])
        copied = Path(env["DEPLOY_ARCHIVE"])

        def run(*args, expect=0):
            install_log.unlink(missing_ok=True)
            active_log.unlink(missing_ok=True)
            copied.unlink(missing_ok=True)
            result = subprocess.run(
                ["/bin/sh", script, *args], env=env, cwd=checkout,
                capture_output=True, text=True, timeout=90,
            )
            self.assertEqual(result.returncode, expect, result.stdout + result.stderr)
            self.assertEqual(list(Path(env["TMPDIR"]).glob("renorm-local.*")), [])
            return (install_log.read_text().splitlines() if install_log.exists() else None,
                    active_log.read_text().splitlines() if active_log.exists() else None,
                    result)

        # No deployment: the checked-out installer remains the first-install entry.
        installed, active, _ = run("--dry-run", "--pilot")
        self.assertIsNone(active)
        self.assertEqual(installed[:3], ["--archive", installed[1], "--dry-run"])
        built = Path(installed[1])
        self.assertFalse(built.exists())
        self.assertNotIn("--upgrade", installed)
        self.assertTrue(copied.is_file())
        with tarfile.open(copied) as tar:
            metadata = json.load(tar.extractfile("renormterm/artifact.json"))
            self.assertTrue(metadata["dirty"])
            self.assertIn("# local deploy",
                          tar.extractfile("renormterm/config/tmux.conf").read().decode())
        app = self.load_app(env)
        same = managed.stage(app, self.extract_artifact(copied), metadata, dry_run=False)
        other = self.build_edited_artifact("other-entry", {"bin/renorm": probe.read_bytes()})
        different = managed.stage(app, self.extract_artifact(other),
                                  self.artifact_metadata(other), dry_run=False)
        self.assertNotEqual(same, different)

        def register(path, version):
            path.write_text(json.dumps({"application_owner": "renormterm",
                                        "root": str(version), "artifact_id": version.name}))
            path.chmod(0o600)
            entry.unlink(missing_ok=True)
            entry.symlink_to(version / "bin/renorm")

        # Existing managed deployments always use the active Application's
        # formal upgrade entry: no checkout delegation and no identity branch.
        state.parent.mkdir(parents=True)
        for version, extra in (
            (same, ("--dry-run", "--pilot")),
            (different, ("--dry-run", "--pilot")),
            (different, ("--yes", "--pilot")),
            (different, ("--yes", "--non-interactive", "--pilot",
                        "--dependency-mode", "private", "--archives", "/private/archives",
                        "--dry-run")),
        ):
            with self.subTest(version=version, extra=extra):
                register(state, version)
                installed, active, _ = run(*extra)
                self.assertIsNone(installed)
                self.assertEqual(active[:4], ["manage", "upgrade", "--archive", active[3]])
                self.assertNotIn("--upgrade", active)
                self.assertNotIn("--pilot", active)
                self.assertNotIn("--dependency-mode", active)
                self.assertTrue(copied.is_file())
                if "--yes" in extra or "--non-interactive" in extra:
                    self.assertIn("--yes", active)
                if "--non-interactive" in extra:
                    self.assertNotIn("--non-interactive", active)
                if "--archives" in extra:
                    self.assertEqual(active[active.index("--archives") + 1], "/private/archives")
                if "--dry-run" in extra:
                    self.assertIn("--dry-run", active)

        # Installer-only provisioning overrides remain rejected for a managed
        # change, as before; invalid compatibility values also fail clearly.
        register(state, different)
        for extra in (("--preset", "minimal"), ("--feature", "git=on"),
                      ("--language", "python=lsp=on"), ("--dep", "typst=private"),
                      ("--component", "python:lsp=on"), ("--dependency-mode", "invalid")):
            with self.subTest(rejected=extra):
                installed, active, result = run(*extra, expect=2)
                self.assertIsNone(installed)
                self.assertIsNone(active)
                self.assertIn("deploy-local:", result.stderr)

        # A registered checkout still uses the existing migration bootstrap.
        state.write_text(json.dumps({"root": str(checkout.resolve())}))
        state.chmod(0o600)
        installed, active, _ = run("--dry-run", "--pilot")
        self.assertIsNone(active)
        self.assertEqual(installed[:2], ["--archive", installed[1]])
        self.assertNotIn("--upgrade", installed)

        original = Path(env["TMPDIR"]) / "original-state/renormterm"
        original.mkdir(parents=True)
        register(original / "deployment.json", same)
        env["RENORM_ORIGINAL_XDG_STATE_HOME"] = str(original.parent)
        env["XDG_STATE_HOME"] = str(Path(env["TMPDIR"]) / "unused-state")
        installed, active, _ = run("--dry-run", "--pilot")
        self.assertIsNone(installed)
        self.assertEqual(active[:3], ["manage", "upgrade", "--archive"])
        register(original / "deployment.json", different)
        installed, active, _ = run("--dry-run", "--pilot")
        self.assertIsNone(installed)
        self.assertEqual(active[:3], ["manage", "upgrade", "--archive"])

        runtime_input = checkout / "config/nvim/lazy-lock.json"
        original_lock = runtime_input.read_bytes()
        try:
            runtime_input.write_bytes(original_lock + b"\n")
            installed, active, _ = run("--dry-run")
            self.assertIsNone(installed)
            self.assertEqual(active[:3], ["manage", "upgrade", "--archive"])
            with tarfile.open(copied) as tar:
                self.assertIn("renormterm/config/nvim/lazy-lock.json", tar.getnames())
                self.assertEqual(tar.extractfile(
                    "renormterm/config/nvim/lazy-lock.json").read(),
                    original_lock + b"\n")
        finally:
            runtime_input.write_bytes(original_lock)

        # Neither an unrelated executable nor a different owned version may
        # intercept the archive, even when only requesting a preview.
        for replacement in (probe, same / "bin/renorm"):
            entry.unlink()
            entry.symlink_to(replacement)
            installed, active, _ = run("--dry-run", expect=1)
            self.assertIsNone(installed)
            self.assertIsNone(active)
        register(original / "deployment.json", different)
        (different / "bin/renorm").write_text(probe.read_text() + "\n# replaced\n")
        installed, active, _ = run("--dry-run", expect=1)
        self.assertIsNone(installed)
        self.assertIsNone(active)

    def test_bash_sessions_and_shell_command_leave_the_application_artifact_unchanged(self):
        env = self.isolated()
        root = self.altered_artifact("stable-shell-history", "config/tmux.conf")
        metadata = deployment.artifact_metadata(deployment.read_json(root, deployment.ARTIFACT))
        home = Path(env["HOME"])
        run_env = {key: value for key, value in os.environ.items()
                   if key not in ("HISTFILE", "ZDOTDIR")}
        run_env.update(env)
        run_env.update(SHELL="/bin/bash", PATH=os.environ["PATH"])
        with patch.dict(os.environ, {"HOME": str(home)}, clear=False):
            os.environ.pop("HISTFILE", None)
            argv, extra = manage.shell_command(root, "zsh")
            self.assertEqual(extra["HISTFILE"], str(home / ".zsh_history"))
            self.assertEqual(extra["RENORM_ZSH_HISTORY"], str(home / ".zsh_history"))
            custom = str(home / "custom-zsh-history")
            with patch.dict(os.environ, {"HISTFILE": custom}):
                command = manage.shell_command(root, "zsh")[1]
            self.assertEqual(command["HISTFILE"], custom)
            self.assertEqual(command["RENORM_ZSH_HISTORY"], custom)

            bash_argv, bash_extra = manage.shell_command(root, "bash")
            self.assertEqual(bash_extra, {})
            code, output = run_in_pty(
                bash_argv, dict(run_env, SHELL="/bin/bash", RENORM_ROOT=str(root)), home,
                "printf '%s\\n' bash-session-ok >/dev/null\nexit 0\n")
            self.assertEqual(code, 0, output.decode(errors="replace"))
            self.assertNotIn(b"command not found", output)
            self.assertFalse(managed.verify_version_contents(root, metadata))

    @unittest.skipUnless(shutil.which("zsh"), "zsh is required for interactive history checks")
    def test_zsh_sessions_leave_the_application_artifact_unchanged(self):
        env = self.isolated()
        root = self.altered_artifact("stable-zsh-history", "config/tmux.conf")
        metadata = deployment.artifact_metadata(deployment.read_json(root, deployment.ARTIFACT))
        home = Path(env["HOME"])
        run_env = {key: value for key, value in os.environ.items()
                   if key not in ("HISTFILE", "ZDOTDIR")}
        run_env.update(env)
        run_env.update(SHELL="/bin/zsh", PATH=os.environ["PATH"])
        with patch.dict(os.environ, {"HOME": str(home)}, clear=False):
            os.environ.pop("HISTFILE", None)
            argv, extra = manage.shell_command(root, "zsh")
            zsh_env = dict(run_env, RENORM_ROOT=str(root), HISTSIZE="100",
                           SAVEHIST="100", **extra)
            code, output = run_in_pty(
                argv, zsh_env, home, "print -r -- history-survives-upgrade\nfalse\nexit 0\n")
            self.assertEqual(code, 0, output.decode(errors="replace"))
            history = (home / ".zsh_history").read_bytes()
            self.assertIn(b"history-survives-upgrade", history)
            self.assertFalse((root / managed.LEGACY_ZSH_HISTORY).exists())
            self.assertFalse(managed.verify_version_contents(root, metadata))
            custom = str(home / "custom-zsh-history")
            with patch.dict(os.environ, {"HISTFILE": custom}):
                command = manage.shell_command(root, "zsh")[1]
            code, output = run_in_pty(
                argv, dict(zsh_env, **command), home,
                "print -r -- custom-history-works\nexit 0\n")
            self.assertEqual(code, 0, output.decode(errors="replace"))
            self.assertIn(b"custom-history-works", (home / "custom-zsh-history").read_bytes())

    def test_legacy_runtime_state_is_discarded_across_upgrades_without_touching_user_history(self):
        env = self.isolated()
        original = (self.checkout / "config/tmux.conf").read_bytes()
        archives = [self.build_edited_artifact(
            f"settle-{label}", {"config/tmux.conf": original + f"\n# {label}\n".encode()})
            for label in ("first", "second", "third")]
        artifacts = [self.extract_artifact(archive, f"settle-target-{index}-")
                     for index, archive in enumerate(archives)]
        app = self.install_minimal_deployment(env, archives[0])
        ids = [deployment.artifact_metadata(deployment.read_json(path, deployment.ARTIFACT))["artifact_id"]
               for path in artifacts]
        versions = managed.store(app) / "versions"
        stable_history = app.HOME / ".zsh_history"
        stable_history.write_bytes(b"normal user history stays untouched\n")
        backup_state = app.HOME / ".local/share/renormterm-history"
        histories = {
            ids[0]: b": 1797500000:0;first session command\n",
            ids[1]: b": 1797500001:0;second session command\nmore history\n",
        }
        with patch.dict(os.environ, env, clear=True), patch.object(
            managed, "check_inactive"
        ), patch.object(app, "runtime_repairs", return_value={}), patch.object(
            managed, "runtime_compatible", return_value=True
        ):
            for index, target in enumerate(artifacts[1:]):
                previous = managed.version_path(app, ids[index])
                self.assertTrue(previous.is_dir())
                (previous / managed.DS_STORE).write_bytes(b"finder metadata")
                (previous / "config" / managed.DS_STORE).write_bytes(b"more metadata")
                (versions / managed.DS_STORE).write_bytes(b"versions metadata")
                history = previous / managed.LEGACY_ZSH_HISTORY
                history.parent.mkdir(parents=True, exist_ok=True)
                history.write_bytes(histories[ids[index]])
                history.chmod(0o600)
                metadata = deployment.artifact_metadata(deployment.read_json(previous, deployment.ARTIFACT))
                # Source/staging verification remains strict; cleanup is the
                # only operation that tolerates these known runtime files.
                with self.assertRaisesRegex(RuntimeError, "Unrecognized files"):
                    managed.verify_version_contents(previous, metadata)
                with managed.using_root(app, Path(app.manifest()["root"])):
                    managed.upgrade_artifact(app, target, self.managed_options())
                self.assertTrue(Path(app.manifest()["root"]).is_dir())
                self.assertEqual(app.manifest()["artifact_id"], ids[index + 1])
                self.assertFalse(previous.exists())
                self.assertFalse(history.exists())
                self.assertFalse(backup_state.exists())
                self.assertEqual({path.name for path in versions.iterdir() if path.is_dir()},
                                 {ids[index + 1]})
                self.assertFalse(managed.pending(app))
                self.assertFalse((app.STATE / "clean-journal.json").exists())
                self.assertEqual(list(versions.glob(".renorm-clean-*")), [])
                self.assertEqual(stable_history.read_bytes(), b"normal user history stays untouched\n")
        self.assertEqual(stable_history.read_bytes(), b"normal user history stays untouched\n")
        self.assertFalse(backup_state.exists())

    def test_ordinary_startup_does_not_run_application_cleanup(self):
        env = self.isolated()
        current_archive = self.build_edited_artifact(
            "startup-current", self.minimal_runtime_edits({
                "config/tmux.conf": (self.checkout / "config/tmux.conf").read_bytes()
                                    + b"\n# current\n"}))
        stale_archive = self.build_edited_artifact(
            "startup-stale", self.minimal_runtime_edits({
                "config/tmux.conf": (self.checkout / "config/tmux.conf").read_bytes()
                                    + b"\n# stale\n"}))
        app = self.install_minimal_deployment(env, current_archive)
        current_id = app.manifest()["artifact_id"]
        stale_root = self.extract_artifact(stale_archive, "startup-stale-target-")
        metadata = deployment.artifact_metadata(
            deployment.read_json(stale_root, deployment.ARTIFACT))
        stale_id = metadata["artifact_id"]
        self.assertNotEqual(current_id, stale_id)
        with patch.dict(os.environ, env, clear=True):
            stale = managed.stage(app, stale_root, metadata, dry_run=False)
        history = stale / managed.LEGACY_ZSH_HISTORY
        history.parent.mkdir(parents=True, exist_ok=True)
        history.write_bytes(b"history removed only by maintenance cleanup\n")
        history.chmod(0o600)
        (stale / managed.DS_STORE).write_bytes(b"finder metadata")
        stable_history = app.HOME / ".zsh_history"
        stable_history.write_bytes(b"normal user history stays untouched\n")
        backup_state = app.HOME / ".local/share/renormterm-history"
        before = self.persistent_snapshot(env)

        # Ordinary startup must neither clean nor inspect obsolete versions.
        result = self.run_active_cli(env, "--version")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("RenormTerm development", result.stdout)
        self.assertEqual(self.persistent_snapshot(env), before)
        self.assertTrue(stale.is_dir())
        self.assertTrue(history.is_file())
        self.assertFalse(backup_state.exists())
        self.assertEqual(stable_history.read_bytes(), b"normal user history stays untouched\n")

        steady = self.load_app(env, root=Path(app.manifest()["root"]), name="ordinary_startup_fixture")
        with patch.dict(os.environ, env, clear=True), \
                patch.object(sys, "argv", ["renorm", "--version"]), \
                patch.object(managed, "application_cleanup_report", side_effect=AssertionError("cleanup scanned")), \
                patch.object(maintenance, "reconcile_applications", side_effect=AssertionError("cleanup ran")), \
                patch.object(maintenance, "locked", side_effect=AssertionError("maintenance lock acquired")), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(steady.main(), 0)

        # Taking the lock alone must preserve the reviewed selection.
        with patch.dict(os.environ, env, clear=True), \
                maintenance.locked(steady, expected_root=Path(app.manifest()["root"])):
            self.assertTrue(stale.exists())
        args = ("manage", "clean", "--select", str(stale))
        preview = self.run_active_cli(env, *args, "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn(str(stale), preview.stdout)
        self.assertTrue(stale.exists())
        result = self.run_active_cli(env, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stale.exists())
        self.assertFalse(history.exists())
        self.assertFalse(backup_state.exists())
        self.assertEqual(stable_history.read_bytes(), b"normal user history stays untouched\n")
        self.assertEqual({path.name for path in managed.store(app).joinpath("versions").iterdir()
                          if path.is_dir()}, {current_id})
        self.assertFalse(managed.pending(app))
        self.assertFalse((app.STATE / "clean-journal.json").exists())

    def test_fresh_install_reclaims_uninstalled_version_with_embedded_history(self):
        env = self.isolated()
        app = self.load_app(env)
        stale = managed.stage(app, self.root, self.artifact_metadata(self.archive), dry_run=False)
        (stale / managed.LEGACY_ZSH_HISTORY).write_text("obsolete history")
        (stale / managed.DS_STORE).write_bytes(b"finder")
        archive = self.build_edited_artifact("fresh-install", self.minimal_runtime_edits())
        installed = self.install_minimal_deployment(env, archive)
        self.assertTrue(Path(installed.manifest()["root"]).is_dir())
        self.assertFalse(stale.exists())

    def test_reviewed_clean_preserves_unselected_versions_and_rechecks_ownership(self):
        env = self.isolated()
        app = self.install_minimal_deployment(env, self.archive)
        active = self.load_app(env, root=app.manifest()["root"], name="clean_fixture")
        manager = active.renorm_manager
        versions = []
        for label in ("selected", "unselected"):
            archive = self.build_edited_artifact(label, {"config/tmux.conf": "# " + label})
            versions.append(managed.stage(active, self.extract_artifact(archive),
                                          self.artifact_metadata(archive), dry_run=False))
        selected, other = versions
        with patch.dict(os.environ, env, clear=True):
            request = {"kind": "clean", "paths": [str(selected)]}
            plan = manager.build_operation_plan(active, request)
            manager.apply_request(active, {"request": request, "expect": manager.plan_digest(plan)})
            self.assertFalse(selected.exists())
            self.assertTrue(other.exists())
            self.assertIn(other, managed.cleanup_candidates(active))
            (other / deployment.OWNER).unlink()
            notes = other / "notes.txt"
            notes.write_text("preserve")
            with self.assertRaisesRegex(RuntimeError, "changed before removal"):
                maintenance._quarantine(active, [other])
            self.assertEqual(notes.read_text(), "preserve")
            self.assertFalse((active.STATE / "clean-journal.json").exists())

    def test_unsafe_old_versions_are_reported_and_reclaimed_after_review(self):
        env = self.isolated()
        original_source = (self.checkout / "config/tmux.conf").read_bytes()
        first_archive = self.build_edited_artifact(
            "unsafe-old", {"config/tmux.conf": original_source + b"\n# old\n"})
        second_archive = self.build_edited_artifact(
            "unsafe-new", {"config/tmux.conf": original_source + b"\n# new\n"})
        first = self.extract_artifact(first_archive, "unsafe-old-target-")
        second = self.extract_artifact(second_archive, "unsafe-new-target-")
        app = self.install_minimal_deployment(env, first_archive)
        first_id = app.manifest()["artifact_id"]
        second_id = deployment.artifact_metadata(
            deployment.read_json(second, deployment.ARTIFACT))["artifact_id"]
        root = managed.version_path(app, first_id)
        original = (root / "config/tmux.conf").read_bytes()
        owner = (root / deployment.OWNER).read_bytes()
        unknown = root / "config/user-notes.txt"
        (root / managed.DS_STORE).write_bytes(b"finder")
        history = root / managed.LEGACY_ZSH_HISTORY
        history.parent.mkdir(parents=True, exist_ok=True)
        history.write_bytes(b"discardable old shell history\n")
        history.chmod(0o600)
        backup_state = app.HOME / ".local/share/renormterm-history"

        def active_report():
            return next(entry for entry in managed.application_cleanup_report(
                app, include_active=True) if entry["path"] == root)

        with patch.dict(os.environ, env, clear=True), patch.object(
            managed, "check_inactive"
        ), patch.object(app, "runtime_repairs", return_value={}), patch.object(
            managed, "runtime_compatible", return_value=True
        ):
            unknown.write_text("do not delete user notes\n")
            entry = active_report()
            self.assertFalse(entry["deletable"])
            self.assertIn("Unrecognized files", entry["reason"])
            with redirect_stderr(io.StringIO()) as errors:
                with managed.using_root(app, root):
                    managed.upgrade_artifact(app, second, self.managed_options())
            self.assertIn("Keep", errors.getvalue())
            self.assertIn("Unrecognized files", errors.getvalue())
            self.assertTrue(root.is_dir())
            self.assertTrue(unknown.is_file())
            self.assertTrue(history.is_file())
            self.assertFalse(backup_state.exists())
            plan = maintenance.plan_clean(app)
            item = next(item for item in plan["items"] if item["path"] == str(root))
            self.assertEqual(item["category"], "application")
            self.assertIn("Unrecognized files", item["blocked"])
            self.assertEqual(item["description"], item["blocked"])
            self.assertNotIn(str(root), plan["default_selection"])
            with redirect_stdout(io.StringIO()) as preview:
                maintenance.clean(app, True)
            self.assertIn(str(root), preview.getvalue())
            self.assertIn("Unrecognized files", preview.getvalue())
            self.assertNotIn("Live components block private and Mason removal",
                             preview.getvalue())
            self.assertTrue(root.is_dir())
            with self.assertRaisesRegex(RuntimeError, "Cannot clean"):
                maintenance.select_clean(plan, [str(root)])

            unknown.unlink()
            (root / "config/tmux.conf").write_bytes(original + b"# tampered\n")
            entry = active_report()
            self.assertFalse(entry["deletable"])
            self.assertIn("failed verification: config/tmux.conf", entry["reason"])
            (root / "config/tmux.conf").write_bytes(original)

            outside = Path(env["HOME"]) / "outside-user-file"
            outside.write_text("protected\n")
            (root / "config/external-link").symlink_to(outside)
            entry = active_report()
            self.assertFalse(entry["deletable"])
            self.assertIn("symlink", entry["reason"])
            (root / "config/external-link").unlink()
            self.assertEqual(outside.read_text(), "protected\n")

            (root / deployment.OWNER).write_text(json.dumps({
                "owner": "renormterm", "artifact_id": "0" * 64}))
            entry = active_report()
            self.assertFalse(entry["deletable"])
            self.assertIn("ownership", entry["reason"])
            (root / deployment.OWNER).write_bytes(owner)
            self.assertTrue(active_report()["deletable"])

            # Same-artifact repeat deployment has no activation transaction,
            # but the verified repeat still settles the now-safe old version.
            with managed.using_root(app, managed.version_path(app, second_id)):
                managed.upgrade_artifact(app, second, self.managed_options())
            self.assertFalse(root.exists())
            self.assertFalse(backup_state.exists())
            self.assertEqual({path.name for path in managed.store(app).joinpath("versions").iterdir()
                              if path.is_dir()}, {second_id})
            self.assertFalse(maintenance.plan_clean(app)["items"])

    def test_uninstall_discards_legacy_history_and_reports_unsafe_application(self):
        env = self.isolated()
        archive = self.build_edited_artifact(
            "uninstall-runtime-state", self.minimal_runtime_edits({
                "config/tmux.conf": (self.checkout / "config/tmux.conf").read_bytes()
                                    + b"\n# uninstall runtime state\n"}))
        app = self.install_minimal_deployment(env, archive)
        identity = app.manifest()["artifact_id"]
        root = managed.version_path(app, identity)
        history = root / managed.LEGACY_ZSH_HISTORY
        history.parent.mkdir(parents=True, exist_ok=True)
        history.write_bytes(b"discarded history before uninstall\n")
        (root / managed.DS_STORE).write_bytes(b"finder")
        (managed.store(app) / managed.DS_STORE).write_bytes(b"finder root")
        (managed.store(app) / "versions" / managed.DS_STORE).write_bytes(b"finder versions")
        stable_history = app.HOME / ".zsh_history"
        stable_history.write_bytes(b"normal user history survives uninstall\n")
        backup_state = app.HOME / ".local/share/renormterm-history"
        with patch.dict(os.environ, env, clear=True), patch.object(
            app.renorm_maintenance, "_uninstall_blockers", return_value=[]
        ):
            with managed.using_root(app, root):
                plan = app.renorm_maintenance.plan_uninstall(app, keep_config=True)
                item = next(item for item in plan["items"] if item["category"] == "application")
                self.assertEqual(item["path"], str(root))
                self.assertIsNone(item["blocked"])
                with redirect_stdout(io.StringIO()):
                    app.renorm_maintenance.apply_uninstall(app, plan)
            self.assertFalse(root.exists())
            self.assertFalse(managed.store(app).exists())
            self.assertFalse(backup_state.exists())
            self.assertEqual(stable_history.read_bytes(), b"normal user history survives uninstall\n")
            self.assertFalse(managed.pending(app))

        env = self.isolated()
        app = self.install_minimal_deployment(env, archive)
        identity = app.manifest()["artifact_id"]
        root = managed.version_path(app, identity)
        history = root / managed.LEGACY_ZSH_HISTORY
        history.parent.mkdir(parents=True, exist_ok=True)
        history.write_bytes(b"discarded with blocked artifact\n")
        unknown = root / "config/user-notes.txt"
        unknown.write_text("private notes\n")
        backup_state = app.HOME / ".local/share/renormterm-history"
        with patch.dict(os.environ, env, clear=True), patch.object(
            app.renorm_maintenance, "_uninstall_blockers", return_value=[]
        ):
            with managed.using_root(app, root):
                plan = app.renorm_maintenance.plan_uninstall(app, keep_config=True)
                item = next(item for item in plan["items"] if item["category"] == "application")
                self.assertIn("Unrecognized files", item["blocked"])
                with redirect_stdout(io.StringIO()) as review:
                    app.renorm_maintenance.print_uninstall(plan)
                with redirect_stdout(io.StringIO()) as output:
                    app.renorm_maintenance.apply_uninstall(app, plan)
            self.assertIn(f"Retain application {root}", review.getvalue())
            self.assertIn("Unrecognized files", review.getvalue())
            self.assertIn(f"Retained {root}: Unrecognized files", output.getvalue())
            self.assertFalse(app.MANIFEST.exists())
            self.assertFalse(app.ENTRY.is_symlink())
            self.assertTrue(root.is_dir())
            self.assertEqual(unknown.read_text(), "private notes\n")
            self.assertEqual(history.read_bytes(), b"discarded with blocked artifact\n")
            self.assertFalse(backup_state.exists())


if __name__ == "__main__":
    unittest.main()
