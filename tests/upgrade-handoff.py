#!/usr/bin/env python3
"""Offline cross-version upgrades with a fixed launching installation and real Neovim."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from upgrade import ROOT, archive_target, artifact_metadata, materialize


# Keep downloads, OS integrations and the user's sessions out of this experiment.
OFFLINE = b"""
def install_lazy(runtime):
    (runtime / "lazy").mkdir(exist_ok=True)
def verify_macos_helper(runtime):
    pass
def repair_lua_launcher(runtime):
    pass
"""
BOOTSTRAP = b"""
local M = {}
function M.sync()
  assert(vim.env.RENORM_MASON_TARGETS, "missing target Mason arguments")
  assert(vim.env.RENORM_PLUGIN_LOCK)
end
function M.check() end
return M
"""
SETUP = """
import renorm_config as config, renorm_managed as managed
metadata = json.loads((app.ROOT / 'artifact.json').read_text())
for directory in (app.STATE, app.CONFIG, app.RUNTIME_DATA, app.CACHE):
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
native = app.RUNTIME_DATA / 'native'
native.mkdir()
(native / '.source').write_text(metadata['files']['bin/renorm_macos.swift']['sha256'])
helper = native / 'renorm-macos'
helper.write_text('#!/bin/sh\\nexit 0\\n')
helper.chmod(0o755)
links = {}
for link, target in app.paths().items():
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    links[str(link)] = str(target)
app.MANIFEST.write_text(json.dumps(dict(root=str(app.ROOT), revision=metadata['revision'],
    application_owner='renormterm', index_version=managed.INDEX_VERSION, links=links,
    artifact_id=metadata['artifact_id'], activation='initial', shell_hooks=[])))
app.MANIFEST.chmod(0o600)
catalog = config.Catalog(app.ROOT)
settings = catalog.default_config()
for name in settings['dependencies']['providers']:
    settings['dependencies']['providers'][name] = 'shared'
config.save(app, catalog.normalized(settings))
"""
MANAGER = """
import renorm_manager as manager, shutil, subprocess
review = manager.prepare_upgrade(app, sys.argv[2])
try:
    plan = review['plan']
    for role, text in manager.operation_review_lines(plan):
        print(text)
    path = manager.write_plan(app, dict(version=manager.PLAN_VERSION, kind='upgrade',
        request=review['request'], expect=manager.plan_digest(plan)))
    sys.exit(subprocess.call([app.ROOT / 'bin/renorm', '_manager-run', path]))
finally:
    shutil.rmtree(review['temporary'])
"""


class Handoff(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="rt-up-", dir=(
            "/var/tmp" if sys.platform == "linux" else "/private/tmp"))
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("RENORM", "XDG", "NVIM", "TMUX", "ZELLIJ"))}
        self.env.update(HOME=str(self.base), TMPDIR=str(self.base), RENORM_PYTHON=sys.executable)
        self.files = {name: (ROOT / name).read_bytes()
                      for name in (ROOT / "scripts/release-files.txt").read_text().splitlines()}
        catalog = json.loads(self.files["deps/catalog.json"])
        catalog["core"] = ["git", "nvim"]
        self.files["deps/catalog.json"] = json.dumps(catalog).encode()
        self.files["bin/renorm_app.py"] += OFFLINE
        self.files["bin/renorm_maintenance.py"] += (
            b'\ndef activity(app): return {"status":"inactive","sessions":[],"terminals":[],'
            b'"workspaces":[],"unknown":False}\n')
        # Keep the release's init.lua and core installation specs. Replace the
        # networked Lazy backend and interactive startup in this offline fixture.
        self.files["config/nvim/lua/lazy.lua"] = b"""
