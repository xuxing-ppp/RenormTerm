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
spec = spec_from_loader("renorm", SourceFileLoader("renorm", str(ROOT / "bin/renorm")))
app = module_from_spec(spec)
sys.modules["renorm"] = app
spec.loader.exec_module(app)
from renorm_deps import Dependencies, shared_cleanup, write_selection
import renorm_brew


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

    def test_observation_does_not_reuse_full_verification(self):
        path = self.tool(self.public / "fixture", "fixture 1.0")
        self.deps.base_path = [self.public]
        self.deps.libraries = {}
        with patch.object(self.deps, "verify") as verify, self.deps.observation():
            for full in (False, True, True):
                selected, _ = self.deps.scan(names=["fixture"], quiet=True, full=full)
                self.assertEqual(selected["fixture"], path)
        self.assertEqual([call.args for call in verify.call_args_list],
                         [("fixture", path), ("fixture", path)])

    def test_reuse_compatible_candidate_and_preserve_update_selection(self):
        old = self.tool(self.public / "nvim", "NVIM v0.10.0")
        shared = self.tool(self.home / "other/nvim", "NVIM v0.12.0")
        private = self.tool(self.runtime / "bin/nvim", "NVIM v0.11.6")
        self.deps.base_path = [old.parent, shared.parent]
        self.deps.names = ["nvim"]
        self.deps.libraries = {}
        with redirect_stdout(io.StringIO()):
            selected, _ = self.deps.scan()
            self.assertEqual(selected["nvim"], shared)
            selected, _ = self.deps.scan({"nvim": self.deps.encode(private)})
            self.assertEqual(selected["nvim"], private)

    def test_selection_is_relocatable_and_does_not_fall_through(self):
        path = self.tool(self.runtime / "bin/typst", "selected")
        write_selection(self.runtime, {"typst": "bin/typst"}, {"policy": {"default": "private"}})
        new_runtime = self.runtime.rename(self.home / "relocated")
        self.tool(self.public / "typst", "other")
        env = dict(os.environ, PATH=f"{new_runtime}/commands:{self.public}:/usr/bin")
        self.assertEqual(subprocess.check_output(["typst"], env=env, text=True).strip(), "selected")
        (new_runtime / path.relative_to(self.runtime)).unlink()
        self.assertNotEqual(subprocess.run(["typst"], env=env, capture_output=True).returncode, 0)

    def test_default_retains_shared_tool_and_replaced_tool_is_ineligible(self):
        with patch.object(self.deps, "unpack", side_effect=lambda n, p: self.tool(p / n, "original")):
            path = self.deps.publish("typst")
        with patch("renorm_deps.os.isatty", return_value=False), redirect_stdout(io.StringIO()):
            shared_cleanup(self.deps, [], False, False, None)
            self.assertEqual(subprocess.check_output([path], text=True).strip(), "original")
            self.tool(path.resolve(), "replacement")
            with self.assertRaisesRegex(RuntimeError, "Shared removal is unavailable"):
                shared_cleanup(self.deps, ["typst"], True, True, None)
        self.assertTrue(path.is_symlink())

    def test_explicit_shared_cleanup_removes_unchanged_bundle(self):
        with patch.object(self.deps, "unpack", side_effect=lambda n, p: self.tool(p / n, "original")):
            path = self.deps.publish("typst")
        entry = path.resolve()
        with redirect_stdout(io.StringIO()):
            shared_cleanup(self.deps, ["typst"], True, False, None)
            self.assertTrue(path.is_symlink())
            shared_cleanup(self.deps, ["typst"], False, True, None)
        self.assertFalse(path.is_symlink())
        self.assertFalse(entry.exists())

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

    def test_termpdf_manifest_pins_the_verified_fork_release(self):
        releases = json.loads((ROOT / "deps/tools.json").read_text())
        expected = {
            "linux-x86_64": (
                "termpdf-0.5.1-renorm.2-x86_64-unknown-linux-gnu.tar.gz",
                "3f8d32ebf852d904b838aac38a91d4b2a0e094fe4ff7a89038bc674b31d75bb2",
                "termpdf-0.5.1-renorm.2-x86_64-unknown-linux-gnu",
            ),
            "darwin-arm64": (
                "termpdf-0.5.1-renorm.2-aarch64-apple-darwin.tar.gz",
                "e5a391dffca1f9c2a28b20ec42fd55965f835e32ebbbd441de5bacfa89e4f433",
                "termpdf-0.5.1-renorm.2-aarch64-apple-darwin",
            ),
        }
        for target, (archive, digest, strip) in expected.items():
            entry = next(item for item in releases[target] if item["name"] == "termpdf")
            self.assertTrue(entry["url"].endswith(archive))
            self.assertEqual(entry["sha256"], digest)
            self.assertEqual(entry["strip"], strip)
            self.assertEqual(entry["members"][0], "termpdf")
            self.assertEqual(entry["notice"], "termpdf-PDFIUM-NOTICES.txt")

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

    def test_bash_hook_only_removes_recorded_installer_block(self):
        shell = self.home / ".bashrc"
        initial = b"# user configuration"
        shell.write_bytes(initial)
        with patch.object(app, "HOME", self.home), redirect_stdout(io.StringIO()):
            with ExitStack() as rollback:
                record = app.install_bash_hook(rollback)
                rollback.pop_all()
            installed = shell.read_bytes()
            app.remove_bash_hook(record, True)
            self.assertEqual(shell.read_bytes(), installed)
            app.remove_bash_hook(record, False)
            self.assertEqual(shell.read_bytes(), initial)
            shell.write_bytes(app.HOOK)
            with ExitStack() as rollback:
                self.assertIsNone(app.install_bash_hook(rollback))
            app.remove_bash_hook(None, False)
            self.assertEqual(shell.read_bytes(), app.HOOK)

    def test_brew_plan_installs_each_missing_formula(self):
        fzf = self.tool(self.public / "fzf", "fzf 0.75.0")
        self.deps.names = ["fzf"]
        self.deps.packages = {"fzf": None}
        self.deps.releases = {}
        self.deps.libraries = {"utf8proc": "fixture"}
        self.deps.brew = {"fzf": "fzf", "utf8proc": "utf8proc"}
        options = SimpleNamespace(mode="auto", dep=[], update=False, local=False, dry_run=False)
        with patch.object(app.host, "DARWIN", True), \
                patch.object(app.renorm_deps, "Dependencies", return_value=self.deps), \
                patch.object(app, "check_multiplexer_switch"), \
                patch.object(self.deps, "scan", return_value=({"utf8proc": None}, set())), \
                patch.object(self.deps, "candidates", return_value=[fzf]), \
                patch.object(self.deps, "check", return_value=("fzf 0.75.0", "")), \
                patch.object(self.deps, "verify"), patch("ctypes.CDLL"), \
                patch.object(renorm_brew, "available", return_value=True), \
                patch.object(renorm_brew, "formula_version", return_value="3.8"), \
                patch.object(renorm_brew, "state", return_value={}), \
                patch.object(renorm_brew, "install") as install, \
                patch.object(sys.stdin, "isatty", return_value=False), redirect_stdout(io.StringIO()):
            _, selected, _, _ = app.dependency_plan(options)
        self.assertEqual([call.args[1] for call in install.call_args_list], ["fzf", "utf8proc"])
        self.assertEqual(selected.get("fzf"), fzf)

    def test_brew_records_only_planned_new_formulae(self):
        before = {"existing": ["1"]}
        after = dict(before, tmux=["3.8"], libevent=["2.1.13"])
        response = SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch.object(renorm_brew, "state", side_effect=[before, after]), \
                patch.object(renorm_brew, "plan", return_value={"tmux", "libevent"}), \
                patch.object(renorm_brew, "run", return_value=response), redirect_stdout(io.StringIO()):
            renorm_brew.install(self.deps, "tmux")
        self.assertEqual(self.deps.records["brew"], {"tmux": ["3.8"], "libevent": ["2.1.13"]})
        self.assertEqual(self.deps.records["transactions"][0]["result"], 0)

    def test_apt_probe_missing_is_unavailable(self):
        with patch("renorm_deps.probe", side_effect=FileNotFoundError):
            self.assertFalse(self.deps._apt_available("tool", "tool"))

    def test_apt_collateral_removal_is_rejected(self):
        self.deps.records["apt"]["tool"] = ["installed", "2", False]
        result = SimpleNamespace(returncode=0, stdout="Reverse Depends:\n  user-package")
        with patch.object(self.deps, "apt_owned", return_value={"tool"}), patch(
                "renorm_deps.probe", return_value=result), patch(
                "renorm_deps.apt_plan", return_value=[["Remv", "tool"], ["Remv", "user-package"]]), patch(
                "renorm_deps.apt_apply") as apply, redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "outside the selected removal"):
                shared_cleanup(self.deps, ["tool"], False, True, None)
            apply.assert_not_called()

    def test_apt_partial_changes_are_recorded(self):
        before = {"user-tool": ["installed", "1", False]}
        after = dict(before, tool=["installed", "2", False], indirect=["installed", "3", True])
        with patch("renorm_deps.package_state", side_effect=[before, after]), patch(
                "renorm_deps.apt_apply", return_value=1):
            with self.assertRaisesRegex(RuntimeError, "APT failed"):
                self.deps.install_apt(["tool"], [["Inst", "tool", "(2"], ["Inst", "indirect", "(3"]])
        self.assertEqual(self.deps.records["apt"], {key: after[key] for key in ("tool", "indirect")})
        self.assertTrue(self.deps.receipt.is_file())

    def test_shared_backend_priority_and_auto_semantics(self):
        deps = SimpleNamespace(
            brew={}, packages={"gh": "gh"}, releases={"gh": {"url": "fixture"}},
            shared_destination=lambda name: self.home / ".local/opt" / name,
            accepts_version=lambda name, version: True,
            apt_available=lambda name, package: True,
        )
        with patch.object(app, "installed_package", return_value=False), \
                patch.object(app.host, "DARWIN", False), patch.object(app.host, "LINUX", True):
            self.assertEqual(app.dependency_backend(deps, "gh", "gh", deps.releases["gh"],
                                                    "auto", set()), "private")
            self.assertEqual(app.dependency_backend(deps, "gh", "gh", deps.releases["gh"],
                                                    "shared", set()), "apt")
            self.assertEqual(app.dependency_backend(deps, "gh", "gh", deps.releases["gh"],
                                                    "private", set()), "private")
            self.assertEqual(app.dependency_backend(deps, "fzf", "fzf", None, "auto", set()), "apt")

        deps.brew = {"fzf": "fzf"}
        with patch.object(app.host, "DARWIN", True), patch.object(app.host, "LINUX", False), \
                patch.object(app.renorm_brew, "available", return_value=True), \
                patch.object(app.renorm_brew, "state", return_value={}), \
                patch.object(app.renorm_brew, "formula_version", return_value="0.60.0"):
            self.assertEqual(app.dependency_backend(deps, "fzf", "fzf", None, "shared", set()), "brew")
            self.assertEqual(app.dependency_backend(deps, "fzf", "fzf", None, "auto", set()), "brew")
            self.assertEqual(app.dependency_backend(deps, "gh", "gh", deps.releases["gh"],
                                                    "shared", set()), "shared")

    def test_private_policy_never_falls_back_to_a_shared_backend(self):
        deps = SimpleNamespace(
            brew={"fzf": "fzf"}, packages={}, releases={},
            shared_destination=lambda name: self.home / ".local/opt" / name,
            accepts_version=lambda name, version: True,
            apt_available=lambda name, package: True,
        )
        with patch.object(app.host, "DARWIN", True), patch.object(app.host, "LINUX", False), \
                patch.object(app.renorm_brew, "available", return_value=True), \
                patch.object(app.renorm_brew, "state", return_value={}), \
                patch.object(app.renorm_brew, "formula_version", return_value="0.75.0"):
            self.assertEqual(app.dependency_backend(deps, "fzf", "fzf", None,
                                                    "private", set()), "manual")
        with patch.object(app.host, "DARWIN", False), patch.object(app.host, "LINUX", True), \
                patch.object(app, "installed_package", return_value=False), \
                patch.object(deps, "apt_available", return_value=True):
            self.assertEqual(app.dependency_backend(deps, "fzf", "fzf", None,
                                                    "private", set()), "manual")

    def test_macos_private_release_does_not_replace_existing_shared_tool(self):
        shared = self.public / "fzf"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text("#!/bin/sh\n"
                          "case \"$1\" in --version) echo 0.75.0 ;; "
                          "--help) echo --bash ;; *) echo ok ;; esac\n")
        shared.chmod(0o755)
        self.deps.base_path = [self.public]
        self.deps.names = ["fzf"]
        self.deps.libraries = {}
        with patch.object(app.host, "DARWIN", True), patch.object(app.host, "LINUX", False):
            self.assertIn("fzf", self.deps.releases)
            selected, _ = self.deps.scan()
        self.assertEqual(selected["fzf"], shared)

    def test_mason_shared_compatibility_and_versions_are_independent(self):
        self.deps.base_path = [self.public]
        shared = self.tool(self.public / "pyright-langserver", "pyright 9.9.9")
        version_tool = self.tool(self.public / "pyright", "pyright 9.9.9")
        state = self.deps.mason_state("pyright")
        self.assertEqual(state["shared"], shared)
        self.assertEqual(self.deps.mason_version("pyright", shared, private=False),
                         "pyright 9.9.9")

        package = self.runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        private = self.tool(self.runtime / "mason/bin/pyright-langserver", "private")
        self.tool(self.runtime / "mason/bin/pyright", "private")
        state = self.deps.mason_state("pyright")
        self.assertEqual(state["private"], private)
        self.assertEqual(self.deps.mason_version("pyright", private, private=True), "1.1.414")
        self.assertEqual(self.deps.mason_provider("pyright", "private")["provider"], "private")

        version_tool.write_text("#!/bin/sh\nexit 1\n")
        version_tool.chmod(0o755)
        state = self.deps.mason_state("pyright")
        self.assertIsNone(state["shared"])
        private.unlink()
        state = self.deps.mason_state("pyright")
        self.assertIsNone(state["shared"])
        self.assertEqual(self.deps.mason_provider("pyright", "auto")["provider"], "mason")

    def test_stable_mason_provider_keeps_private_and_reports_damage(self):
        package = self.runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        private = self.tool(self.runtime / "mason/bin/pyright-langserver", "private")
        self.tool(self.runtime / "mason/bin/pyright", "private")
        self.tool(self.public / "pyright-langserver", "pyright 9.9.9")
        self.tool(self.public / "pyright", "pyright 9.9.9")
        self.deps.base_path = [self.public]

        stable = self.deps.mason_provider("pyright", "auto", stable=True)
        self.assertEqual(stable["provider"], "private")
        self.assertEqual(self.deps.mason_provider("pyright", "auto")["provider"], "shared")

        private.unlink()
        damaged = self.deps.mason_provider("pyright", "auto", stable=True)
        self.assertEqual(damaged["provider"], "unavailable")
        self.assertIn("repair", damaged["reason"])
        self.assertTrue(self.deps.mason_state("pyright")["package"])

    def test_clangd_versioned_candidate_and_explicit_path_are_validated(self):
        old = self.tool(self.public / "clangd", "clangd version 20.1.0")
        good = self.tool(self.home / "system/clangd-22", "Ubuntu clangd version 22.1.0")
        older = self.tool(self.home / "system/clangd-21", "clangd version 21.1.0")
        private = self.tool(self.runtime / "mason/bin/clangd", "clangd version 23.1.0")
        self.deps.base_path = [self.public]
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
            self.assertEqual(self.deps.mason_provider("clangd", "auto")["shared"], str(good))
            self.assertEqual(self.deps.mason_provider("clangd", "private")["provider"], "private")
            self.assertEqual(self.deps.mason_provider("clangd", "auto", stable=True)["provider"], "private")
            self.assertEqual(self.deps.mason_state("clangd", good)["shared"], good)
            self.assertIsNone(self.deps.mason_state("clangd", old)["shared"])
            self.assertEqual(self.deps.mason_state("clangd", private)["private"], private)
            self.assertIsNone(self.deps.mason_state("clangd", private.with_name("missing"))["private"])
        self.assertEqual(sum(binary == good for binary, _ in calls), 3)
        self.assertFalse(any(binary == older for binary, _ in calls))

    def test_clangd_rejects_an_unproven_candidate_and_rechecks_next_request(self):
        shared = self.tool(self.public / "clangd", "clangd version 22.1.0")
        self.deps.base_path = [self.public]
        version = SimpleNamespace(returncode=0, stdout="clangd version 22.1.0")
        bogus = SimpleNamespace(returncode=0, stdout="clangd version 22.1.0")
        timed_out = subprocess.TimeoutExpired(shared, 2)
        with patch.object(self.deps, "_clangd_paths", side_effect=lambda paths: paths), \
                patch("renorm_deps.probe", side_effect=[version, bogus, version, timed_out]):
            with self.deps.observation():
                self.assertEqual(self.deps.mason_provider("clangd", "auto")["provider"], "mason")
                self.assertEqual(self.deps.mason_provider("clangd", "shared")["provider"], "unavailable")
            self.assertIsNone(self.deps.mason_state("clangd", shared)["shared"])

    def test_shared_policy_never_falls_back_to_a_private_release(self):
        with patch.object(self.deps, "policy_capabilities", return_value={
                "auto": True, "shared": False, "private": True,
                "shared_backend": False, "private_backend": True,
                "shared_existing": False, "private_existing": False,
                "release": True, "brew": False, "apt": False, "mason": False,
                "brew_available": False, "apt_available": False}):
            method = app.dependency_backend(self.deps, "fzf", "fzf",
                                            self.deps.releases["fzf"], "shared", set())
        self.assertEqual(method, "manual")

    def test_implicit_global_policy_falls_back_only_when_backend_is_missing(self):
        fallback = {"auto": True, "shared": True, "private": False,
                    "shared_backend": True, "private_backend": False,
                    "shared_existing": True, "private_existing": False,
                    "release": False, "brew": False, "apt": True, "mason": False,
                    "brew_available": False, "apt_available": True}
        config = {"dependencies": {"default": "private", "overrides": {}}}
        with patch.object(self.deps, "policy_capabilities", return_value=fallback):
            self.assertEqual(self.deps.effective_policy(config, "chktex"), "auto")
            self.assertIn("Default Private is not supported",
                          self.deps.policy_exception(config, "chktex"))
            config["dependencies"]["overrides"]["chktex"] = "private"
            self.assertEqual(self.deps.effective_policy(config, "chktex"), "private")
            self.assertIsNone(self.deps.policy_exception(config, "chktex"))

        capable = dict(fallback, private=True, private_backend=True)
        config = {"dependencies": {"default": "private", "overrides": {}}}
        with patch.object(self.deps, "policy_capabilities", return_value=capable):
            self.assertEqual(self.deps.effective_policy(config, "chktex"), "private")
            self.assertIsNone(self.deps.policy_exception(config, "chktex"))

    def test_policy_capabilities_match_private_and_shared_backends(self):
        capabilities = self.deps.policy_capabilities("nvim")
        self.assertTrue(capabilities["private"])
        self.assertTrue(capabilities["release"])
        tmux = self.deps.policy_capabilities("tmux")
        self.assertTrue(tmux["shared"])
        self.assertFalse(tmux["private"])
        zellij = self.deps.policy_capabilities("zellij")
        self.assertTrue(zellij["private"])
        if app.host.DARWIN:
            self.assertFalse(zellij["shared"])

    def test_no_homebrew_or_apt_still_supports_shared_release_and_auto_private(self):
        deps = SimpleNamespace(
            brew={"nvim": "neovim", "fzf": "fzf"}, packages={}, releases={"nvim": {"url": "fixture"}},
            shared_destination=lambda name: self.home / ".local/opt" / name,
            accepts_version=lambda name, version: True,
            apt_available=lambda name, package: False,
        )
        with patch.object(app.host, "DARWIN", True), patch.object(app.host, "LINUX", False), \
                patch.object(app.renorm_brew, "available", return_value=False):
            self.assertEqual(app.dependency_backend(deps, "nvim", "neovim", deps.releases["nvim"],
                                                    "shared", set()), "shared")
            self.assertEqual(app.dependency_backend(deps, "nvim", "neovim", deps.releases["nvim"],
                                                    "auto", set()), "private")
            self.assertEqual(app.dependency_backend(deps, "fzf", "fzf", None,
                                                    "shared", set()), "manual")

    def test_shared_release_install_uses_public_opt_path(self):
        with patch.object(self.deps, "unpack", side_effect=lambda n, p: self.tool(p / n, "fixture")):
            link = self.deps.publish("typst")
        self.assertEqual(link, self.home / ".local/bin/typst")
        self.assertTrue(link.resolve().is_relative_to((self.home / ".local/opt/typst").resolve()))
        self.assertFalse((self.home / ".local/opt/renormterm/typst").exists())

    def test_shared_release_publish_protects_existing_public_paths(self):
        destination = self.home / ".local/opt/typst"
        destination.mkdir(parents=True)
        with patch.object(self.deps, "unpack", side_effect=lambda n, p: self.tool(p / n, "fixture")):
            with self.assertRaisesRegex(RuntimeError, "Occupied public destination"):
                self.deps.publish("typst")
        self.assertTrue(destination.is_dir())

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
        with redirect_stdout(io.StringIO()):
            selected, conflicts = self.deps.scan()
        self.assertEqual(selected["pandoc"], path)
        self.assertEqual(conflicts, set())
        path.write_text("""#!/bin/sh
case "$1" in
  --version) printf '%s\\n' 'pandoc 3.14' ;;
  --list-input-formats) printf '%s\\n' docx pptx ;;
  --list-output-formats) printf '%s\\n' typst ;;
esac
""")
        with redirect_stdout(io.StringIO()):
            selected, conflicts = self.deps.scan()
        self.assertNotIn("pandoc", selected)
        self.assertIn("pandoc", conflicts)



if __name__ == "__main__":
    unittest.main()
