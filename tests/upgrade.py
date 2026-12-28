#!/usr/bin/env python3
"""Application upgrade planning, Catalog reconciliation and durable rollback."""

from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import renorm_config
import renorm_deployment as deployment
import renorm_deps
import renorm_install as installer
import renorm_maintenance as maintenance
import renorm_managed as managed
import renorm_private
import renorm_upgrade_v1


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


def write_tool(path, version="tool 1.0"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{version}'\n")
    path.chmod(0o755)
    return path


def copier(source, target):
    shutil.copytree(source, target, symlinks=True, dirs_exist_ok=True)


ARTIFACT_SOURCES = {
    "bin/renorm": "executable",
    "bin/renorm_managed.py": "file",
    "bin/renorm_install.py": "file",
    "bin/renorm_upgrade_v1.py": "file",
    "bin/renorm_config.py": "file",
    "bin/renorm_deps.py": "file",
    "bin/renorm_private.py": "file",
    "deps/apt.txt": "file",
    "deps/catalog.json": "file",
    "deps/compatibility.json": "file",
    "deps/tools.json": "file",
    "deps/mason.txt": "file",
    "deps/mason-optional.txt": "file",
    "config/nvim/lazy-lock.json": "file",
    "config/nvim/lua/renorm/bootstrap.lua": "file",
    "release.txt": "data",
}


def artifact_files(overrides=None, extra=None):
    overrides = dict(overrides or {})
    files = {}
    for name, kind in ARTIFACT_SOURCES.items():
        if kind == "data":
            files[name] = overrides.pop(name, b"base\n")
        elif kind == "executable":
            files[name] = overrides.pop(name, (ROOT / name).read_bytes())
        else:
            files[name] = overrides.pop(name, (ROOT / name).read_bytes())
    for name, data in overrides.items():
        files[name] = data
    for name, data in (extra or {}).items():
        files[name] = data
    return files


def artifact_metadata(files, *, version="0.3.0", revision="a" * 40):
    records = {
        name: {"sha256": hashlib.sha256(data).hexdigest(),
               "mode": 0o755 if name == "bin/renorm" else 0o644}
        for name, data in sorted(files.items())
    }
    value = {
        "schema": 1, "version": version, "revision": revision,
        "provenance": "local", "dirty": False, "files": records,
    }
    value["artifact_id"] = hashlib.sha256(deployment.canonical(value)).hexdigest()
    return value


def materialize(root, files, metadata, *, owner=False):
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(root, 0o700) if owner else None
    for name, data in sorted(files.items()):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o755 if name == "bin/renorm" else 0o644)
    (root / deployment.ARTIFACT).write_bytes(deployment.canonical(metadata))
    if owner:
        (root / deployment.OWNER).write_bytes(deployment.canonical({
            "owner": "renormterm", "artifact_id": metadata["artifact_id"]}))


def archive_target(base, source, metadata, name="target-upgrade.tar.gz"):
    archive = base / name
    with tarfile.open(archive, "w:gz", format=tarfile.USTAR_FORMAT) as tar:
        files = {name: (Path(source) / name).read_bytes()
                 for name in metadata["files"]}
        files["artifact.json"] = deployment.canonical(metadata)
        for relative, data in sorted(files.items()):
            info = tarfile.TarInfo("renormterm/" + relative)
            info.size = len(data)
            info.mode = 0o755 if relative == "bin/renorm" else 0o644
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
    archive.with_name(archive.name + ".sha256").write_text(
        hashlib.sha256(archive.read_bytes()).hexdigest() + "  " + archive.name + "\n")
    return archive