return { setup = function(opts)
    assert(opts.local_spec == false and opts.lockfile == vim.env.RENORM_PLUGIN_LOCK)
    assert(opts.root == vim.env.RENORM_DATA .. "/lazy")
    for _, spec in ipairs(opts.spec) do
        if spec[1] == "fixture/dupe.nvim" then
            assert(spec.commit == string.rep("d", 40))
            vim.fn.writefile({"core"}, opts.root .. "/installed")
        end
    end
end }
"""
        init = "config/nvim/init.lua"
        self.files[init] = self.files[init].replace(b"core.start()", b"if bootstrap then return end")
        self.files["config/nvim/lua/renorm/bootstrap.lua"] = BOOTSTRAP
        metadata = artifact_metadata(self.files)
        self.versions = self.base / ".local/share/renormterm-app/versions"
        self.active = self.versions / metadata["artifact_id"]
        materialize(self.active, self.files, metadata, owner=True)
        for path in (self.versions, self.versions.parent):
            path.chmod(0o700)
        self.manifest = self.base / ".local/state/renormterm/deployment.json"
        self.python(SETUP)
        self.config = self.base / ".config/renormterm"
        self.data = self.base / ".local/share/renormterm"
        repo = self.base / "dotfiles"
        repo.mkdir()
        self.invoke("git", "init", "-q", repo)
        (self.config / "editor").symlink_to(repo)
        self.personal = {
            self.config / "settings.json": '{"version":1,"tree_hidden":true}',
            repo / "plugins.lua": 'return { "fixture/dupe.nvim" }',
            repo / "lazy-lock.json": '{"dupe.nvim":{"commit":"' + "a" * 40 + '"}}',
            repo / "tools.lua": 'error("personal tools evaluated")',
            repo / "init.lua": 'error("personal config evaluated")',
            self.data / "editor/lazy/dupe.nvim/local": "user edits",
            self.data / "editor/mason/packages/tool/mason-receipt.json": '{"version":"1"}',
            self.base / ".lazy.lua": 'error("project spec evaluated")',
        }
        for path, value in self.personal.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)

    def check_personal(self):
        self.assertTrue((self.config / "editor").is_symlink())
        for path, value in self.personal.items():
            self.assertEqual(path.read_text(), value)

    def invoke(self, *args, ok=True):
        result = subprocess.run(args, cwd=self.base, env=self.env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=45)
        self.assertEqual(result.returncode == 0, ok, result.stdout)
        return result.stdout

    def python(self, code, *args, **kwargs):
        return self.invoke(sys.executable, "-IB", "-c",
                           "import sys,json; sys.path.insert(0,sys.argv[1]); import renorm_app as app\n"
                           + code, self.active / "bin", *args, **kwargs)

    def target(self, changed=False, *, edit=None):
        files = self.files.copy()
        key = "config/nvim/lua/renorm/bootstrap.lua"
        if edit:
            edit(files)
        else:
            files[key] += b"-- next release\n"
        if changed:
            for path in (key, "bin/renorm_app.py"):
                files[path] = files[path].replace(b"RENORM_MASON_TARGETS", b"RENORM_NEXT_TARGETS")
        metadata = artifact_metadata(files, version="0.5.0", revision="b" * 40)
        source = self.base / "target"
        materialize(source, files, metadata)
        self.target_id = metadata["artifact_id"]
        return archive_target(self.base, source, metadata)

    def upgrade(self, changed, manager):
        archive = self.target(changed)
        before = self.manifest.read_bytes()
        if manager:
            output = self.python(MANAGER, archive)
        else:
            args = (self.active / "bin/renorm", "manage", "upgrade", "--archive", archive)
            self.invoke(*args, "--dry-run")
            self.assertEqual(before, self.manifest.read_bytes())
            output = self.invoke(*args, "--yes")
        self.check_personal()
        self.assertIn("Upgrade complete", output)
        self.assertEqual(json.loads(self.manifest.read_bytes())["artifact_id"], self.target_id)

    def cli(self, archive, flag="--yes", **kwargs):
        return self.invoke(self.active / "bin/renorm", "manage", "upgrade",
                           "--archive", archive, flag, **kwargs)

    def test_v030_manager_can_review_and_apply_new_installer(self):
        # Freeze the caller independently of the current launcher. A matching
        # change on both sides must not hide a break for installed 0.3.0 users.
        self.target(changed=True)
        entry = self.base / "target/bin/renorm_upgrade_v1.py"
        request = dict(mode="review", active=self.active.name, target=self.target_id,
                       expect=None, archives=None, yes=False, dry_run=False)
        before = self.manifest.read_bytes()
        review = json.loads(self.invoke(sys.executable, "-IB", entry, json.dumps(request)))
        self.assertEqual(review["kind"], "upgrade")
        self.assertEqual(review["blockers"], [])
        self.assertRegex(review["digest"], r"^[0-9a-f]{64}$")
        self.assertTrue(review["lines"])
        for row in review["lines"]:
            self.assertIsInstance(row, list)
            self.assertEqual(len(row), 2)
            self.assertTrue(all(isinstance(field, str) for field in row))
        self.assertEqual(self.manifest.read_bytes(), before)

        request.update(mode="apply", expect="0" * 64)
        stale = subprocess.run([sys.executable, "-IB", entry, json.dumps(request)],
                               cwd=self.base, env=self.env, capture_output=True, timeout=45)
        self.assertEqual(stale.returncode, 12, stale.stderr)
        self.assertEqual(self.manifest.read_bytes(), before)
        request.update(expect=review["digest"])
        self.invoke(sys.executable, "-IB", entry, json.dumps(request))
        self.assertEqual(json.loads(self.manifest.read_bytes())["artifact_id"], self.target_id)
        self.check_personal()

    @staticmethod
    def add_plugin(files):
        lock = "config/nvim/lazy-lock.json"
        pins = json.loads(files[lock])
        pins["dupe.nvim"] = {"branch": "main", "commit": "d" * 40}
        files[lock] = json.dumps(pins).encode()
        specs = "config/nvim/lua/renorm/plugins.lua"
        files[specs] = files[specs].replace(
            b"local plugins = {", b'local plugins = { { "fixture/dupe.nvim" },')

    def test_core_name_collision_upgrade_and_downgrade(self):
        original = self.active.name
        old = archive_target(
            self.base, self.active, artifact_metadata(self.files), "original.tar.gz")
        self.cli(self.target(edit=self.add_plugin))
        self.check_personal()
        self.assertTrue((self.data / "runtime/lazy/installed").is_file())
        self.active = self.versions / self.target_id
        self.cli(old)
        self.check_personal()
        self.assertEqual(json.loads(self.manifest.read_text())["artifact_id"], original)

    def test_new_feature(self):
        def edit(files):
            catalog = json.loads(files["deps/catalog.json"])
            catalog["features"].append(dict(catalog["features"][0], id="future"))
            files["deps/catalog.json"] = json.dumps(catalog).encode()

        self.cli(self.target(edit=edit))
        self.assertTrue(json.loads((self.config / "config.json").read_text())["features"]["future"])
        self.check_personal()

    def test_new_dependency(self):
        def edit(files):
            catalog = json.loads(files["deps/catalog.json"])
            catalog["install"].append("rg")
            files["deps/catalog.json"] = json.dumps(catalog).encode()

        self.python(MANAGER, self.target(edit=edit))
        config = json.loads((self.config / "config.json").read_text())
        self.assertIn("rg", config["dependencies"]["providers"])
        self.check_personal()

    def test_failed_and_interrupted_switch_then_retry(self):
        def edit(files):
            self.add_plugin(files)
            module = "bin/renorm_install.py"
            files[module] = files[module].replace(
                b"        staged.rename(target)", b"""        staged.rename(target)
        if os.getenv("TEST_UPGRADE") == "fail":
            raise InstallError("fixture failure after swap")
        if os.getenv("TEST_UPGRADE") == "interrupt":
            os._exit(83)""")

        archive = self.target(edit=edit)
        before = self.manifest.read_bytes()
        runtime = self.data / "runtime"
        original = runtime.stat().st_ino
        journal = self.manifest.parent / "install-transaction.json"
        self.env["TEST_UPGRADE"] = "fail"
        self.assertIn("fixture failure after swap", self.cli(archive, ok=False))
        self.assertEqual(self.manifest.read_bytes(), before)
        self.assertEqual(runtime.stat().st_ino, original)
        self.assertFalse(journal.exists())
        self.check_personal()
        self.env["TEST_UPGRADE"] = "interrupt"
        self.cli(archive, ok=False)
        self.assertTrue(journal.is_file())
        self.assertNotEqual(runtime.stat().st_ino, original)
        self.assertIn("recovery", self.cli(archive, "--dry-run", ok=False))
        self.assertEqual(self.manifest.read_bytes(), before)
        del self.env["TEST_UPGRADE"]
        self.cli(archive)
        self.assertEqual(json.loads(self.manifest.read_bytes())["artifact_id"], self.target_id)
        self.assertFalse(journal.exists())
        self.assertFalse(list(self.data.glob(".renorm-install-*")))
        self.assertEqual(list(self.versions.iterdir()), [self.versions / self.target_id])
        self.check_personal()

    def test_incompatible_journal_cannot_execute_target(self):
        def edit(files):
            module = "bin/renorm_install.py"
            files[module] = files[module].replace(b"JOURNAL_VERSION = 1", b"JOURNAL_VERSION = 9")
            files["bin/renorm_upgrade_v1.py"] = b'open("executed", "w").close()'

        archive = self.target(edit=edit)
        for output in (self.cli(archive, "--dry-run", ok=False),
                       self.python(MANAGER, archive, ok=False)):
            self.assertIn("JOURNAL_VERSION", output)
        self.assertFalse((self.base / "executed").exists())
        self.assertFalse((self.versions / self.target_id).exists())

    def test_manager_rechecks_target_before_executing(self):
        changed = MANAGER.replace("    path = manager.write_plan", """
    from pathlib import Path
    (Path(review['source']) / "bin/renorm_upgrade_v1.py").write_text(
        'open("executed", "w").close()')
    path = manager.write_plan""")
        before = self.manifest.read_bytes()
        self.assertIn("failed verification", self.python(changed, self.target(), ok=False))
        self.assertFalse((self.base / "executed").exists())
        self.assertEqual(self.manifest.read_bytes(), before)
        self.assertFalse((self.versions / self.target_id).exists())

    def test_missing_protocol_stops_before_switch(self):
        archive = self.target(edit=lambda files: files.pop("bin/renorm_upgrade_v1.py"))
        self.assertIn("upgrade protocol", self.cli(archive, ok=False))
        self.assertIn("upgrade protocol", self.python(MANAGER, archive, ok=False))
        self.assertFalse((self.versions / self.target_id).exists())

    def test_cli_control(self):
        self.upgrade(False, False)

    def test_manager_control(self):
        self.upgrade(False, True)

    def test_cli_changed(self):
        self.upgrade(True, False)

    def test_manager_changed(self):
        self.upgrade(True, True)


if __name__ == "__main__":
    unittest.main()
