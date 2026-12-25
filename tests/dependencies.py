#!/usr/bin/env python3
"""Regression tests for tool selection and shared/non-owned cleanup."""

from contextlib import ExitStack, redirect_stdout
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
spec = spec_from_loader("renorm", SourceFileLoader("renorm", str(ROOT / "bin/renorm_app.py")))
app = module_from_spec(spec)
sys.modules["renorm"] = app
spec.loader.exec_module(app)
import renorm_deps
import renorm_validation
from renorm_deps import Dependencies, command_matches, write_selection


class DependencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.runtime = self.home / "runtime"
        self.runtime.mkdir()
        self.public = self.home / ".local/bin"
        self.public.mkdir(parents=True)
        self.deps = Dependencies(SimpleNamespace(ROOT=ROOT, HOME=self.home,
                                 ENTRY=self.public / "renorm", STATE=self.home,
                                 RUNTIME_DATA=self.runtime, Manager=app.Manager))

    def tool(self, path, version):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{version}'\n")
        path.chmod(0o755)
        return path

    def mason_binary(self, name, version):
        info = self.deps.mason[name]
        package = self.runtime / "mason/packages" / name
        package.mkdir(parents=True, exist_ok=True)
        executable = info["executable"]
        self.tool(package / executable, version)
        if info.get("version_executable"):
            self.tool(package / info["version_executable"], version)
        bin_dir = self.runtime / "mason/bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        link = bin_dir / executable
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to("../packages/" + name + "/" + executable)
        return link

    def own_mason(self, name, version):
        package = self.runtime / "mason/packages" / name
        package.mkdir(parents=True, exist_ok=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": f"pkg:github/example/{name}@{version}"}}))
        self.deps.sync_mason_records([name], before={},
                                     packages=self.deps.mason_receipts())

    def test_observation_reuses_only_equivalent_probes_and_expires(self):
        path = self.tool(self.public / "fixture", "unused")
        alias = self.public / "alias"
        alias.symlink_to(path)
        env = self.deps.env.copy()
        other_env = dict(env, FIXTURE="second")
        result = SimpleNamespace(returncode=0, stdout="first\n")
        with patch("renorm_deps.probe", return_value=result) as probe:
            with self.assertRaisesRegex(RuntimeError, "exit observation"):
                with self.deps.observation():
                    self.assertEqual(self.deps.check("fixture", path, env), ("first", ""))
                    with self.deps.observation():
                        self.deps.check("fixture", path, dict(reversed(list(env.items()))))
                    self.deps.check("fixture", path, env)
                    self.assertEqual(probe.call_count, 1)
                    self.deps.check("fixture", path, other_env)
                    self.deps.check("fixture", alias, env)
                    self.deps.check("other", path, env)
                    with patch("renorm_deps.os.getcwd", return_value=str(self.home)):
                        self.deps.check("fixture", path, env)
                    self.deps._mason_probe("fixture", path)
                    self.assertEqual(probe.call_count, 6)
                    raise RuntimeError("exit observation")
            result.stdout = "second\n"
            self.assertEqual(self.deps.check("fixture", path, env), ("second", ""))
            self.deps.check("fixture", path, env)
            self.assertEqual(probe.call_count, 8)

    def test_scan_reuses_evidence_and_rechecks_on_full(self):
        self.tool(self.public / "fixture", "fixture 1.0")
        self.deps.base_path = [self.public]
        self.deps.names = ["fixture"]
        self.deps.libraries = {}
        with patch.object(self.deps, "check", return_value=("fixture 1.0", "")) as check, \
                self.deps.observation():
            for full in (False, False, True):
                selected = self.deps.scan(
                    names=["fixture"], policies={"fixture": "shared"}, quiet=True, full=full)
                self.assertIn("fixture", selected)
        self.assertEqual(check.call_count, 2)

    def test_auto_prefers_private_and_shared_policy_uses_first_match(self):
        old = self.tool(self.public / "nvim", "NVIM v0.13.0")
        shared = self.tool(self.home / "other/nvim", "NVIM v0.13.1")
        private = self.tool(self.runtime / "tools/nvim" / self.deps.release_entry("nvim"),
                            "NVIM v0.13.0")
        write_selection(self.runtime, {}, {"overrides": {}}, {
            "schema": 3, "selected": {},
            "releases": {"nvim": self.deps.releases["nvim"]["sha256"]},
            "verified": {"nvim": renorm_deps.signature(private)}})
        self.deps.base_path = [old.parent, shared.parent]
        self.deps.names = ["nvim"]
        self.deps.libraries = {}
        with redirect_stdout(io.StringIO()):
            selected = self.deps.scan()
            self.assertEqual(selected["nvim"], private)
            selected = self.deps.scan(policies={"nvim": "shared"})
            self.assertEqual(selected["nvim"], old)
            self.assertNotEqual(selected["nvim"], shared)

    def test_selection_is_relocatable_and_does_not_fall_through(self):
        path = self.tool(self.runtime / "bin/typst", "selected")
        write_selection(self.runtime, {"typst": "bin/typst"}, {"policy": {"default": "private"}})
        new_runtime = self.runtime.rename(self.home / "relocated")
        self.tool(self.public / "typst", "other")
        env = dict(os.environ, PATH=f"{new_runtime}/commands:{self.public}:/usr/bin")
        self.assertEqual(subprocess.check_output(["typst"], env=env, text=True).strip(), "selected")
        (new_runtime / path.relative_to(self.runtime)).unlink()
        self.assertNotEqual(subprocess.run(["typst"], env=env, capture_output=True).returncode, 0)

    def test_private_resolution_never_selects_shared_when_private_is_missing(self):
        self.tool(self.public / "nvim", "NVIM v0.13.0")
        self.deps.base_path = [self.public]
        self.deps.names = ["nvim"]
        self.deps.libraries = {}
        with redirect_stdout(io.StringIO()):
            selected = self.deps.scan(policies={"nvim": "private"})
        self.assertNotIn("nvim", selected)

    def test_candidate_evidence_is_independent_of_selected_provider(self):
        shared = self.tool(self.public / "nvim", "NVIM v0.13.0")
        self.deps.base_path = [self.public]
        with patch.object(self.deps, "verify"):
            private = self.deps.resolve("nvim", policy="private")
            observed = self.deps.candidate_evidence("nvim", shared)
            selected = self.deps.resolve("nvim", policy="shared")
        self.assertIsNone(private["target"])
        self.assertEqual(private["status"], "uninstalled")
        self.assertTrue(observed["ok"])
        self.assertEqual(selected["target"], shared)

    def test_cached_resolution_never_claims_unchecked_candidate_is_compatible(self):
        shared = self.tool(self.public / "nvim", "NVIM v0.13.0")
        self.deps.base_path = [self.public]
        decision = self.deps.resolve("nvim", policy="shared", probe=False)
        self.assertIsNone(decision["target"])
        self.assertEqual(decision["status"], "not-checked")
        self.assertEqual(decision["candidates"][0]["path"], shared)

    def test_saved_shared_target_is_not_a_provider_candidate(self):
        shared = self.tool(self.public / "nvim", "NVIM v0.13.0")
        (self.runtime / "dependencies.json").write_text(json.dumps({
            "schema": 3, "selected": {"nvim": str(shared)},
            "verified": {}, "releases": {}}))
        self.deps.base_path = []
        decision = self.deps.resolve("nvim", policy="shared")
        self.assertIsNone(decision["target"])
        self.assertEqual(decision["status"], "uninstalled")

    def test_private_preference_ignores_a_stale_shared_selection(self):
        private = self.tool(self.runtime / "tools/nvim" / self.deps.release_entry("nvim"),
                            "NVIM v0.13.0")
        shared = self.tool(self.public / "nvim", "NVIM v0.13.0")
        evidence = {
            "schema": 3, "selected": {"nvim": str(shared)},
            "releases": {"nvim": self.deps.releases["nvim"]["sha256"]},
            "verified": {"nvim": renorm_deps.signature(private)}}
        write_selection(self.runtime, {"nvim": str(shared)}, {"overrides": {}}, evidence)
        config = {"dependencies": {"overrides": {"nvim": "private"}}}
        decision = self.deps.resolve("nvim", config)
        self.assertEqual(decision["provider"], "private")
        self.assertEqual(decision["target"], private)

    def test_shared_selection_does_not_use_a_verified_private_copy(self):
        private = self.tool(self.runtime / "tools/nvim" / self.deps.release_entry("nvim"),
                            "NVIM v0.13.0")
        evidence = {
            "schema": 3, "selected": {},
            "releases": {"nvim": self.deps.releases["nvim"]["sha256"]},
            "verified": {"nvim": renorm_deps.signature(private)}}
        write_selection(self.runtime, {}, {"overrides": {}}, evidence)
        self.deps.base_path = []
        config = {"dependencies": {"overrides": {"nvim": "shared"}}}
        decision = self.deps.resolve("nvim", config)
        self.assertIsNone(decision["target"])
        self.assertIsNone(decision["target"])
        self.assertEqual(decision["status"], "uninstalled")
        self.assertIn("Shared", decision["error"])

    def test_automatic_wrapper_repair_uses_the_unchanged_saved_target(self):

        private = self.tool(self.runtime / "tools/nvim" / self.deps.release_entry("nvim"),
                            "NVIM v0.13.0")
        (self.runtime / "dependencies.json").write_text(json.dumps({
            "selected": {"nvim": self.deps.encode(private)}}))
        wrapper = self.runtime / "commands/nvim"
        self.assertFalse(wrapper.exists())
        self.deps.ensure_command("nvim", private)
        self.assertTrue(wrapper.is_file())
        self.assertTrue(command_matches(self.runtime, "nvim", str(private)))

    def test_automatic_wrapper_repair_never_switches_the_saved_target(self):

        old = self.tool(self.runtime / "tools/nvim/old/nvim", "NVIM v0.13.0")
        self.tool(self.runtime / "tools/nvim" / self.deps.release_entry("nvim"),
                  "NVIM v0.13.0")
        (self.runtime / "dependencies.json").write_text(json.dumps({
            "selected": {"nvim": self.deps.encode(old)}}))
        self.deps.ensure_command("nvim", old)
        self.assertTrue(renorm_validation.binding_state(self.deps, "nvim", old)[0])
        other = self.runtime / "tools/nvim" / self.deps.release_entry("nvim")
        self.assertFalse(renorm_validation.binding_state(self.deps, "nvim", other)[0])
        self.assertTrue(command_matches(self.runtime, "nvim", str(old)))

    def test_shared_resolution_does_not_fall_through_an_incompatible_first_match(self):
        first = self.tool(self.home / "first/rg", "ripgrep 16.0.0")
        second = self.home / "second/rg"
        second.parent.mkdir(parents=True, exist_ok=True)
        second.write_text("#!/bin/sh\n"
                          "case \"$1\" in --version) echo 'ripgrep 16.0.0' ;; "
                          "--help) echo '--files --json' ;; esac\n")
        second.chmod(0o755)
        self.deps.base_path = [first.parent, second.parent]
        self.deps.names = ["rg"]
        self.deps.libraries = {}
        with redirect_stdout(io.StringIO()):
            selected = self.deps.scan(policies={"rg": "shared"})
        self.assertNotIn("rg", selected)

    def test_shared_resolution_excludes_aliases_into_the_private_runtime(self):
        private = self.tool(self.runtime / "tools/nvim" / self.deps.release_entry("nvim"),
                            "NVIM v0.13.0")
        alias = self.public / "nvim"
        alias.parent.mkdir(parents=True, exist_ok=True)
        alias.symlink_to(private)
        write_selection(self.runtime, {}, {"overrides": {}}, {
            "schema": 3, "selected": {},
            "releases": {"nvim": self.deps.releases["nvim"]["sha256"]},
            "verified": {"nvim": renorm_deps.signature(private)}})
        self.deps.base_path = [self.public]
        self.deps.names = ["nvim"]
        self.deps.libraries = {}
        with patch.object(self.deps, "verify"), redirect_stdout(io.StringIO()):
            selected = self.deps.scan(policies={"nvim": "shared"})
        self.assertNotIn("nvim", selected)

    def test_missing_wrapper_is_regenerated_without_reinstalling(self):
        target = self.tool(self.runtime / "tools/nvim" / self.deps.release_entry("nvim"),
                           "NVIM v0.13.0")
        wrapper = self.runtime / "commands/nvim"
        self.assertFalse(wrapper.exists())
        self.deps.ensure_command("nvim", target)
        self.assertTrue(wrapper.is_file())
        self.assertTrue(os.access(wrapper, os.X_OK))
        self.assertTrue(command_matches(self.runtime, "nvim", str(target)))

    def test_reject_bad_release_hash_before_installing_member(self):
        self.deps.releases["typst"] = {"url": "https://example.invalid/typst", "sha256": "0" * 64}
        target = self.home / "candidate"
        with patch("renorm_deps.urllib.request.urlopen", return_value=io.BytesIO(b"bad archive")):
            with self.assertRaisesRegex(RuntimeError, "Checksum mismatch"):
                self.deps.unpack("typst", target)
        self.assertEqual(list(target.iterdir()), [])

    def test_release_unpack_preserves_notices_alongside_tool(self):
        files = {"release/termpdf": b"binary", "release/LICENSE": b"upstream license"}
        notice = "termpdf-PDFIUM-NOTICES.txt"
        for zipped in (False, True):
            with self.subTest(zipped=zipped):
                archive = self.home / f"archive-{zipped}"
                target = self.home / f"installed-{zipped}"
                if zipped:
                    with zipfile.ZipFile(archive, "w") as output:
                        for member, data in files.items():
                            output.writestr(member, data)
                else:
                    with tarfile.open(archive, "w") as output:
                        for member, data in files.items():
                            info = tarfile.TarInfo(member)
                            info.size = len(data)
                            output.addfile(info, io.BytesIO(data))
                self.deps.releases["termpdf"] = {
                    "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                    "members": list(files), "zip": zipped, "notice": notice,
                }
                with patch.object(self.deps, "check", return_value=(True, None)), \
                        patch.object(self.deps, "verify"):
                    entry = self.deps.unpack("termpdf", target, archive)
                self.assertEqual(entry.read_bytes(), files["release/termpdf"])
                self.assertEqual((target / "LICENSE").read_bytes(), files["release/LICENSE"])
                self.assertEqual((target / notice).read_bytes(), (ROOT / "deps" / notice).read_bytes())

    def test_release_unpack_strips_top_level_and_preserves_nested_licenses(self):
        files = {
            "release/termpdf": b"binary",
            "release/libpdfium.so": b"pdfium",
            "release/LICENSE": b"upstream license",
            "release/README.md": b"readme",
            "release/pdfium-licenses/LICENSE": b"pdfium license",
        }
        archive = self.home / "strip-archive"
        with tarfile.open(archive, "w") as output:
            for member, data in files.items():
                info = tarfile.TarInfo(member)
                info.size = len(data)
                output.addfile(info, io.BytesIO(data))
        target = self.home / "strip-installed"
        notice = "termpdf-PDFIUM-NOTICES.txt"
        self.deps.releases["termpdf"] = {
            "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "strip": "release", "members": ["termpdf"], "notice": notice,
        }
        with patch.object(self.deps, "check", return_value=("unavailable", "")), \
                patch.object(self.deps, "verify"):
            entry = self.deps.unpack("termpdf", target, archive)
        self.assertEqual(entry, target / "termpdf")
        self.assertEqual(entry.read_bytes(), files["release/termpdf"])
        self.assertEqual((target / "libpdfium.so").read_bytes(), files["release/libpdfium.so"])
        self.assertEqual((target / "pdfium-licenses/LICENSE").read_bytes(),
                         files["release/pdfium-licenses/LICENSE"])
        self.assertTrue((target / "README.md").is_file())
        self.assertEqual((target / notice).read_bytes(), (ROOT / "deps" / notice).read_bytes())

    def test_termpdf_control_socket_is_an_optional_capability(self):
        def termpdf(path, help_text):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"#!/bin/sh\ncase \"$1\" in\n"
                            f"  --version) exit 2 ;;\n"
                            f"  --help) printf '%s\\n' '{help_text}' ;;\n"
                            f"esac\n")
            path.chmod(0o755)
            return path

        old = termpdf(self.public / "termpdf", "--watch --force-kitty")
        self.assertEqual(self.deps.check("termpdf", old), ("unavailable", ""))
        self.assertFalse(self.deps.capability("termpdf", "control_socket", old))

        current = termpdf(self.runtime / "tools/termpdf/termpdf",
                          "--watch --force-kitty --control-socket")
        self.assertTrue(self.deps.capability("termpdf", "control_socket", current))

    def test_termpdf_manifest_pins_the_verified_official_release(self):
        releases = json.loads((ROOT / "deps/tools.json").read_text())
        expected = {
            "linux-x86_64": (
                "termpdf-0.6.0-x86_64-unknown-linux-gnu.tar.gz",
                "72ee93bdc4f487e640751fa904f74d1deb45e16072305d999f66433f0a007d43",
                "termpdf-0.6.0-x86_64-unknown-linux-gnu",
                ["termpdf", "libpdfium.so", "LICENSE", "README.md"],
            ),
            "darwin-arm64": (
                "termpdf-0.6.0-aarch64-apple-darwin.tar.gz",
                "44f3dff7e693a510828f50bac06dca9f9fe4919dd6f823d6afe3b45bcf2d885f",
                "termpdf-0.6.0-aarch64-apple-darwin",
                ["termpdf", "libpdfium.dylib", "LICENSE", "README.md"],
            ),
        }
        for target, (archive, digest, strip, members) in expected.items():
            entry = next(item for item in releases[target] if item["name"] == "termpdf")
            self.assertTrue(entry["url"].endswith(
                "NiJingzhe/TermPDF/releases/download/v0.6.0/" + archive))
            self.assertEqual(entry["sha256"], digest)
            self.assertEqual(entry["strip"], strip)
            self.assertEqual(entry["members"], members)
            self.assertEqual(entry["notice"], "termpdf-PDFIUM-NOTICES.txt")
        notice = (ROOT / "deps/termpdf-PDFIUM-NOTICES.txt").read_text()
        self.assertIn("TermPDF v0.6.0", notice.splitlines()[0])
        self.assertIn("bblanchon/pdfium-binaries/releases/tag/chromium/7789", notice)
        self.assertIn("4b0db9ce4d3681b911d13692a48d01c833e2a91b46d156fdff95494aa86553dc", notice)
        self.assertIn("cb8e259f914dda33f8930751e9a70afd3168893a569f7e59d34d29c4bc5701c3", notice)

    def test_runtime_swap_failure_restores_previous_runtime(self):
        (self.runtime / "marker").write_text("previous")
        rename = Path.rename

        def fail_candidate(path, target):
            if path.parent.name.startswith(".candidate-") and path.name == "runtime":
                raise OSError("mock swap failure")
            return rename(path, target)

        with patch.object(app, "DATA", self.home), patch.object(app, "RUNTIME_DATA", self.runtime), \
                patch.object(app, "editor_check"), patch.object(Path, "rename", fail_candidate):
            with self.assertRaisesRegex(OSError, "mock swap failure"):
                app.setup_runtime(self.deps, {}, {}, {"default": "private"}, True)
        self.assertEqual((self.runtime / "marker").read_text(), "previous")
        self.assertEqual(list(self.home.glob(".candidate-*")), [])

    def test_install_rolls_back_after_deployment_record_write_fails(self):
        marker = self.runtime / "marker"
        marker.write_text("previous")
        manifest = self.home / "deployment.json"
        manifest.write_text("{}")
        manifest.chmod(0o600)
        entry = self.public / "renorm"
        target = self.home / "checkout/bin/renorm"
        options = SimpleNamespace(dry_run=False, local=True, archives=None, pilot=True)
        with patch.multiple(app, DATA=self.home, RUNTIME_DATA=self.runtime,
                            MANIFEST=manifest, STATE=self.home), \
                patch.object(app.renorm_config, "legacy_evidence", return_value=False), \
                patch.object(app, "paths", return_value={entry: target}), \
                patch.object(app, "dependency_plan", return_value=(self.deps, {}, {}, {})), \
                patch.object(app, "run", return_value=SimpleNamespace(stdout="candidate")), \
                patch.object(app, "editor_check"), \
                patch.object(app, "replace_file", side_effect=OSError("record write failed")), \
                redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(OSError, "record write failed"):
                app.install(options)
        self.assertEqual(marker.read_text(), "previous")
        self.assertEqual(list(self.runtime.iterdir()), [marker])
        self.assertEqual(manifest.read_text(), "{}")
        self.assertFalse(entry.is_symlink())
        self.assertEqual(list(self.home.glob(".candidate-*")), [])

    def shell_home(self, name, shell="bash", zdotdir=None):
        home = self.home / name
        home.mkdir(parents=True, exist_ok=True)
        values = {"SHELL": shell, "ZDOTDIR": zdotdir or ""}
        return home, patch.object(app, "HOME", home), patch.dict(os.environ, values, clear=False)

    def install_hooks(self, current=None):
        with ExitStack() as rollback:
            records = app.install_shell_hooks(rollback, current or {})
            rollback.pop_all()
        return records

    def test_shell_hooks_integrate_bash_zsh_both_and_missing_default_files(self):
        # Existing Bash rc: integrate rc and the login startup file in Bash order.
        home, home_patch, env_patch = self.shell_home("bash-only", "bash")
        with home_patch, env_patch:
            bashrc = home / ".bashrc"
            initial = b"# user bashrc"
            bashrc.write_bytes(initial)
            records = self.install_hooks()
            self.assertEqual(bashrc.read_bytes(), initial + b"\n" + app.BASH_HOOK)
            profile = home / ".profile"
            self.assertEqual(profile.read_bytes(), app.BASH_HOOK)
            self.assertEqual([item["path"] for item in records],
                             [str(bashrc.resolve()), str(profile.resolve())])
            self.assertTrue(all(item["shell"] == "bash" for item in records))
            by_path = {item["path"]: item for item in records}
            self.assertFalse(by_path[str(bashrc.resolve())]["created"])
            self.assertTrue(by_path[str(profile.resolve())]["created"])
            # Reinstalling with the recorded ownership is idempotent.
            before = (bashrc.read_bytes(), profile.read_bytes())
            again = self.install_hooks({"shell_hooks": records})
            self.assertEqual((bashrc.read_bytes(), profile.read_bytes()), before)
            self.assertEqual(again, records)

        # Existing Zsh rc only.
        home, home_patch, env_patch = self.shell_home("zsh-only", "zsh")
        with home_patch, env_patch:
            zshrc = home / ".zshrc"
            zshrc.write_bytes(b"# user zshrc\n")
            records = self.install_hooks()
            self.assertEqual(zshrc.read_bytes(),
                             b"# user zshrc\n" + app.ZSH_HOOK)
            self.assertEqual([item["shell"] for item in records], ["zsh"])
            self.assertFalse((home / ".bashrc").exists())

        # Both rc files exist: integrate both shells.
        home, home_patch, env_patch = self.shell_home("both", "bash")
        with home_patch, env_patch:
            (home / ".bashrc").write_text("# bash\n")
            (home / ".zshrc").write_text("# zsh\n")
            records = self.install_hooks()
            self.assertEqual({item["shell"] for item in records}, {"bash", "zsh"})
            self.assertIn(app.BASH_HOOK, (home / ".bashrc").read_bytes())
            self.assertIn(app.ZSH_HOOK, (home / ".zshrc").read_bytes())

        # Missing startup file for the default shell is created on demand.
        home, home_patch, env_patch = self.shell_home("bash-default", "bash")
        with home_patch, env_patch:
            records = self.install_hooks()
            self.assertTrue((home / ".bashrc").is_file())
            self.assertTrue((home / ".profile").is_file())
            self.assertEqual({item["path"] for item in records},
                             {str((home / ".bashrc").resolve()),
                              str((home / ".profile").resolve())})
            self.assertTrue(all(item["created"] for item in records))
            self.assertFalse((home / ".zshrc").exists())

        # Zsh respects ZDOTDIR when creating or integrating .zshrc.
        zdot = self.home / "zdot"
        zdot.mkdir()
        home, home_patch, env_patch = self.shell_home("zsh-zdot", "zsh", str(zdot))
        with home_patch, env_patch:
            records = self.install_hooks()
            self.assertTrue((zdot / ".zshrc").read_bytes().endswith(app.ZSH_HOOK))
            self.assertFalse((home / ".zshrc").exists())
            self.assertEqual([item["path"] for item in records],
                             [str((zdot / ".zshrc").resolve())])
            with patch("sys.stdout", new=io.StringIO()):
                app.remove_shell_hooks(records, False)
            self.assertFalse((zdot / ".zshrc").exists())

        # Existing Bash login file is preferred in Bash's startup order.
        home, home_patch, env_patch = self.shell_home("bash-login-order", "bash")
        with home_patch, env_patch:
            (home / ".bash_profile").write_text("# profile\n")
            (home / ".profile").write_text("# posix profile\n")
            records = self.install_hooks()
            self.assertIn(app.BASH_HOOK, (home / ".bash_profile").read_bytes())
            self.assertNotIn(app.BASH_HOOK, (home / ".profile").read_bytes())

    def test_shell_hook_loading_is_guarded_and_login_rule_avoids_duplicates(self):
        home, home_patch, env_patch = self.shell_home("login-load", "bash")
        with home_patch, env_patch:
            config = self.home / "xdg"
            init = config / "renormterm/shell/init.bash"
            init.parent.mkdir(parents=True)
            marker = self.home / "loaded"
            init.write_text(f'printf "%s\\n" loaded >> "{marker}"\n')
            profile = home / ".profile"
            profile.write_text(
                'if [ -n "$BASH_VERSION" ] && [ -f "$HOME/.bashrc" ]; then\n'
                '    . "$HOME/.bashrc"\n'
                'fi\n')
            (home / ".bashrc").write_text("# user rc\n")
            self.install_hooks()
            result = subprocess.run(
                ["bash", "--noprofile", "--norc", "-c", '. "$HOME/.profile"'],
                env=dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(config)),
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(marker.read_text(), "loaded\n")

    def test_shell_hook_removal_preserves_user_modified_and_manual_hooks(self):
        home, home_patch, env_patch = self.shell_home("modified", "bash")
        with home_patch, env_patch:
            bashrc = home / ".bashrc"
            bashrc.write_bytes(b"before\n")
            records = self.install_hooks()
            profile = home / ".profile"
            # User modifies the installer hook: leave the file untouched.
            modified = bashrc.read_bytes().replace(b"__RENORM_SHELL_HOOK_LOADED",
                                                   b"__USER_EDITED")
            bashrc.write_bytes(modified)
            with patch("sys.stdout", new=io.StringIO()):
                app.remove_shell_hooks(records, False)
            self.assertEqual(bashrc.read_bytes(), modified)
            self.assertFalse(profile.exists())
            # A modified marker also prevents duplicate insertion on reinstall.
            self.assertIn(b"# RenormTerm\n", bashrc.read_bytes())
            before = bashrc.read_bytes()
            self.install_hooks({"shell_hooks": [item for item in records
                                                if item["path"] == str(bashrc.resolve())]})
            self.assertEqual(bashrc.read_bytes(), before)

        # Manually added hooks without ownership are protected and not claimed.
        home, home_patch, env_patch = self.shell_home("manual", "zsh")
        with home_patch, env_patch:
            zshrc = home / ".zshrc"
            zshrc.write_bytes(b"user\n" + app.ZSH_HOOK)
            records = self.install_hooks()
            self.assertEqual(records, [])
            self.assertEqual(zshrc.read_bytes(), b"user\n" + app.ZSH_HOOK)
            app.remove_shell_hooks([], False)
            self.assertEqual(zshrc.read_bytes(), b"user\n" + app.ZSH_HOOK)

    def test_shell_hook_removal_preserves_startup_file_replaced_by_symlink(self):
        for name, shell, filename in (("bash-symlink", "bash", ".bashrc"),
                                      ("zsh-symlink", "zsh", ".zshrc")):
            with self.subTest(shell=shell):
                home, home_patch, env_patch = self.shell_home(name, shell)
                with home_patch, env_patch:
                    startup = home / filename
                    startup.write_text("user\n")
                    records = self.install_hooks()
                    record = next(item for item in records
                                  if item["path"] == str(startup.resolve()))
                    installed = startup.read_bytes()
                    target = self.home / f"{name}-target"
                    target.write_bytes(installed)
                    startup.unlink()
                    startup.symlink_to(target)
                    actions = app.shell_hook_removal_plan([record])
                    self.assertEqual(actions[0]["action"], "keep")
                    self.assertIn("symlink", actions[0]["reason"])
                    with patch("sys.stdout", new=io.StringIO()):
                        app.remove_shell_hooks([record], False)
                    self.assertTrue(startup.is_symlink())
                    self.assertEqual(startup.readlink(), target)
                    self.assertEqual(target.read_bytes(), installed)

    def test_shell_hook_removal_handles_legacy_records_and_created_files(self):
        home, home_patch, env_patch = self.shell_home("legacy", "bash")
        with home_patch, env_patch:
            bashrc = home / ".bashrc"
            bashrc.write_bytes(b"export USER=1\n" + app.LEGACY_BASH_HOOK + b"# tail\n")
            current = {"bash_hook": {
                "path": str(bashrc.resolve()), "separator": False, "created": False}}
            records = app.shell_hook_records(current)
            self.assertEqual(records[0]["shell"], "bash")
            with patch("sys.stdout", new=io.StringIO()):
                app.remove_shell_hooks(records, True)
            self.assertIn(app.LEGACY_BASH_HOOK, bashrc.read_bytes())
            with patch("sys.stdout", new=io.StringIO()):
                app.remove_shell_hooks(records, False)
            self.assertEqual(bashrc.read_bytes(), b"export USER=1\n# tail\n")

        # Installer-created startup files are removed only when no user content remains.
        home, home_patch, env_patch = self.shell_home("created", "bash")
        with home_patch, env_patch:
            records = self.install_hooks()
            bashrc = home / ".bashrc"
            profile = home / ".profile"
            with patch("sys.stdout", new=io.StringIO()):
                app.remove_shell_hooks(records, False)
            self.assertFalse(bashrc.exists())
            self.assertFalse(profile.exists())
            records = self.install_hooks()
            with profile.open("ab") as stream:
                stream.write(b"export USER_CONTENT=1\n")
            with patch("sys.stdout", new=io.StringIO()):
                app.remove_shell_hooks(records, False)
            self.assertFalse(bashrc.exists())
            self.assertTrue(profile.is_file())
            self.assertEqual(profile.read_bytes(), b"export USER_CONTENT=1\n")

    def test_apt_probe_missing_is_unavailable(self):
        with patch("renorm_deps.probe", side_effect=FileNotFoundError):
            self.assertFalse(self.deps._apt_available("tool", "tool"))

    def test_dependency_backend_never_provisions_shared_software(self):
        deps = SimpleNamespace(
            brew={}, packages={"gh": "gh"}, releases={"gh": {"url": "fixture"}},
            shared_destination=lambda name: self.home / ".local/opt" / name,
            accepts_version=lambda name, version: True,
            apt_available=lambda name, package: True,
        )
        with patch.object(app.host, "DARWIN", False), patch.object(app.host, "LINUX", True):
            self.assertEqual(app.dependency_backend(deps, "gh", "gh", deps.releases["gh"],
                                                    "private"), "private")
            self.assertEqual(app.dependency_backend(deps, "gh", "gh", deps.releases["gh"],
                                                    "shared"), "manual")
            self.assertEqual(app.dependency_backend(deps, "rg", "rg", None, "shared"), "manual")

    def test_private_policy_never_falls_back_to_a_shared_backend(self):
        deps = SimpleNamespace(
            brew={"rg": "ripgrep"}, packages={}, releases={},
            shared_destination=lambda name: self.home / ".local/opt" / name,
            accepts_version=lambda name, version: True,
            apt_available=lambda name, package: True,
        )
        with patch.object(app.host, "DARWIN", True), patch.object(app.host, "LINUX", False):
            self.assertEqual(app.dependency_backend(deps, "rg", "rg", None, "private"), "manual")
        with patch.object(app.host, "DARWIN", False), patch.object(app.host, "LINUX", True):
            self.assertEqual(app.dependency_backend(deps, "rg", "rg", None, "private"), "manual")

    def test_macos_auto_prefers_private_and_shared_policy_keeps_external(self):
        shared = self.public / "gh"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text("#!/bin/sh\n"
                          "case \"$1\" in --version) echo 2.106.0 ;; "
                          "*) exit 0 ;; esac\n")
        shared.chmod(0o755)
        private = self.runtime / "tools/gh" / self.deps.release_entry("gh")
        private.parent.mkdir(parents=True, exist_ok=True)
        private.write_text("#!/bin/sh\n"
                           "case \"$1\" in --version) echo 2.106.0 ;; "
                           "*) exit 0 ;; esac\n")
        private.chmod(0o755)
        write_selection(self.runtime, {}, {"overrides": {}}, {
            "schema": 3, "selected": {},
            "releases": {"gh": self.deps.releases["gh"]["sha256"]},
            "verified": {"gh": renorm_deps.signature(private)}})
        self.deps.base_path = [self.public]
        self.deps.names = ["gh"]
        self.deps.libraries = {}
        with patch.object(app.host, "DARWIN", True), patch.object(app.host, "LINUX", False), \
                patch.object(self.deps, "verify"):
            self.assertIn("gh", self.deps.releases)
            selected = self.deps.scan()
            self.assertEqual(selected["gh"], private)
            selected = self.deps.scan(policies={"gh": "shared"})
            self.assertEqual(selected["gh"], shared)

    def test_mason_shared_compatibility_and_versions_are_independent(self):

        self.deps.base_path = [self.public]
        self.tool(self.public / "pyright-langserver", "pyright 9.9.9")
        self.tool(self.public / "pyright", "pyright 9.9.9")
        decision = self.deps.resolve("pyright", policy="shared")
        self.assertEqual(decision["status"], "compatible")
        self.assertEqual(decision["target"], self.public / "pyright-langserver")

        package = self.runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        private = self.mason_binary("pyright", "1.1.414")
        self.own_mason("pyright", "1.1.414")
        presence = self.deps.mason_presence("pyright")
        self.assertEqual(presence["private"], private)
        self.assertEqual(presence["version"], "1.1.414")
        self.assertEqual(self.deps.mason_provider("pyright", "private")["provider"], "private")

        (self.public / "pyright").write_text("#!/bin/sh\nexit 1\n")
        (self.public / "pyright").chmod(0o755)
        self.assertEqual(self.deps.resolve("pyright", policy="shared")["status"],
                         "incompatible")
        private.unlink()
        (package / "pyright-langserver").unlink()
        self.assertIsNone(self.deps.mason_presence("pyright")["private"])
        self.assertTrue(self.deps.mason_provider("pyright", "private")["install"])

    def test_mason_shared_resolution_uses_first_installation(self):

        package = self.runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        self.mason_binary("pyright", "1.1.414")
        self.own_mason("pyright", "1.1.414")
        first = self.home / "first"
        second = self.home / "second"
        self.tool(first / "pyright-langserver", "pyright 9.9.9")
        self.tool(first / "pyright", "pyright 9.9.9")
        self.tool(second / "pyright-langserver", "pyright 8.8.8")
        self.tool(second / "pyright", "pyright 8.8.8")
        self.deps.base_path = [first, second]

        self.assertEqual(self.deps.mason_provider("pyright", "shared")["target"],
                         str(first / "pyright-langserver"))
        self.assertEqual(self.deps.mason_provider("pyright", "private")["provider"], "private")

        for path in first.iterdir():
            path.write_text("#!/bin/sh\nexit 1\n")
            path.chmod(0o755)
        provider = self.deps.mason_provider("pyright", "shared")
        self.assertIsNone(provider["provider"])
        self.assertIn("first", provider["reason"])

    def test_mason_shared_provider_is_restored_when_compatible_again(self):

        package = self.runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        self.mason_binary("pyright", "1.1.414")
        self.own_mason("pyright", "1.1.414")
        shared = self.home / "shared"
        self.tool(shared / "pyright-langserver", "pyright 9.9.9")
        self.tool(shared / "pyright", "pyright 9.9.9")
        self.deps.base_path = [shared]
        self.assertEqual(self.deps.mason_provider("pyright", "shared")["provider"], "shared")
        for path in shared.iterdir():
            path.write_text("#!/bin/sh\nexit 1\n")
            path.chmod(0o755)
        self.assertIsNone(self.deps.mason_provider("pyright", "shared")["provider"])
        self.tool(shared / "pyright-langserver", "pyright 9.9.9")
        self.tool(shared / "pyright", "pyright 9.9.9")
        self.assertEqual(self.deps.mason_provider("pyright", "shared")["provider"], "shared")

    def test_mason_resolution_reuses_behavioral_cache_and_rechecks_on_change(self):
        shared = self.tool(self.public / "pyright-langserver", "pyright 9.9.9")
        self.tool(self.public / "pyright", "pyright 9.9.9")
        self.deps.base_path = [self.public]
        calls = []
        original = self.deps.external_mason_probe

        def probe(name, path):
            calls.append(path)
            return original(name, path)

        with patch.object(self.deps, "external_mason_probe", side_effect=probe):
            first = self.deps.resolve("pyright", policy="shared")
            second = self.deps.resolve("pyright", policy="shared")
            self.assertEqual(first["provider"], "shared")
            self.assertEqual(first["target"], shared)
            self.assertEqual(first["status"], "compatible")
            self.assertEqual(second["provider"], "shared")
            self.assertEqual(second["target"], shared)
            self.assertEqual(len(calls), 1)
            shared.write_text(shared.read_text() + "# changed\n")
            shared.chmod(0o755)
            third = self.deps.resolve("pyright", policy="shared")
        self.assertEqual(third["provider"], "shared")
        self.assertEqual(len(calls), 2)

    def test_private_mason_resolution_does_not_probe_shared_candidate(self):
        package = self.runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        private = self.mason_binary("pyright", "1.1.414")
        self.own_mason("pyright", "1.1.414")
        self.tool(self.public / "pyright-langserver", "pyright 9.9.9")
        self.tool(self.public / "pyright", "pyright 9.9.9")
        self.deps.base_path = [self.public]
        with patch.object(self.deps, "external_mason_probe",
                          side_effect=AssertionError("shared probe must not run")):
            decision = self.deps.resolve("pyright", policy="private")
        self.assertEqual(decision["provider"], "private")
        self.assertEqual(decision["target"], private)

    def test_mason_retargeted_symlink_is_rejected(self):
        link = self.mason_binary("pyright", "1.1.414")
        self.own_mason("pyright", "1.1.414")
        self.assertEqual(self.deps.resolve("pyright", policy="private")["status"],
                         "compatible")
        outside = self.tool(self.home / "outside/pyright-langserver", "pyright 1.1.414")
        link.unlink()
        link.symlink_to(outside)
        decision = self.deps.resolve("pyright", policy="private")
        self.assertIsNone(decision["target"])
        self.assertEqual(decision["status"], "incompatible")
        self.assertIn("outside its installation", decision["error"])

    def test_mason_first_candidate_probe_error_does_not_advance(self):

        first = self.home / "first"
        second = self.home / "second"
        self.tool(first / "pyright-langserver", "pyright 9.9.9")
        self.tool(first / "pyright", "pyright 9.9.9")
        self.tool(second / "pyright-langserver", "pyright 8.8.8")
        self.tool(second / "pyright", "pyright 8.8.8")
        self.deps.base_path = [first, second]
        with self.deps.observation(), patch.object(
                self.deps, "external_mason_probe",
                side_effect=[RuntimeError("probe failed"), ("pyright 8.8.8", True)]):
            self.assertEqual(self.deps.mason_provider("pyright", "shared")["provider"],
                             None)
        self.assertEqual(self.deps.mason_provider("pyright", "shared")["target"], None)

    def test_clangd_versioned_candidate_and_explicit_path_are_validated(self):

        old = self.tool(self.public / "clangd", "clangd version 20.1.0")
        good = self.tool(self.home / "system/clangd-22", "Ubuntu clangd version 22.1.0")
        older = self.tool(self.home / "system/clangd-21", "clangd version 21.1.0")
        legacy = self.tool(self.home / "system/clangd-19", "clangd version 19.1.0")
        private = self.mason_binary("clangd", "clangd version 23.1.0")
        self.own_mason("clangd", "23.1.0")
        self.deps.base_path = []
        calls = []

        def run(argv, env, *, timeout, cwd=None):
            binary, argument = argv[:2]
            calls.append((binary, argument))
            if argument == "--version":
                return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
            entry = Path(argument.removeprefix("--check="))
            commands = json.loads((cwd / "compile_commands.json").read_text())
            self.assertEqual({Path(command["file"]).suffix for command in commands}, {".c", ".cpp"})
            self.assertTrue(entry.is_file())
            return SimpleNamespace(returncode=0, stdout="All checks completed, 0 errors")

        with patch("renorm_deps.host.DARWIN", False), patch("renorm_deps.host.LINUX", True), \
                patch.object(Path, "glob", return_value=[older, good]), \
                patch("renorm_deps.probe", side_effect=run), self.deps.observation():
            self.assertEqual(self.deps.mason_provider("clangd", "shared")["target"], str(good))
            self.assertEqual(self.deps.mason_provider("clangd", "private")["provider"], "private")
            self.assertEqual(self.deps.resolve("clangd", policy="shared")["target"], good)
            self.assertTrue(self.deps.candidate_evidence("clangd", old)["ok"])
            self.assertEqual(self.deps.mason_presence("clangd")["private"], private)
            with patch.object(Path, "glob", return_value=[legacy]):
                self.assertEqual(list(self.deps._clangd_paths([])), [legacy])
        self.assertGreaterEqual(sum(binary == good for binary, _ in calls), 1)
        self.assertFalse(any(binary == older for binary, _ in calls))

    def test_tree_sitter_uses_abi_interface_without_version_floor(self):
        compatible = self.home / "tree-sitter-old"
        compatible.write_text(
            "#!/bin/sh\ncase \"$1\" in\n"
            "  --version) printf '%s\\n' 'tree-sitter 0.25.0' ;;\n"
            "  generate) printf '%s\\n' '      --abi <VERSION>' ;;\n"
            "esac\n")
        compatible.chmod(0o755)
        incompatible = self.home / "tree-sitter-no-abi"
        incompatible.write_text(
            "#!/bin/sh\ncase \"$1\" in\n"
            "  --version) printf '%s\\n' 'tree-sitter 0.25.0' ;;\n"
            "  generate) printf '%s\\n' '      --output <DIRECTORY>' ;;\n"
            "esac\n")
        incompatible.chmod(0o755)
        self.assertEqual(self.deps.check("tree-sitter", compatible), ("tree-sitter 0.25.0", ""))
        version, error = self.deps.check("tree-sitter", incompatible)
        self.assertEqual(version, "tree-sitter 0.25.0")
        self.assertIn("--abi", error)

    def test_clangd_rejects_an_unproven_candidate_and_rechecks_next_request(self):

        shared = self.tool(self.public / "clangd", "clangd version 22.1.0")
        self.deps.base_path = [self.public]
        version = SimpleNamespace(returncode=0, stdout="clangd version 22.1.0")
        bogus = SimpleNamespace(returncode=0, stdout="clangd version 22.1.0")
        timed_out = subprocess.TimeoutExpired(shared, 2)
        with patch.object(self.deps, "_clangd_paths", side_effect=lambda paths: paths), \
                patch("renorm_deps.probe", side_effect=[version, bogus, version, timed_out]):
            with self.deps.observation():
                private = self.deps.mason_provider("clangd", "private")
                self.assertIsNone(private["provider"])
                self.assertTrue(private["install"])
                self.assertIsNone(self.deps.mason_provider("clangd", "shared")["provider"])
            self.assertFalse(self.deps.candidate_evidence("clangd", shared)["ok"])

    def test_shared_policy_never_falls_back_to_a_private_release(self):

        method = app.dependency_backend(self.deps, "gh", "gh",
                                        self.deps.releases["gh"], "shared")
        self.assertEqual(method, "manual")

    def test_shared_availability_stops_at_the_first_incompatible_candidate(self):

        bad = self.tool(self.home / "first/gh", "gh 2.106.0")
        self.tool(self.home / "later/gh", "gh 2.106.0")
        self.deps.base_path = [bad.parent, self.home / "later"]
        probed = []
        def evidence(_deps, name, path, **options):
            probed.append(Path(path))
            return {"ok": False, "version": "2.106.0",
                    "error": "behavioral check failed", "unverified": False}
        with patch.object(renorm_validation, "probe_candidate", side_effect=evidence):
            decision = self.deps.resolve("gh", policy="shared", recheck=True)
        self.assertEqual(decision["status"], "incompatible")
        self.assertIn("takes precedence", decision["error"])
        self.assertEqual(decision["candidates"][0]["path"], bad)
        self.assertEqual(probed, [bad])

    def test_nvim_baseline_requires_013_or_newer(self):
        self.assertFalse(self.deps.accepts_version("nvim", "NVIM v0.12.6"))
        self.assertTrue(self.deps.accepts_version("nvim", "NVIM v0.13.0"))

    def test_nvim_behavior_check_requires_supported_autocmd_events(self):
        calls = []

        def probe(args, *unused, **kwargs):
            calls.append(args)
            unsupported = any("OptionSet" in str(item) for item in args)
            return SimpleNamespace(returncode=1 if unsupported else 0, stdout="")

        with patch("renorm_deps.probe", side_effect=probe):
            with self.assertRaises(RuntimeError):
                self.deps.verify("nvim", Path("/fake/nvim"))
        self.assertTrue(any("OptionSet" in " ".join(map(str, args)) for args in calls))

    def test_shared_availability_runs_behavioral_verification(self):

        candidate = self.tool(self.home / "shared/nvim", "NVIM v0.13.0")
        self.deps.base_path = [candidate.parent]
        with patch.object(renorm_validation, "probe_candidate",
                          return_value={"ok": False, "version": "NVIM v0.13.0",
                                        "error": "behavior new Lua API unavailable",
                                        "unverified": False}):
            decision = self.deps.resolve("nvim", policy="shared", recheck=True)
        self.assertEqual(decision["status"], "incompatible")
        self.assertIn("Lua API", decision["error"])

    def test_configured_policy_uses_catalog_defaults(self):
        config = {"dependencies": {"overrides": {}}}
        self.assertEqual(self.deps.configured_policy(config, "chktex"), "shared")
        self.assertEqual(self.deps.configured_policy(config, "nvim"), "private")
        config["dependencies"]["overrides"]["chktex"] = "private"
        self.assertEqual(self.deps.configured_policy(config, "chktex"), "private")

    def test_policy_capabilities_match_private_and_shared_backends(self):
        capabilities = self.deps.policy_capabilities("nvim")
        self.assertTrue(capabilities["private"])
        self.assertTrue(capabilities["release"])
        tmux = self.deps.policy_capabilities("tmux")
        self.assertTrue(tmux["shared"])
        self.assertFalse(tmux["private"])
        zellij = self.deps.policy_capabilities("zellij")
        self.assertTrue(zellij["private"])
        self.assertTrue(zellij["shared"])

    def test_no_shared_provisioning_backend(self):
        deps = SimpleNamespace(
            brew={"nvim": "neovim", "rg": "ripgrep"}, packages={}, releases={"nvim": {"url": "fixture"}},
            shared_destination=lambda name: self.home / ".local/opt" / name,
            accepts_version=lambda name, version: True,
            apt_available=lambda name, package: False,
        )
        with patch.object(app.host, "DARWIN", True), patch.object(app.host, "LINUX", False):
            self.assertEqual(app.dependency_backend(deps, "nvim", "neovim", deps.releases["nvim"],
                                                    "shared"), "manual")
            self.assertEqual(app.dependency_backend(deps, "nvim", "neovim", deps.releases["nvim"],
                                                    "private"), "private")
            self.assertEqual(app.dependency_backend(deps, "rg", "rg", None,
                                                    "shared"), "manual")



    def test_pandoc_manifest_requires_office_readers_and_typst(self):
        releases = json.loads((ROOT / "deps/tools.json").read_text())
        expected = {
            "linux-x86_64": ("pandoc-3.14-linux-amd64.tar.gz", "pandoc-3.14/bin/pandoc"),
            "darwin-arm64": ("pandoc-3.14-arm64-macOS.zip", "pandoc-3.14-arm64/bin/pandoc"),
        }
        for target, (archive, member) in expected.items():
            entry = next(item for item in releases[target] if item["name"] == "pandoc")
            self.assertTrue(entry["url"].endswith(archive))
            self.assertRegex(entry["sha256"], r"^[0-9a-f]{64}$")
            self.assertEqual(entry["members"], [member])
            self.assertEqual(entry["notice"], "pandoc-NOTICES.txt")
            self.assertEqual(entry.get("zip", False), archive.endswith(".zip"))
        requirements = json.loads((ROOT / "deps/compatibility.json").read_text())["pandoc"]
        self.assertEqual(requirements["minimum"], "3.8.3")
        self.assertIn([["--list-input-formats"], ["docx", "pptx", "xlsx", "typst"]], requirements["interfaces"])
        self.assertIn([["--list-output-formats"], ["typst"]], requirements["interfaces"])

    def test_two_component_versions_are_compared(self):
        self.assertTrue(self.deps.accepts_version("pandoc", "pandoc 3.14"))
        self.assertTrue(self.deps.accepts_version("pandoc", "pandoc 3.8.3"))
        self.assertFalse(self.deps.accepts_version("pandoc", "pandoc 3.8.2"))

    def test_pandoc_check_requires_office_readers_and_typst_writer(self):
        path = self.home / "pandoc"
        path.write_text("""#!/bin/sh
case "$1" in
  --version) printf '%s\\n' 'pandoc 3.14' ;;
  --list-input-formats) printf '%s\\n' docx pptx xlsx typst markdown ;;
  --list-output-formats) printf '%s\\n' typst pdf ;;
  *) printf '%s\\n' interface ;;
esac
""")
        path.chmod(0o755)
        self.deps.names = ["pandoc"]
        self.deps.base_path = [path.parent]
        self.deps.libraries = {}
        with patch.object(self.deps, "verify"), redirect_stdout(io.StringIO()):
            selected = self.deps.scan(policies={"pandoc": "shared"})
        self.assertEqual(selected["pandoc"], path)
        path.write_text("""#!/bin/sh
case "$1" in
  --version) printf '%s\\n' 'pandoc 3.14' ;;
  --list-input-formats) printf '%s\\n' docx pptx ;;
  --list-output-formats) printf '%s\\n' typst ;;
esac
""")
        with patch.object(self.deps, "verify"), redirect_stdout(io.StringIO()):
            selected = self.deps.scan(policies={"pandoc": "shared"})
        self.assertNotIn("pandoc", selected)



if __name__ == "__main__":
    unittest.main()