class UpgradeBase(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.store = self.base / "data/renormterm-app"
        self.app = SimpleNamespace(
            ROOT=self.base / "app-placeholder",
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
            host=SimpleNamespace(DARWIN=False, LINUX=True, copy_runtime=copier),
        )
        for directory in (self.app.CONFIG, self.app.STATE, self.app.CACHE,
                          self.app.RUNTIME, self.app.RUNTIME_DATA):
            directory.mkdir(parents=True, exist_ok=True)
        self.app.paths = self.paths
        self.app.manifest = self.manifest
        self.app.owned_link = lambda path, known: (
            path.is_symlink() and str(path.readlink()) == known.get(str(path)))
        self.app.replace_deployment_link = self.replace_link
        self.app.editor_env = lambda runtime: dict(
            os.environ, RENORM_DATA=str(runtime), RENORM_ROOT=str(self.app.ROOT),
            RENORM_STATE=str(self.app.STATE), RENORM_CONFIG=str(self.app.CONFIG))
        self.calls = []
        self.app.install_lazy = lambda runtime: self.calls.append(("lazy", str(runtime)))
        self.app.editor_check = self.editor_check
        self.app.relocate_links = lambda stage: self.calls.append(("relocate", str(stage)))
        self.app.shell_hook_plan = lambda app, current=None: ([], [])
        self.shared_missing = set()
        self.unpacks = []
        self.checks = []
        self.original_resolve = renorm_deps.Dependencies.resolve

        def unpack(deps, name, target, archive_path=None):
            self.unpacks.append(name)
            target.mkdir(parents=True, exist_ok=True)
            entry = write_tool(target / deps.release_entry(name), f"{name} 1.0")
            (target / "LICENSE").write_text("fixture license")
            return entry

        def check(deps, name, path, env=None):
            self.checks.append(name)
            return f"{name} 1.0", ""

        patches = [
            # Run the target with the same isolated fake providers. The process
            # boundary itself is exercised by upgrade-handoff.py.
            patch.object(managed, "_run_target", new=renorm_upgrade_v1.run),
            patch.object(renorm_deps.Dependencies, "unpack", new=unpack),
            patch.object(renorm_deps.Dependencies, "check", new=check),
            patch.object(renorm_deps.Dependencies, "verify",
                         new=lambda deps, name, path, env=None: None),
            patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                         side_effect=self._resolve),
            patch.object(maintenance, "activity", side_effect=lambda app: inactive()),
            patch.object(installer, "host",
                         SimpleNamespace(DARWIN=False, LINUX=True, copy_runtime=copier)),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.metadata = None

    def paths(self, root=None):
        root = ROOT if root is None else root
        return {self.app.CONFIG / name: root / "config" / name
                for name in ("nvim", "zellij", "lazygit", "shell")} | {
            self.app.ENTRY: root / "bin/renorm"}

    def manifest(self):
        path = self.app.MANIFEST
        return json.loads(path.read_text()) if path.is_file() else {}

    def replace_link(self, path, target):
        path = Path(path)
        if target is None:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink() or os.path.lexists(path):
            path.unlink()
        path.symlink_to(target)

    def editor_check(self, stage, *args, **kwargs):
        nvim = kwargs.get("nvim")
        self.calls.append(("editor", list(kwargs.get("mason_names") or []),
                           list(kwargs.get("mason_selection") or []),
                           kwargs.get("sync"), nvim,
                           bool(nvim and Path(nvim).is_file()), str(stage)))

    def _resolve(self, deps, name, config=None, *, policy=None, probe=True,
                 recheck=False, exclude=None):
        provider = policy or deps.configured_policy(config, name)
        if provider == "shared":
            if name in self.shared_missing:
                return {"name": name, "provider": "shared", "target": None,
                        "result": None, "status": "incompatible",
                        "error": f"no compatible shared {name}",
                        "installable": False, "candidates": [], "alternative": None}
            target = self.base / "shared" / name
            return {"name": name, "provider": "shared", "target": target,
                    "result": {"ok": True, "version": f"{name} 1.0"},
                    "status": "compatible", "error": "", "installable": False,
                    "candidates": [{"source": "shared", "path": target, "ok": True}],
                    "alternative": None}
        return self.original_resolve(
            deps, name, config, policy=policy, probe=probe,
            recheck=recheck, exclude=exclude)

    def make_artifact(self, files, metadata):
        root = self.store / "versions" / metadata["artifact_id"]
        materialize(root, files, metadata, owner=True)
        for path in (self.store, self.store / "versions", root):
            os.chmod(path, 0o700)
        return root

    def install_active(self, *, overrides=None, extra=None, version="0.3.0",
                       revision="a" * 40, config=None, records=()):
        files = artifact_files(overrides, extra)
        metadata = artifact_metadata(files, version=version, revision=revision)
        root = self.make_artifact(files, metadata)
        self.app.ROOT = root
        self.metadata = metadata
        links = {str(path): str(target) for path, target in self.paths(root).items()}
        for path, target in self.paths(root).items():
            self.replace_link(path, target)
        manifest = {
            "root": str(root), "revision": metadata["revision"],
            "application_owner": "renormterm",
            "index_version": managed.INDEX_VERSION,
            "links": links, "artifact_id": metadata["artifact_id"],
            "activation": "initial", "shell_hooks": [],
        }
        self.app.MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n")
        os.chmod(self.app.MANIFEST, 0o600)
        catalog = renorm_config.Catalog(root)
        if config is None:
            config = catalog.default_config()
            for name in config["dependencies"]["providers"]:
                config["dependencies"]["providers"][name] = "shared"
        renorm_config.save(self.app, catalog.normalized(config))
        for name, payload_version in records:
            deps = renorm_deps.Dependencies(self.app)
            package = renorm_private.expected_location(
                self.app, name, renorm_private.BACKEND_RELEASE)
            entry = write_tool(package / deps.release_entry(name), payload_version)
            (package / "LICENSE").write_text("fixture license")
            record = renorm_private.capture(
                self.app, name, renorm_private.BACKEND_RELEASE, package,
                version=payload_version)
            renorm_private.save(
                self.app, renorm_private.set_record(
                    renorm_private.load(self.app), name, record))
        (self.app.RUNTIME_DATA / "marker.txt").write_text("runtime marker\n")
        return root, metadata

    def target_artifact(self, *, overrides=None, extra=None, version="0.3.1",
                        revision="b" * 40):
        files = artifact_files(overrides, extra)
        metadata = artifact_metadata(files, version=version, revision=revision)
        source = self.base / "target-source"
        materialize(source, files, metadata, owner=False)
        os.chmod(source, 0o700)
        return source, metadata

    def options(self, **overrides):
        values = dict(dry_run=False, yes=True, archives=None, preset=None,
                      dep=[], feature=[], language=[], component=[], local=False,
                      interactive=False)
        values.update(overrides)
        return SimpleNamespace(**values)

    def mutate_nvim_pin(self, pin="f" * 64):
        document = json.loads((ROOT / "deps/tools.json").read_text())
        for releases in document.values():
            if not isinstance(releases, list):
                continue
            for release in releases:
                if isinstance(release, dict) and release.get("name") == "nvim":
                    release["sha256"] = pin
        return (json.dumps(document, indent=2) + "\n").encode()

    def upgrade(self, source, options=None):
        options = options or self.options()
        output = io.StringIO()
        with redirect_stdout(output):
            identity = deployment.read_json(source, deployment.ARTIFACT)["artifact_id"]
            code = managed.handoff_upgrade(
                self.app, source, identity, mode="cli", archives=options.archives,
                dry_run=options.dry_run, yes=options.yes)
        if code == 0 and not options.dry_run:
            self.app.ROOT = Path(self.manifest()["root"])
        return code, output.getvalue()

    def assert_no_transaction(self):
        self.assertFalse(installer.transaction_pending(self.app))
        self.assertEqual(
            [path.name for path in self.app.DATA.iterdir()
             if path.name.startswith(installer.ROOT_PREFIX)], [])


class UpgradeTests(UpgradeBase):
    def test_app_only_upgrade_reuses_runtime_and_updates_manifest_and_links(self):
        old_root, old_meta = self.install_active(records=[("nvim", "NVIM v0.13.0"),
                                                          ("zellij", "zellij 0.46.1")])
        source, target_meta = self.target_artifact(extra={"release.txt": b"new\n"})
        runtime = self.app.RUNTIME_DATA
        runtime_inode = runtime.stat().st_ino
        config_before = renorm_config.config_path(self.app).read_bytes()
        records_before = renorm_private.record_path(self.app).read_bytes()
        links_before = {str(path): path.readlink().as_posix()
                        for path in self.paths(old_root)}
        dry = self.options(dry_run=True)
        before_manifest = self.app.MANIFEST.read_bytes()
        code, output = self.upgrade(source, dry)
        self.assertEqual(code, 0, output)
        self.assertIn("Application upgrade plan:", output)
        self.assertIn("Maintained installations and reuse:", output)
        self.assertEqual(self.app.MANIFEST.read_bytes(), before_manifest)
        self.assertEqual({str(path): path.readlink().as_posix()
                          for path in self.paths(old_root)}, links_before)
        self.assertFalse((self.store / "versions" / target_meta["artifact_id"]).exists())
        self.assert_no_transaction()
        code, output = self.upgrade(source)
        self.assertEqual(code, 0, output)
        manifest = self.manifest()
        destination = self.store / "versions" / target_meta["artifact_id"]
        self.assertEqual(manifest["root"], str(destination))
        self.assertEqual(manifest["artifact_id"], target_meta["artifact_id"])
        self.assertEqual(manifest["revision"], target_meta["revision"])
        for path, target in self.paths(destination).items():
            self.assertTrue(path.is_symlink())
            self.assertEqual(path.readlink(), target)
        self.assertEqual(runtime.stat().st_ino, runtime_inode)
        self.assertEqual((runtime / "marker.txt").read_text(), "runtime marker\n")
        self.assertEqual(renorm_config.config_path(self.app).read_bytes(), config_before)
        self.assertEqual(renorm_private.record_path(self.app).read_bytes(), records_before)
        self.assertFalse(old_root.exists())
        self.assert_no_transaction()

    def test_starter_changes_sync_only_before_first_editor_launch(self):
        lock = "config/nvim/starter/lazy-lock.json"
        self.install_active(extra={lock: b"{}"})
        source, meta = self.target_artifact(extra={lock: (ROOT / lock).read_bytes()})
        self.assertTrue(managed.plan_upgrade(self.app, source, meta, self.options())["lazy_sync"])
        (self.app.CONFIG / "editor").mkdir()
        self.assertFalse(managed.plan_upgrade(self.app, source, meta, self.options())["lazy_sync"])

    def test_upgrade_refreshes_changed_private_pin_without_reinstalling_healthy_records(self):
        config = renorm_config.Catalog(ROOT).default_config()
        for name in config["dependencies"]["providers"]:
            config["dependencies"]["providers"][name] = "shared"
        config["dependencies"]["providers"]["nvim"] = "private"
        config["dependencies"]["providers"]["zellij"] = "private"
        config["features"]["pdf_preview"] = False
        config["languages"]["python"]["formatter"] = False
        config["python"] = {"mode": "explicit", "path": "/opt/renorm-python/bin/python3"}
        old_root, old_meta = self.install_active(
            config=config, records=[("nvim", "NVIM v0.13.0"),
                                    ("zellij", "zellij 0.46.1")])
        nvim_before = renorm_private.record(self.app, "nvim")
        zellij_before = renorm_private.record(self.app, "zellij")
        pin = "f" * 64
        target_tools = self.mutate_nvim_pin(pin)
        source, target_meta = self.target_artifact(
            overrides={"deps/tools.json": target_tools}, version="0.3.1")
        config_before = renorm_config.config_path(self.app).read_bytes()
        plan = managed.plan_upgrade(self.app, source, target_meta, self.options())
        self.assertEqual(plan["blockers"], [], plan["blockers"])
        installs = {item["name"]: item for item in plan["installations"]}
        self.assertEqual(set(installs), {"nvim"})
        self.assertEqual(installs["nvim"]["action"], "refresh")
        self.assertTrue(installs["nvim"]["additional"])
        self.assertIn("pin-mismatch", installs["nvim"]["reason"])
        self.assertEqual([item["name"] for item in plan["additional"]], ["nvim"])
        reuse = {item["name"] for item in plan["reuse"]}
        self.assertIn("zellij", reuse)
        self.assertNotIn("zellij", installs)
        self.assertFalse(plan["config_changed"])
        self.assertTrue(plan["lazy_sync"])
        code, output = self.upgrade(source)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.unpacks, ["nvim"])
        nvim_after = renorm_private.record(self.app, "nvim")
        self.assertEqual(nvim_after["pin"], pin)
        self.assertEqual(nvim_after["version"], "nvim 1.0")
        self.assertEqual(renorm_private.record(self.app, "zellij"), zellij_before)
        self.assertEqual(renorm_private.health(self.app, "zellij")["status"],
                         renorm_private.HEALTHY)
        self.assertNotEqual(nvim_after["content"], nvim_before["content"])
        config_after = renorm_config.config_path(self.app).read_bytes()
        self.assertEqual(config_after, config_before)
        saved = renorm_config.load(self.app, renorm_config.Catalog(self.app.ROOT))
        self.assertEqual(saved, config)
        editor_calls = [call for call in self.calls if call[0] == "editor"]
        lazy_calls = [call for call in self.calls if call[0] == "lazy"]
        self.assertEqual(len(lazy_calls), 1)
        self.assertEqual(len(editor_calls), 1)
        self.assertTrue(editor_calls[0][3])
        nvim_candidate = editor_calls[0][4]
        self.assertTrue(editor_calls[0][5])
        self.assertTrue(Path(nvim_candidate).is_absolute())
        self.assertIn(installer.ROOT_PREFIX, nvim_candidate)
        self.assertFalse(old_root.exists())
        self.assert_no_transaction()

    def test_upgrade_adds_private_core_as_additional_and_does_not_install_new_optional(self):
        catalog = json.loads((ROOT / "deps/catalog.json").read_text())
        tools = json.loads((ROOT / "deps/tools.json").read_text())
        target_catalog = json.loads(json.dumps(catalog))
        target_catalog["core"].append("newcore")
        for feature in target_catalog["features"]:
            if feature["id"] == "git":
                feature["tools"].append("newopt")
        target_tools = json.loads(json.dumps(tools))
        for releases in target_tools.values():
            if isinstance(releases, list):
                releases.append({
                    "name": "newcore",
                    "url": "https://example.invalid/newcore-1.0.tar.gz",
                    "sha256": "c" * 64,
                    "members": ["newcore"],
                })
        config = renorm_config.Catalog(ROOT).default_config()
        for name in config["dependencies"]["providers"]:
            config["dependencies"]["providers"][name] = "shared"
        config["dependencies"]["providers"]["nvim"] = "private"
        config["languages"]["python"]["linter"] = False
        old_root, old_meta = self.install_active(
            config=config, records=[("nvim", "NVIM v0.13.0")])
        self.shared_missing = {"newcore", "newopt"}
        source, target_meta = self.target_artifact(overrides={
            "deps/catalog.json": (json.dumps(target_catalog, indent=2) + "\n").encode(),
            "deps/tools.json": (json.dumps(target_tools, indent=2) + "\n").encode(),
        }, version="0.3.1")
        plan = managed.plan_upgrade(self.app, source, target_meta, self.options())
        self.assertEqual(plan["blockers"], [], plan["blockers"])
        new_provider = plan["config"]["dependencies"]["providers"]["newcore"]
        self.assertEqual(new_provider, "private")
        self.assertEqual(plan["config"]["dependencies"]["providers"]["newopt"], "shared")
        self.assertFalse(plan["config"]["languages"]["python"]["linter"])
        self.assertEqual(plan["config"]["python"], config["python"])
        installs = {item["name"]: item for item in plan["installations"]}
        self.assertEqual(set(installs), {"newcore"})
        self.assertTrue(installs["newcore"]["additional"])
        self.assertEqual(installs["newcore"]["type"], "upgrade-core")
        self.assertEqual([item["name"] for item in plan["additional"]], ["newcore"])
        optional = {item["name"]: item for item in plan["items"]
                    if item["action"] == "optional"}
        self.assertIn("newopt", optional)
        text = installer.format_plan(plan)
        self.assertIn("Additional Installations:", text)
        self.assertIn("newcore", text.split("Additional Installations:", 1)[1])
        self.assertIn("New Optional dependencies (not installed):", text)
        code, output = self.upgrade(source)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.unpacks, ["newcore"])
        record = renorm_private.record(self.app, "newcore")
        self.assertEqual(record["pin"], "c" * 64)
        self.assertTrue((self.app.RUNTIME_DATA / "tools/newcore/newcore").is_file())
        self.assertFalse(renorm_private.has_record(self.app, "newopt"))
        self.assertFalse((self.app.RUNTIME_DATA / "tools/newopt").exists())
        saved = json.loads(renorm_config.config_path(self.app).read_text())
        self.assertEqual(saved, plan["config"])
        self.assert_no_transaction()

    def test_upgrade_catalog_removal_deletes_whole_private_directory_and_record(self):
        config = renorm_config.Catalog(ROOT).default_config()
        for name in config["dependencies"]["providers"]:
            config["dependencies"]["providers"][name] = "shared"
        config["dependencies"]["providers"]["nvim"] = "private"
        config["dependencies"]["providers"]["zellij"] = "private"
        config["features"]["git"] = False
        config["languages"]["lua"]["formatter"] = False
        old_root, old_meta = self.install_active(
            config=config, records=[("nvim", "NVIM v0.13.0"),
                                    ("zellij", "zellij 0.46.1")])
        catalog = json.loads((ROOT / "deps/catalog.json").read_text())
        catalog["core"].remove("zellij")
        source, target_meta = self.target_artifact(overrides={
            "deps/catalog.json": (json.dumps(catalog, indent=2) + "\n").encode(),
        }, version="0.3.1")
        zellij_dir = self.app.RUNTIME_DATA / "tools/zellij"
        (zellij_dir / "extra-owned.txt").write_text("extra content in dedicated directory")
        outside = self.base / "outside-user-file.txt"
        outside.write_text("user data outside dedicated directories")
        shared = write_tool(self.base / "shared/zellij", "shared zellij 0.46.1")
        shared_before = shared.read_bytes()
        nvim_record = renorm_private.record(self.app, "nvim")
        plan = managed.plan_upgrade(self.app, source, target_meta, self.options())
        self.assertEqual(plan["blockers"], [], plan["blockers"])
        self.assertIn("zellij", plan["removed_dependencies"])
        removed = {item["name"]: item for item in plan["removed"]}
        self.assertEqual(removed["zellij"]["action"], "remove")
        self.assertEqual(removed["zellij"]["target"], str(zellij_dir))
        self.assertNotIn("zellij", plan["config"]["dependencies"]["providers"])
        self.assertEqual(plan["config"]["features"]["git"], False)
        self.assertEqual(plan["config"]["languages"]["lua"]["formatter"], False)
        code, output = self.upgrade(source)
        self.assertEqual(code, 0, output)
        self.assertFalse(zellij_dir.exists())
        self.assertFalse(renorm_private.has_record(self.app, "zellij"))
        self.assertEqual(renorm_private.record(self.app, "nvim"), nvim_record)
        self.assertEqual(renorm_private.health(self.app, "nvim")["status"],
                         renorm_private.HEALTHY)
        self.assertEqual(outside.read_text(), "user data outside dedicated directories")
        self.assertEqual(shared.read_bytes(), shared_before)
        self.assertFalse(old_root.exists())
        self.assert_no_transaction()

    def test_upgrade_removal_refuses_unsafe_symlinked_dedicated_path(self):
        config = renorm_config.Catalog(ROOT).default_config()
        for name in config["dependencies"]["providers"]:
            config["dependencies"]["providers"][name] = "shared"
        config["dependencies"]["providers"]["zellij"] = "private"
        old_root, old_meta = self.install_active(
            config=config, records=[("zellij", "zellij 0.46.1")])
        catalog = json.loads((ROOT / "deps/catalog.json").read_text())
        catalog["core"].remove("zellij")
        source, target_meta = self.target_artifact(overrides={
            "deps/catalog.json": (json.dumps(catalog, indent=2) + "\n").encode(),
        }, version="0.3.1")
        zellij_dir = self.app.RUNTIME_DATA / "tools/zellij"
        outside = self.base / "outside-dir"
        shutil.move(str(zellij_dir), str(outside))
        zellij_dir.symlink_to(outside, target_is_directory=True)
        manifest_before = self.app.MANIFEST.read_bytes()
        config_before = renorm_config.config_path(self.app).read_bytes()
        records_before = renorm_private.record_path(self.app).read_bytes()
        plan = managed.plan_upgrade(self.app, source, target_meta, self.options())
        self.assertTrue(any("unsafe dedicated installation path" in blocker
                            for blocker in plan["blockers"]), plan["blockers"])
        with self.assertRaisesRegex(RuntimeError, "unsafe dedicated installation path"):
            self.upgrade(source)
        self.assertEqual(self.app.MANIFEST.read_bytes(), manifest_before)
        self.assertEqual(renorm_config.config_path(self.app).read_bytes(), config_before)
        self.assertEqual(renorm_private.record_path(self.app).read_bytes(), records_before)
        self.assertTrue((outside / "zellij").is_file())
        self.assertTrue(zellij_dir.is_symlink())
        self.assert_no_transaction()

    def test_upgrade_format_preflight_rejects_before_any_persistent_change(self):
        old_root, old_meta = self.install_active(records=[("nvim", "NVIM v0.13.0")])
        bad_private = (ROOT / "bin/renorm_private.py").read_text().replace(
            "SCHEMA_VERSION = 5\n", "SCHEMA_VERSION = 99\n")
        self.assertIn("SCHEMA_VERSION = 99", bad_private)
        source, target_meta = self.target_artifact(overrides={
            "bin/renorm_private.py": bad_private.encode(),
        }, version="0.3.1")
        self.app.STATE.mkdir(parents=True, exist_ok=True)
        before = {
            "manifest": self.app.MANIFEST.read_bytes(),
            "config": renorm_config.config_path(self.app).read_bytes(),
            "records": renorm_private.record_path(self.app).read_bytes(),
            "runtime": (self.app.RUNTIME_DATA / "marker.txt").read_bytes(),
            "links": {str(path): path.readlink().as_posix()
                      for path in self.paths(old_root)},
            "versions": sorted(path.name for path in
                               (self.store / "versions").iterdir()),
        }
        with self.assertRaisesRegex(RuntimeError, "Private installation records"):
            self.upgrade(source)
        self.assertEqual(self.app.MANIFEST.read_bytes(), before["manifest"])
        self.assertEqual(renorm_config.config_path(self.app).read_bytes(), before["config"])
        self.assertEqual(renorm_private.record_path(self.app).read_bytes(), before["records"])
        self.assertEqual((self.app.RUNTIME_DATA / "marker.txt").read_bytes(),
                         before["runtime"])
        self.assertEqual({str(path): path.readlink().as_posix()
                          for path in self.paths(old_root)}, before["links"])
        self.assertEqual(sorted(path.name for path in
                                (self.store / "versions").iterdir()),
                         before["versions"])
        self.assertFalse((self.store / "versions" / target_meta["artifact_id"]).exists())
        self.assertFalse(installer.transaction_pending(self.app))
        self.assertFalse((self.app.STATE / "validation").exists())

    def test_failed_upgrade_rolls_back_and_interrupted_upgrade_recovers(self):
        config = renorm_config.Catalog(ROOT).default_config()
        for name in config["dependencies"]["providers"]:
            config["dependencies"]["providers"][name] = "shared"
        config["dependencies"]["providers"]["nvim"] = "private"
        old_root, old_meta = self.install_active(
            config=config, records=[("nvim", "NVIM v0.13.0")])
        pin = "e" * 64
        source, target_meta = self.target_artifact(overrides={
            "deps/tools.json": self.mutate_nvim_pin(pin),
        }, version="0.3.1")
        manifest_before = self.app.MANIFEST.read_bytes()
        config_before = renorm_config.config_path(self.app).read_bytes()
        records_before = renorm_private.record_path(self.app).read_bytes()
        runtime = self.app.RUNTIME_DATA
        runtime_inode = runtime.stat().st_ino
        links_before = {str(path): path.readlink().as_posix()
                        for path in self.paths(old_root)}
        original = installer._atomic_write

        def fail_manifest(path, data, mode, *, temporary=None):
            if Path(path) == self.app.MANIFEST:
                raise installer.InstallError("injected manifest write failure")
            return original(path, data, mode, temporary=temporary)

        with patch.object(installer, "_atomic_write", side_effect=fail_manifest):
            with self.assertRaisesRegex(installer.InstallError,
                                        "injected manifest write failure"):
                self.upgrade(source)
        self.assertEqual(self.app.MANIFEST.read_bytes(), manifest_before)
        self.assertEqual(renorm_config.config_path(self.app).read_bytes(), config_before)
        self.assertEqual(renorm_private.record_path(self.app).read_bytes(), records_before)
        self.assertEqual(runtime.stat().st_ino, runtime_inode)
        self.assertEqual((runtime / "marker.txt").read_text(), "runtime marker\n")
        self.assertEqual({str(path): path.readlink().as_posix()
                          for path in self.paths(old_root)}, links_before)
        self.assertEqual(renorm_private.health(self.app, "nvim")["status"],
                         renorm_private.HEALTHY)
        self.assert_no_transaction()

        # Simulate a crash after runtime swap and config write, then recover.
        plan = managed.plan_upgrade(self.app, source, target_meta, self.options())
        self.assertEqual(plan["blockers"], [])
        journal = installer._begin(self.app)
        prepared = installer._prepare_upgrade_transaction(self.app, plan, journal)
        payloads = prepared.pop("payloads")
        journal.update(prepared)
        journal["state"] = "installing"
        installer._write_journal(self.app, journal)
        runtime_info = journal["runtime"]
        Path(runtime_info["target"]).rename(Path(runtime_info["previous"]))
        Path(runtime_info["staged"]).rename(Path(runtime_info["target"]))
        manifest_entry = next(entry for entry in journal["files"]
                              if Path(entry["path"]) == self.app.MANIFEST)
        installer._atomic_write(Path(manifest_entry["path"]),
                                payloads[manifest_entry["path"]],
                                manifest_entry["after"]["mode"])
        self.assertNotEqual(self.app.MANIFEST.read_bytes(), manifest_before)
        self.assertNotEqual(runtime.stat().st_ino, runtime_inode)
        with maintenance.exclusive(self.app):
            installer.recover(self.app)
        self.assertEqual(self.app.MANIFEST.read_bytes(), manifest_before)
        self.assertEqual(renorm_config.config_path(self.app).read_bytes(), config_before)
        self.assertEqual(renorm_private.record_path(self.app).read_bytes(), records_before)
        self.assertEqual(runtime.stat().st_ino, runtime_inode)
        self.assertEqual({str(path): path.readlink().as_posix()
                          for path in self.paths(old_root)}, links_before)
        self.assert_no_transaction()
        # A fresh retry after rollback completes and applies the target pin.
        code, output = self.upgrade(source)
        self.assertEqual(code, 0, output)
        self.assertEqual(renorm_private.record(self.app, "nvim")["pin"], pin)
        self.assertEqual(self.manifest()["artifact_id"], target_meta["artifact_id"])
        self.assert_no_transaction()

    def test_upgrade_restores_missing_recorded_private_core_as_additional(self):
        config = renorm_config.Catalog(ROOT).default_config()
        for name in config["dependencies"]["providers"]:
            config["dependencies"]["providers"][name] = "shared"
        config["dependencies"]["providers"]["nvim"] = "private"
        old_root, old_meta = self.install_active(
            config=config, records=[("nvim", "NVIM v0.13.0")])
        deps = renorm_deps.Dependencies(self.app)
        package = renorm_private.expected_location(
            self.app, "nvim", renorm_private.BACKEND_RELEASE)
        shutil.rmtree(package)
        self.assertEqual(renorm_private.health(self.app, "nvim")["reason"], "missing")
        source, target_meta = self.target_artifact(extra={"release.txt": b"next\n"})
        plan = managed.plan_upgrade(self.app, source, target_meta, self.options())
        self.assertEqual(plan["blockers"], [], plan["blockers"])
        item = next(item for item in plan["installations"] if item["name"] == "nvim")
        self.assertEqual(item["action"], "refresh")
        self.assertTrue(item["additional"])
        self.assertIn("missing", item["reason"])
        self.assertEqual([entry["name"] for entry in plan["additional"]], ["nvim"])
        code, output = self.upgrade(source)
        self.assertEqual(code, 0, output)
        self.assertEqual(renorm_private.health(self.app, "nvim")["status"],
                         renorm_private.HEALTHY)
        self.assertEqual(self.unpacks, ["nvim"])
        self.assertTrue(any(call[0] == "editor" and call[3] for call in self.calls))
        self.assert_no_transaction()

    def test_upgrade_maintains_broken_recorded_private_optional_regardless_of_provider_or_feature(self):
        config = renorm_config.Catalog(ROOT).default_config()
        for name in config["dependencies"]["providers"]:
            config["dependencies"]["providers"][name] = "shared"
        config["features"]["typst_static_preview"] = False
        old_root, old_meta = self.install_active(
            config=config, records=[("typst", "typst 0.15.1")])
        package = renorm_private.expected_location(
            self.app, "typst", renorm_private.BACKEND_RELEASE)
        (package / "corrupt-extra-file").write_text("broken content")
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.BROKEN)
        source, target_meta = self.target_artifact(extra={"release.txt": b"next\n"})
        plan = managed.plan_upgrade(self.app, source, target_meta, self.options())
        self.assertEqual(plan["blockers"], [], plan["blockers"])
        item = next(item for item in plan["installations"] if item["name"] == "typst")
        self.assertEqual(item["action"], "refresh")
        self.assertTrue(item["additional"])
        self.assertTrue(plan["config_changed"] is False)
        config_before = renorm_config.config_path(self.app).read_bytes()
        code, output = self.upgrade(source)
        self.assertEqual(code, 0, output)
        self.assertEqual(renorm_config.config_path(self.app).read_bytes(), config_before)
        self.assertFalse((package / "corrupt-extra-file").exists())
        self.assertEqual(renorm_private.health(self.app, "typst")["status"],
                         renorm_private.HEALTHY)
        self.assertEqual(self.unpacks, ["typst"])
        self.assert_no_transaction()

    def test_upgrade_refreshes_recorded_mason_pin_with_verified_nvim(self):
        config = renorm_config.Catalog(ROOT).default_config()
        for name in config["dependencies"]["providers"]:
            config["dependencies"]["providers"][name] = "shared"
        config["dependencies"]["providers"]["nvim"] = "private"
        old_root, old_meta = self.install_active(
            config=config, records=[("nvim", "NVIM v0.13.0")])
        ruff_package = renorm_private.expected_location(
            self.app, "ruff", renorm_private.BACKEND_MASON)
        ruff_package.mkdir(parents=True, exist_ok=True)
        write_tool(ruff_package / "ruff", "ruff 0.17.7")
        (ruff_package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/astral-sh/ruff@0.17.7"}}))
        record = renorm_private.capture(
            self.app, "ruff", renorm_private.BACKEND_MASON, ruff_package,
            version="0.17.7")
        self.assertEqual(record["pin"], "0.17.7")
        renorm_private.save(
            self.app, renorm_private.set_record(renorm_private.load(self.app),
                                                "ruff", record))
        new_pin = "9.9.9"
        mason_lines = (ROOT / "deps/mason.txt").read_text().splitlines()
        target_mason = "\n".join(
            (f"ruff@{new_pin}" if line.startswith("ruff@") else line)
            for line in mason_lines) + "\n"
        source, target_meta = self.target_artifact(overrides={
            "deps/mason.txt": target_mason.encode(),
        }, version="0.3.1")

        def editor_check(stage, *args, **kwargs):
            self.editor_check(stage, *args, **kwargs)
            package = stage / "mason/packages/ruff"
            package.mkdir(parents=True, exist_ok=True)
            write_tool(package / "ruff", "ruff 9.9.9")
            (package / "mason-receipt.json").write_text(json.dumps({
                "source": {"id": f"pkg:github/astral-sh/ruff@{new_pin}"}}))
            executable = stage / "mason/bin/ruff"
            executable.parent.mkdir(parents=True, exist_ok=True)
            if executable.is_symlink() or executable.exists():
                executable.unlink()
            executable.symlink_to("../packages/ruff/ruff")

        self.app.editor_check = editor_check
        plan = managed.plan_upgrade(self.app, source, target_meta, self.options())
        self.assertEqual(plan["blockers"], [], plan["blockers"])
        item = next(item for item in plan["installations"] if item["name"] == "ruff")
        self.assertEqual(item["action"], "refresh")
        self.assertTrue(item["additional"])
        code, output = self.upgrade(source)
        self.assertEqual(code, 0, output)
        record = renorm_private.record(self.app, "ruff")
        self.assertEqual(record["pin"], new_pin)
        self.assertEqual(record["version"], new_pin)
        self.assertEqual(record["receipt"]["version"], new_pin)
        editor_calls = [call for call in self.calls if call[0] == "editor"]
        self.assertEqual(len(editor_calls), 1)
        self.assertEqual(editor_calls[0][1], ["ruff"])
        self.assertTrue(Path(editor_calls[0][4]).is_absolute())
        self.assertTrue(Path(editor_calls[0][4]).is_file())
        self.assert_no_transaction()

    def test_upgrade_reinstalls_corrupt_recorded_mason_with_same_pin(self):
        config = renorm_config.Catalog(ROOT).default_config()
        for name in config["dependencies"]["providers"]:
            config["dependencies"]["providers"][name] = "shared"
        config["dependencies"]["providers"]["nvim"] = "private"
        old_root, old_meta = self.install_active(
            config=config, records=[("nvim", "NVIM v0.13.0")])
        pins = {"ruff": "0.17.7", "shfmt": "v3.15.0"}

        def record_mason(name, executable_name):
            package = renorm_private.expected_location(
                self.app, name, renorm_private.BACKEND_MASON)
            package.mkdir(parents=True, exist_ok=True)
            write_tool(package / executable_name, f"{name} {pins[name]}")
            (package / "mason-receipt.json").write_text(json.dumps({
                "source": {"id": f"pkg:github/example/{name}@{pins[name]}"}}))
            executable = self.app.RUNTIME_DATA / "mason/bin" / executable_name
            executable.parent.mkdir(parents=True, exist_ok=True)
            executable.symlink_to(f"../packages/{name}/{executable_name}")
            record = renorm_private.capture(
                self.app, name, renorm_private.BACKEND_MASON, package,
                version=pins[name])
            renorm_private.save(
                self.app, renorm_private.set_record(
                    renorm_private.load(self.app), name, record))
            return package

        ruff_package = record_mason("ruff", "ruff")
        record_mason("shfmt", "shfmt")
        (ruff_package / "stale-corrupt-file").write_text("same-pin damage\n")
        self.assertEqual(renorm_private.health(self.app, "ruff")["reason"], "corrupt")
        self.assertEqual(renorm_private.health(self.app, "shfmt")["status"],
                         renorm_private.HEALTHY)
        shfmt_record = renorm_private.record(self.app, "shfmt")
        seen = []

        def editor_check(stage, *args, **kwargs):
            self.editor_check(stage, *args, **kwargs)
            names = list(kwargs.get("mason_names") or [])
            if not names and kwargs.get("sync") and kwargs.get("mason_selection") is not None:
                names = list(kwargs["mason_selection"])
            catalog = renorm_config.Catalog(ROOT)
            for name in names:
                package = stage / "mason/packages" / name
                seen.append((name, package.exists()))
                receipt = package / "mason-receipt.json"
                current = None
                if receipt.is_file():
                    try:
                        identifier = json.loads(receipt.read_text())["source"]["id"]
                        current = identifier.rsplit("@", 1)[1]
                    except (OSError, TypeError, ValueError, KeyError):
                        pass
                # Real Mason preparation skips packages whose receipt matches the pin.
                if current == pins[name]:
                    continue
                if package.exists():
                    shutil.rmtree(package)
                package.mkdir(parents=True, exist_ok=True)
                executable_name = catalog.mason[name]["executable"]
                write_tool(package / executable_name, f"reinstalled {name} {pins[name]}")
                (package / "mason-receipt.json").write_text(json.dumps({
                    "source": {"id": f"pkg:github/example/{name}@{pins[name]}"}}))
                executable = stage / "mason/bin" / executable_name
                executable.parent.mkdir(parents=True, exist_ok=True)
                if executable.is_symlink() or executable.exists():
                    executable.unlink()
                executable.symlink_to(f"../packages/{name}/{executable_name}")

        self.app.editor_check = editor_check
        source, target_meta = self.target_artifact(extra={"release.txt": b"next\n"})
        plan = managed.plan_upgrade(self.app, source, target_meta, self.options())
        self.assertEqual(plan["blockers"], [], plan["blockers"])
        installs = {item["name"]: item for item in plan["installations"]}
        self.assertEqual(set(installs), {"ruff"})
        self.assertEqual(installs["ruff"]["action"], "refresh")
        self.assertIn("shfmt", {item["name"] for item in plan["reuse"]})
        code, output = self.upgrade(source)
        self.assertEqual(code, 0, output)
        self.assertEqual(seen, [("ruff", False)])
        self.assertFalse((ruff_package / "stale-corrupt-file").exists())
        self.assertEqual(renorm_private.health(self.app, "ruff")["status"],
                         renorm_private.HEALTHY)
        self.assertEqual(renorm_private.record(self.app, "shfmt"), shfmt_record)
        self.assertEqual(renorm_private.health(self.app, "shfmt")["status"],
                         renorm_private.HEALTHY)
        self.assert_no_transaction()

    def test_upgrade_blocks_unavailable_shared_core_before_writes(self):
        config = renorm_config.Catalog(ROOT).default_config()
        for name in config["dependencies"]["providers"]:
            config["dependencies"]["providers"][name] = "shared"
        old_root, old_meta = self.install_active(config=config, records=())
        self.shared_missing = {"git"}
        source, target_meta = self.target_artifact(extra={"release.txt": b"next\n"})
        plan = managed.plan_upgrade(self.app, source, target_meta, self.options())
        self.assertTrue(any("git" in blocker and "Shared" in blocker
                            for blocker in plan["blockers"]), plan["blockers"])
        manifest_before = self.app.MANIFEST.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "Shared"):
            self.upgrade(source)
        self.assertEqual(self.app.MANIFEST.read_bytes(), manifest_before)
        self.assertFalse((self.store / "versions" / target_meta["artifact_id"]).exists())
        self.assert_no_transaction()

    def test_upgrade_blocked_by_active_runtime_before_writes(self):
        old_root, old_meta = self.install_active(records=[("nvim", "NVIM v0.13.0")])
        source, target_meta = self.target_artifact(extra={"release.txt": b"next\n"})
        active = {"status": "active", "sessions": ["rt-active"], "terminals": [],
                  "workspaces": [{"session": "rt-active", "path": "/tmp/rt-active"}],
                  "unknown": False}
        manifest_before = self.app.MANIFEST.read_bytes()
        with patch.object(maintenance, "activity", return_value=active):
            plan = managed.plan_upgrade(self.app, source, target_meta, self.options())
            self.assertTrue(any("Close running RenormTerm work" in blocker
                                for blocker in plan["blockers"]), plan["blockers"])
            with patch.object(installer, "_begin",
                              side_effect=AssertionError("transaction started")):
                with self.assertRaisesRegex(RuntimeError, "Close running"):
                    self.upgrade(source)
        self.assertEqual(self.app.MANIFEST.read_bytes(), manifest_before)
        self.assertFalse((self.store / "versions" / target_meta["artifact_id"]).exists())
        self.assert_no_transaction()

    def test_upgrade_catalog_removal_shared_only_preserves_external_software(self):
        config = renorm_config.Catalog(ROOT).default_config()
        for name in config["dependencies"]["providers"]:
            config["dependencies"]["providers"][name] = "shared"
        old_root, old_meta = self.install_active(config=config, records=())
        shared = write_tool(self.base / "shared/zellij", "external zellij 0.46.1")
        before_bytes = shared.read_bytes()
        before_mode = shared.stat().st_mode & 0o777
        catalog = json.loads((ROOT / "deps/catalog.json").read_text())
        catalog["core"].remove("zellij")
        source, target_meta = self.target_artifact(overrides={
            "deps/catalog.json": (json.dumps(catalog, indent=2) + "\n").encode(),
        }, version="0.3.1")
        plan = managed.plan_upgrade(self.app, source, target_meta, self.options())
        self.assertEqual(plan["blockers"], [], plan["blockers"])
        self.assertEqual(plan["removed_private"], [])
        removed = {item["name"]: item for item in plan["removed"]}
        self.assertEqual(removed["zellij"]["action"], "remove-config")
        self.assertNotIn("zellij", plan["config"]["dependencies"]["providers"])
        runtime_inode = self.app.RUNTIME_DATA.stat().st_ino
        code, output = self.upgrade(source)
        self.assertEqual(code, 0, output)
        self.assertEqual(shared.read_bytes(), before_bytes)
        self.assertEqual(shared.stat().st_mode & 0o777, before_mode)
        self.assertEqual(self.app.RUNTIME_DATA.stat().st_ino, runtime_inode)
        self.assertEqual(renorm_private.load(self.app)["installations"], {})
        self.assert_no_transaction()

    def test_upgrade_does_not_restore_actively_uninstalled_optional(self):
        config = renorm_config.Catalog(ROOT).default_config()
        for name in config["dependencies"]["providers"]:
            config["dependencies"]["providers"][name] = "shared"
        config["dependencies"]["providers"]["ruff"] = "private"
        old_root, old_meta = self.install_active(config=config, records=())
        source, target_meta = self.target_artifact(extra={"release.txt": b"next\n"})
        plan = managed.plan_upgrade(self.app, source, target_meta, self.options())
        self.assertNotIn("ruff", [item["name"] for item in plan["installations"]])
        code, output = self.upgrade(source)
        self.assertEqual(code, 0, output)
        self.assertFalse(renorm_private.has_record(self.app, "ruff"))
        self.assertFalse((self.app.RUNTIME_DATA / "mason/packages/ruff").exists())
        self.assert_no_transaction()

    def test_manager_upgrade_review_rejects_drift_then_applies_shared_plan(self):
        import renorm_manager

        old_root, old_meta = self.install_active(records=())
        source, target_meta = self.target_artifact(extra={"release.txt": b"next\n"})
        archive = archive_target(self.base, source, target_meta)
        prepared = renorm_manager.prepare_upgrade(self.app, str(archive))
        try:
            review = prepared["plan"]
            plan = managed.plan_upgrade(self.app, prepared["source"], target_meta, self.options())
            self.assertEqual(plan["kind"], "upgrade")
            self.assertEqual(renorm_manager.plan_digest(review),
                             installer.plan_fingerprint(plan))
            self.assertEqual(
                "\n".join(text for _role, text in renorm_manager.operation_review_lines(review)),
                installer.format_plan(plan))
            self.assertEqual(prepared["request"]["artifact_id"], target_meta["artifact_id"])
            value = {
                "version": renorm_manager.PLAN_VERSION,
                "kind": "upgrade",
                "request": prepared["request"],
                "expect": renorm_manager.plan_digest(review),
            }
            # Configuration drift after review invalidates the old confirmation.
            config = renorm_config.load(self.app, renorm_config.Catalog(self.app.ROOT))
            changed = json.loads(json.dumps(config))
            feature = next(iter(changed["features"]))
            changed["features"][feature] = not changed["features"][feature]
            renorm_config.save(self.app, changed)
            manifest_before = self.app.MANIFEST.read_bytes()
            with self.assertRaises(renorm_manager.PlanChanged):
                renorm_manager.apply_request(self.app, value)
            self.assertEqual(self.app.MANIFEST.read_bytes(), manifest_before)
            self.assertFalse((self.store / "versions" / target_meta["artifact_id"]).exists())
            # Reviewing the new plan allows the normal transaction to commit.
            current = renorm_manager.build_operation_plan(self.app, prepared["request"])
            self.assertNotEqual(renorm_manager.plan_digest(current),
                                value["expect"])
            fresh_value = dict(value, expect=renorm_manager.plan_digest(current))
            renorm_manager.apply_request(self.app, fresh_value)
            self.app.ROOT = Path(self.manifest()["root"])
            self.assertEqual(self.manifest()["artifact_id"], target_meta["artifact_id"])
            self.assert_no_transaction()
        finally:
            shutil.rmtree(prepared["temporary"], ignore_errors=True)


    def test_manager_upgrade_format_preflight_rejects_before_any_persistent_change(self):
        import renorm_manager

        old_root, old_meta = self.install_active(records=[("nvim", "NVIM v0.13.0")])
        bad_private = (ROOT / "bin/renorm_private.py").read_text().replace(
            "SCHEMA_VERSION = 5\n", "SCHEMA_VERSION = 99\n")
        self.assertIn("SCHEMA_VERSION = 99", bad_private)
        source, target_meta = self.target_artifact(overrides={
            "bin/renorm_private.py": bad_private.encode(),
        }, version="0.3.1")
        archive = archive_target(self.base, source, target_meta, name="bad-format.tar.gz")
        self.app.STATE.mkdir(parents=True, exist_ok=True)
        before = {
            "manifest": self.app.MANIFEST.read_bytes(),
            "config": renorm_config.config_path(self.app).read_bytes(),
            "records": renorm_private.record_path(self.app).read_bytes(),
            "runtime": (self.app.RUNTIME_DATA / "marker.txt").read_bytes(),
            "links": {str(path): path.readlink().as_posix()
                      for path in self.paths(old_root)},
            "versions": sorted(path.name for path in
                               (self.store / "versions").iterdir()),
        }
        request = {"kind": "upgrade", "source": str(source),
                   "artifact_id": target_meta["artifact_id"]}
        # Manager review preparation rejects the incompatible target before
        # building any plan or writing state.
        with self.assertRaisesRegex(RuntimeError, "Private installation records"):
            renorm_manager.prepare_upgrade(self.app, str(archive))
        # Manager reviewed-plan build and submit share the same rejection.
        with patch.object(managed, "plan_upgrade",
                          side_effect=AssertionError("target was planned")):
            with self.assertRaisesRegex(RuntimeError, "Private installation records"):
                renorm_manager.build_operation_plan(self.app, request)
        with patch.object(installer, "apply_upgrade_plan",
                          side_effect=AssertionError("target was applied")):
            with self.assertRaisesRegex(RuntimeError, "Private installation records"):
                renorm_manager.apply_request(self.app, {
                    "version": renorm_manager.PLAN_VERSION, "kind": "upgrade",
                    "request": request, "expect": "0" * 64})
            # The shared execution path itself enforces the format check even
            # when called directly, before planning or staging.
            with patch.object(managed, "plan_upgrade",
                              side_effect=AssertionError("target was planned")):
                with self.assertRaisesRegex(RuntimeError, "Private installation records"):
                    managed.upgrade_locked(self.app, source, target_meta,
                                           self.options(), maintenance)
        self.assertEqual(self.app.MANIFEST.read_bytes(), before["manifest"])
        self.assertEqual(renorm_config.config_path(self.app).read_bytes(), before["config"])
        self.assertEqual(renorm_private.record_path(self.app).read_bytes(), before["records"])
        self.assertEqual((self.app.RUNTIME_DATA / "marker.txt").read_bytes(),
                         before["runtime"])
        self.assertEqual({str(path): path.readlink().as_posix()
                          for path in self.paths(old_root)}, before["links"])
        self.assertEqual(sorted(path.name for path in
                                (self.store / "versions").iterdir()),
                         before["versions"])
        self.assertFalse((self.store / "versions" / target_meta["artifact_id"]).exists())
        self.assertFalse(installer.transaction_pending(self.app))
        self.assertFalse((self.app.STATE / "validation").exists())

    def test_manager_upgrade_review_shows_added_core_as_additional_in_primary_content(self):
        import renorm_manager

        config = renorm_config.Catalog(ROOT).default_config()
        for name in config["dependencies"]["providers"]:
            config["dependencies"]["providers"][name] = "shared"
        config["dependencies"]["providers"]["shfmt"] = "private"
        self.install_active(config=config, records=())
        catalog = json.loads((ROOT / "deps/catalog.json").read_text())
        catalog["core"].append("shfmt")
        source, target_meta = self.target_artifact(overrides={
            "deps/catalog.json": (json.dumps(catalog, indent=2) + "\n").encode(),
        }, version="0.3.1")
        archive = archive_target(self.base, source, target_meta, name="added-core.tar.gz")
        prepared = renorm_manager.prepare_upgrade(self.app, str(archive))
        try:
            review = prepared["plan"]
            plan = managed.plan_upgrade(self.app, prepared["source"], target_meta, self.options())
            self.assertEqual(plan["blockers"], [], plan["blockers"])
            item = next(item for item in plan["additional"] if item["name"] == "shfmt")
            self.assertEqual(item["type"], "upgrade-core")
            lines = renorm_manager.operation_review_lines(review)
            text = "\n".join(line for _role, line in lines)
            self.assertEqual(text, installer.format_plan(plan))
            self.assertIn("Additional Installations:", text)
            self.assertIn("shfmt@latest", text)
            self.assertIn("type=upgrade-added Core installation", text)
            self.assertIn("Upgrade restores it to guarantee Core availability", text)
            self.assertIn("chain: shfmt", text)
        finally:
            shutil.rmtree(prepared["temporary"], ignore_errors=True)

if __name__ == "__main__":
    unittest.main()
