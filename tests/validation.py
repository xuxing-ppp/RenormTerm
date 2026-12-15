#!/usr/bin/env python3
"""Focused tests for dependency validation, probe caching and availability."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
import shutil
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
spec = spec_from_loader("renorm_validation_fixture", SourceFileLoader(
    "renorm_validation_fixture", str(ROOT / "bin/renorm")))
app_module = module_from_spec(spec)
sys.modules["renorm_validation_fixture"] = app_module
spec.loader.exec_module(app_module)

import renorm_config
import renorm_deps
import renorm_validation


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.home = self.base / "home"
        self.runtime = self.base / "runtime"
        self.public = self.home / ".local/bin"
        self.public.mkdir(parents=True)
        self.runtime.mkdir()
        self.config_dir = self.home / "config/renormterm"
        self.config_dir.mkdir(parents=True)
        self.app = SimpleNamespace(
            ROOT=ROOT, HOME=self.home, ENTRY=self.public / "renorm",
            CONFIG=self.config_dir, STATE=self.home / "state", CACHE=self.home / "cache",
            RUNTIME_DATA=self.runtime, Manager=app_module.Manager,
            host=SimpleNamespace(DARWIN=False, LINUX=True, MANAGED=False),
        )
        self.catalog = renorm_config.Catalog(ROOT)
        self.config = self.catalog.default_config()
        (self.config_dir / "config.json").write_text(json.dumps(self.config, indent=2) + "\n")
        requirements = json.loads((ROOT / "deps/compatibility.json").read_text())
        self.interfaces = " ".join(
            value for spec in requirements.values()
            for _, required in spec.get("interfaces", []) for value in required)

    def tool(self, path, version="fixture 1.0"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "#!/bin/sh\n"
            f"case \"$1\" in --version) echo '{version} {self.interfaces}';; "
            f"*) echo '--bash {self.interfaces}';; esac\n")
        path.chmod(0o755)
        return path

    def marked_tool(self, path, marker, version="fixture 1.0"):
        path = self.tool(path, version)
        body = path.read_text()
        path.write_text(body.replace(
            "#!/bin/sh\n",
            f"#!/bin/sh\nprintf 'executed\\n' >> '{marker}'\n", 1))
        path.chmod(0o755)
        return path

    def save_evidence(self, name, path):
        deps = renorm_deps.Dependencies(self.app)
        receipt = self.runtime / "dependencies.json"
        saved = json.loads(receipt.read_text()) if receipt.is_file() else {}
        saved.setdefault("schema", 3)
        saved.setdefault("selected", {})[name] = str(path.relative_to(self.runtime))
        saved.setdefault("verified", {})[name] = renorm_deps.signature(path)
        saved.setdefault("releases", {})[name] = deps.releases[name]["sha256"]
        receipt.write_text(json.dumps(saved))
        deps.ensure_command(name, path)

    def private(self, name):
        path = self.tool(self.runtime / "tools" / name / name, f"{name} 1.0")
        self.save_evidence(name, path)
        return path

    def validate(self, names=None, **options):
        return renorm_validation.validate_startup(
            self.app, self.config, platform="linux", names=names, **options)

    def write_status(self, features, components, context="manual"):
        data = (self.config_dir / "config.json").read_bytes().rstrip(b"\n")
        activation = {
            "features": {identifier: bool(self.config["features"].get(identifier, True))
                         for identifier in self.catalog.features},
            "components": {
                identifier: {role: bool((self.config["languages"].get(identifier) or {})
                                        .get(role, True))
                             for role in language.get("components", {})}
                for identifier, language in self.catalog.languages.items()
            },
            "overrides": dict(self.config["dependencies"].get("overrides") or {}),
        }
        renorm_validation.write_status(self.app, {
            "version": 3, "config": __import__("hashlib").sha256(data).hexdigest(),
            "context": context, "environment": {}, "targets": {}, "approved": {},
            "reasons": {}, "platform": "linux", "status": "ok", "features": features,
            "components": components, "tools": {}, "activation": activation,
        })

    def test_cache_hit_miss_invalidation_and_explicit_recheck(self):
        self.private("rg")
        calls = []
        result = ("rg 0.75.0", "")

        def check(deps, name, path, env=None):
            calls.append(name)
            return result

        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          side_effect=check):
            self.validate({"rg"})
            self.validate({"rg"})
            self.assertEqual(calls, ["rg"])
            self.private("rg")
            self.validate({"rg"})
            self.assertEqual(calls, ["rg", "rg"])
            self.validate({"rg"}, recheck=True)
            self.assertEqual(calls, ["rg", "rg", "rg"])

    def test_external_content_change_invalidates_shared_evidence(self):
        path = self.tool(self.public / "rg", "ripgrep 16.0.0")
        deps = renorm_deps.Dependencies(self.app)
        calls = []

        def check(_name, candidate, env=None):
            calls.append(candidate)
            return ("ripgrep 16.0.0", "")

        with patch.object(renorm_deps.Dependencies, "check", side_effect=check):
            first = renorm_validation.probe_candidate(deps, "rg", path)
            second = renorm_validation.probe_candidate(deps, "rg", path)
            self.assertTrue(first["ok"] and second["ok"])
            self.assertEqual(len(calls), 1)
            path.write_text(path.read_text() + "# changed\n")
            path.chmod(0o755)
            third = renorm_validation.probe_candidate(deps, "rg", path)
        self.assertTrue(third["ok"])
        self.assertEqual(len(calls), 2)

    def test_corrupt_cache_is_ignored_and_does_not_block_validation(self):
        self.private("rg")
        cache = renorm_validation.cache_root(self.app)
        cache.mkdir(parents=True)
        (cache / "damaged.json").write_text("{ invalid")
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          return_value=("rg 0.75.0", "")) as check:
            status = self.validate({"rg"})
        self.assertTrue(status["tools"]["rg"]["ok"])
        self.assertEqual(check.call_count, 1)

    def test_concurrent_writes_keep_unrelated_cache_records(self):
        self.private("rg")
        self.private("fd")
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          side_effect=lambda deps, name, path, env=None: (name, "")):
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda name: self.validate({name}), ("rg", "fd")))
        records = list(renorm_validation.cache_root(self.app).glob("*.json"))
        self.assertGreaterEqual(len(records), 2)

    def test_installation_replaced_during_probe_is_discarded(self):
        path = self.private("rg")
        deps = renorm_deps.Dependencies(self.app)

        def replace(deps, name, target, env=None):
            target.write_text("#!/bin/sh\necho replaced\n")
            return "rg 0.75.0", ""

        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          side_effect=replace):
            status = renorm_validation.probe_candidate(deps, "rg", path)
        self.assertFalse(status["ok"])
        self.assertIn("changed", status["error"])
        self.assertEqual(list(renorm_validation.cache_root(self.app).glob("*.json")), [])

    def test_identity_excludes_active_provider_selection(self):
        path = self.private("rg")
        deps = renorm_deps.Dependencies(self.app)
        before = renorm_validation.identity(deps, "rg", path)
        saved = deps.saved()
        saved["selected"]["rg"] = "/opt/homebrew/bin/rg"
        (self.runtime / "dependencies.json").write_text(json.dumps(saved))
        after = renorm_validation.identity(renorm_deps.Dependencies(self.app), "rg", path)
        self.assertEqual(before, after)

    def test_identity_tracks_mason_receipt_and_companion_libraries(self):
        deps = renorm_deps.Dependencies(self.app)
        path = self.tool(self.runtime / "mason/bin/pyright", "pyright 1.0")
        receipt = self.runtime / "mason/packages/pyright/mason-receipt.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({"source": {"id": "pkg:github/x/pyright@1.0"}}))
        first = renorm_validation.identity(deps, "pyright", path)
        receipt.write_text(json.dumps({"source": {"id": "pkg:github/x/pyright@2.0"}}))
        second = renorm_validation.identity(deps, "pyright", path)
        self.assertNotEqual(first["receipt"], second["receipt"])
        self.assertIn("libraries", first)

    def isolated_activation_config(self):
        config = self.config
        for identifier in config["features"]:
            config["features"][identifier] = False
        for language in config["languages"].values():
            for role in language:
                language[role] = False
        return config

    def test_on_off_activation_depends_on_config_and_dependency_evidence(self):
        config = self.isolated_activation_config()
        results = {"termpdf": {"ok": True}}
        config["features"]["pdf_preview"] = True
        self.assertTrue(renorm_validation.feature_status(
            self.catalog, config, results, "linux")[0]["pdf_preview"])
        self.assertFalse(renorm_validation.feature_status(
            self.catalog, config, {}, "linux")[0]["pdf_preview"])
        config["features"]["pdf_preview"] = False
        features, _, unavailable = renorm_validation.feature_status(
            self.catalog, config, results, "linux")
        self.assertFalse(features["pdf_preview"])
        self.assertNotIn("feature.pdf_preview", unavailable)
        features, _, unavailable = renorm_validation.feature_status(
            self.catalog, config, {}, "linux")
        self.assertFalse(features["pdf_preview"])
        self.assertNotIn("feature.pdf_preview", unavailable)

    def test_shared_components_activate_and_deactivate_without_config_changes(self):
        config = self.isolated_activation_config()
        config["languages"]["c"]["lsp"] = True
        config["languages"]["c"]["formatter"] = True
        results = {"clangd": {"ok": True}}
        features, components, unavailable = renorm_validation.feature_status(
            self.catalog, config, results, "linux")
        self.assertTrue(components["c"]["lsp"])
        self.assertTrue(components["c"]["formatter"])
        self.assertEqual(unavailable, [])
        self.assertTrue(config["languages"]["c"]["lsp"])
        self.assertTrue(config["languages"]["c"]["formatter"])
        features, components, unavailable = renorm_validation.feature_status(
            self.catalog, config, {}, "linux")
        self.assertFalse(components["c"]["lsp"])
        self.assertFalse(components["c"]["formatter"])
        self.assertIn("c.formatter", unavailable)
        self.assertTrue(config["languages"]["c"]["lsp"])
        self.assertTrue(config["languages"]["c"]["formatter"])

        config["languages"]["c"]["lsp"] = False
        features, components, unavailable = renorm_validation.feature_status(
            self.catalog, config, results, "linux")
        self.assertFalse(components["c"]["lsp"])
        self.assertFalse(components["c"]["formatter"])
        self.assertNotIn("c.lsp", unavailable)
        self.assertIn("c.formatter", unavailable)

    def test_feature_status_isolates_optional_failures_and_builtin_tools(self):
        self.config["features"]["pdf_preview"] = True
        self.config["features"]["image_preview"] = True
        self.config["languages"]["python"]["lsp"] = True
        results = {name: {"ok": True} for name in self.catalog.tool_names()}
        results["termpdf"] = {"ok": False}
        results["pyright"] = {"ok": False}
        features, components, unavailable = renorm_validation.feature_status(
            self.catalog, self.config, results, "darwin")
        self.assertFalse(features["pdf_preview"])
        self.assertTrue(features["image_preview"])  # built-in AppKit viewer
        self.assertFalse(components["python"]["lsp"])
        self.assertIn("python.lsp", unavailable)
        results["termpdf"] = {"ok": True}
        results["pyright"] = {"ok": True}
        features, components, unavailable = renorm_validation.feature_status(
            self.catalog, self.config, results, "darwin")
        self.assertTrue(features["pdf_preview"])
        self.assertEqual(unavailable, [])

    def test_optional_degradation_and_automatic_recovery(self):
        self.private("rg")
        self.private("fd")
        self.config["features"]["pdf_preview"] = True
        failures = {"termpdf"}

        self.private("termpdf")

        def resolve(_self, name, config=None, **options):
            if name in failures:
                return {"name": name, "provider": "private", "target": None,
                        "status": "incompatible", "error": "missing",
                        "result": None, "alternative": None, "candidates": []}
            return {"name": name, "provider": "private",
                    "target": self.runtime / "tools" / name / name,
                    "status": "compatible", "error": "",
                    "result": {"ok": True, "version": name, "unverified": False},
                    "alternative": None, "candidates": []}

        with patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                          side_effect=resolve):
            status = self.validate({"rg", "fd", "termpdf"})
            self.assertFalse(status["features"]["pdf_preview"])
            failures.clear()
            status = self.validate({"rg", "fd", "termpdf"})
            self.assertTrue(status["features"]["pdf_preview"])

    def test_core_failure_is_actionable_and_recorded(self):
        self.private("nvim")

        def resolve(_self, name, config=None, **options):
            if name == "nvim":
                return {"name": name, "provider": "private", "target": None,
                        "status": "incompatible", "error": "missing",
                        "result": None, "alternative": None, "candidates": []}
            return {"name": name, "provider": "private",
                    "target": self.runtime / "tools" / name / name,
                    "status": "compatible", "error": "",
                    "result": {"ok": True, "version": name, "unverified": False},
                    "alternative": None, "candidates": []}

        with patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                          side_effect=resolve):
            with self.assertRaisesRegex(RuntimeError, "nvim.*renorm manage --direct"):
                self.validate()
        status = renorm_validation.load_status(
            self.app, context=os.environ.get("RENORM_VALIDATION_CONTEXT"))
        self.assertEqual(status["status"], "error")
        self.assertTrue(any("nvim" in item for item in status["core_errors"]))

    def test_shared_policy_selects_the_shared_target(self):
        private = self.private("rg")
        shared = self.tool(self.public / "rg", "rg 0.75.0")
        self.config["dependencies"]["overrides"]["rg"] = "shared"
        deps = renorm_deps.Dependencies(self.app)
        deps.ensure_command("rg", shared)
        receipt = self.runtime / "dependencies.json"
        saved = json.loads(receipt.read_text())
        saved["selected"]["rg"] = str(shared)
        receipt.write_text(json.dumps(saved))
        with patch.dict(os.environ, {"PATH": str(self.public)}), \
                patch.object(renorm_deps.Dependencies, "check", autospec=True,
                             return_value=("rg 0.75.0", "")):
            status = self.validate({"rg"})
        self.assertEqual(status["tools"]["rg"]["target"], str(shared))
        self.assertNotEqual(status["tools"]["rg"]["target"], str(private))

    def mason(self, name, version, executable=None):
        executable = executable or self.catalog.mason[name]["executable"]
        info = self.catalog.mason[name]
        package = self.runtime / "mason/packages" / name
        package.mkdir(parents=True, exist_ok=True)
        self.tool(package / executable, version)
        if info.get("version_executable"):
            self.tool(package / info["version_executable"], version)
        bin_dir = self.runtime / "mason/bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        binary = bin_dir / executable
        if binary.is_symlink() or binary.exists():
            binary.unlink()
        binary.symlink_to("../packages/" + name + "/" + executable)
        receipt = package / "mason-receipt.json"
        receipt.write_text(json.dumps({
            "source": {"id": f"pkg:github/example/{name}@{version}"}}))
        records_path = self.app.STATE / "dependencies.json"
        records_path.parent.mkdir(parents=True, exist_ok=True)
        records = json.loads(records_path.read_text()) if records_path.is_file() else {}
        records.setdefault("mason", {})[name] = {
            "source": f"pkg:github/example/{name}@{version}",
            "version": version,
            "receipt_sha256": renorm_deps.file_digest(receipt),
        }
        records_path.write_text(json.dumps(records))
        self.select_mason(name, binary)
        return binary

    def select_shared(self, name, target):
        deps = renorm_deps.Dependencies(self.app)
        deps.ensure_command(name, target)
        receipt = self.runtime / "dependencies.json"
        saved = json.loads(receipt.read_text()) if receipt.is_file() else {
            "schema": 3, "selected": {}, "verified": {}, "releases": {}}
        saved.setdefault("selected", {})[name] = str(target)
        receipt.write_text(json.dumps(saved))

    def select_mason(self, name, target):
        deps = renorm_deps.Dependencies(self.app)
        encoded = deps.encode(Path(target))
        aliases = renorm_deps.mason_wrapper_aliases(deps, {name: encoded}, self.runtime)
        deps.ensure_command(name, Path(target))
        for alias, alias_target in aliases.items():
            path = Path(alias_target)
            deps.ensure_command(alias, path if path.is_absolute() else self.runtime / path)
        receipt = self.runtime / "dependencies.json"
        saved = json.loads(receipt.read_text()) if receipt.is_file() else {
            "schema": 3, "selected": {}, "verified": {}, "releases": {}}
        saved.setdefault("selected", {})[name] = encoded
        receipt.write_text(json.dumps(saved))
        (self.runtime / "mason-selected.txt").write_text(name + "\n")

    def test_private_mason_logical_name_uses_companion_wrapper_mapping(self):
        self.config["languages"]["python"]["lsp"] = True
        self.config["preset"] = "custom"
        self.mason("pyright", "1.1.414")
        renorm_deps.write_selection(
            self.runtime, {"pyright": "mason/bin/pyright-langserver"},
            {"schema": 3, "selected": {"pyright": "mason/bin/pyright-langserver"},
             "verified": {}, "releases": {}},
            aliases={"pyright-langserver": "mason/bin/pyright-langserver",
                     "pyright": "mason/bin/pyright"})
        self.select_shared("node", self.tool(self.public / "node", "v22.0.0"))
        self.select_shared("npm", self.tool(self.public / "npm", "10.0.0"))
        with patch.dict(os.environ, {"PATH": str(self.public)}):
            status = renorm_validation.evaluate(
                self.app, self.config, platform="linux", names={"pyright"})
        self.assertTrue(status["tools"]["pyright"]["ok"], status["tools"]["pyright"])
        self.assertEqual(status["tools"]["pyright"]["provider"], "private")

    def test_private_mason_tool_enables_live_preview_consumer(self):
        import shutil
        import subprocess
        self.config["features"]["typst_preview"] = True
        self.private("termpdf")
        self.mason("tinymist", "v0.15.12")
        with patch.dict(os.environ, {"PATH": str(self.public)}):
            status = self.validate({"tinymist", "termpdf"})
        self.assertTrue(status["tools"]["tinymist"]["ok"], status["tools"]["tinymist"])
        self.assertEqual(status["tools"]["tinymist"]["provider"], "private")
        self.assertTrue(status["features"]["typst_preview"], status["tools"])
        nvim = shutil.which("nvim")
        if nvim is None:
            return
        config_dir = self.base / "editor-config/renormterm"
        config_dir.mkdir(parents=True)
        config = self.catalog.default_config()
        config["features"]["typst_preview"] = True
        config_path = config_dir / "config.json"
        config_path.write_text(json.dumps(config, indent=2) + "\n")
        data = config_path.read_bytes().rstrip(b"\n")
        status = dict(status, config=__import__("hashlib").sha256(data).hexdigest())
        state = self.base / "editor-state"
        state.mkdir()
        renorm_validation.write_status(SimpleNamespace(STATE=state), status)
        env = dict(os.environ, RENORM_ROOT=str(ROOT), RENORM_STATE=str(state),
                   RENORM_VALIDATION_CONTEXT=status["context"],
                   XDG_CONFIG_HOME=str(config_dir.parent),
                   XDG_STATE_HOME=str(state), XDG_RUNTIME_DIR=str(self.base / "run"),
                   NVIM_APPNAME="renormterm/nvim")
        result = subprocess.run(
            [nvim, "--headless", "-i", "NONE", "-n", "-u", "NONE",
             "-l", str(ROOT / "tests/live-preview-feature.lua")],
            env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_private_mason_language_server_and_runtime(self):
        self.config["languages"]["python"]["lsp"] = True
        self.mason("pyright", "1.1.414")
        self.select_shared("node", self.tool(self.public / "node", "v22.0.0"))
        self.select_shared("npm", self.tool(self.public / "npm", "10.0.0"))
        with patch.dict(os.environ, {"PATH": str(self.public)}):
            status = self.validate({"pyright", "node", "npm"})
        self.assertTrue(status["tools"]["pyright"]["ok"], status["tools"]["pyright"])
        self.assertEqual(status["tools"]["pyright"]["provider"], "private")
        self.assertTrue(status["components"]["python"]["lsp"])

    def test_shared_mason_provider_uses_first_external_match(self):
        self.config["features"]["typst_preview"] = True
        self.config["dependencies"]["overrides"]["tinymist"] = "shared"
        self.private("termpdf")
        shared = self.tool(self.public / "tinymist", "tinymist 1.0")
        self.select_mason("tinymist", shared)
        with patch.dict(os.environ, {"PATH": str(self.public)}):
            status = self.validate({"tinymist", "termpdf"})
        self.assertTrue(status["tools"]["tinymist"]["ok"], status["tools"]["tinymist"])
        self.assertEqual(status["tools"]["tinymist"]["provider"], "shared")
        self.assertTrue(status["features"]["typst_preview"], status["tools"])

    def test_validated_target_must_match_execution_wrapper(self):
        self.private("rg")
        old = self.tool(self.runtime / "tools/rg/old", "rg 0.1.0")
        commands = self.runtime / "commands"
        commands.mkdir(exist_ok=True)
        (commands / "rg").write_text(renorm_deps.command_script("rg", str(old)))
        (commands / "rg").chmod(0o755)
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          return_value=("rg 0.75.0", "")):
            with self.assertRaisesRegex(RuntimeError, "activation"):
                self.validate({"rg"})

    def test_feature_requires_and_component_order_are_respected(self):
        self.config["features"]["github"] = True
        self.config["languages"]["c"]["lsp"] = True
        self.config["languages"]["c"]["formatter"] = True
        results = {name: {"ok": True} for name in self.catalog.tool_names()}
        results["lazygit"] = {"ok": False}
        results["clangd"] = {"ok": False}
        features, components, unavailable = renorm_validation.feature_status(
            self.catalog, self.config, results, "linux")
        self.assertFalse(features["git"])
        self.assertFalse(features["github"])
        self.assertFalse(components["c"]["lsp"])
        self.assertFalse(components["c"]["formatter"])
        self.assertIn("feature.github", unavailable)
        self.assertIn("c.formatter", unavailable)

    def test_mason_runtime_failure_degrades_only_its_component(self):
        self.config["languages"]["python"]["lsp"] = True
        self.mason("pyright", "1.1.414")
        self.tool(self.public / "npm", "10.0.0")
        with patch.dict(os.environ, {"PATH": str(self.public)}):
            status = self.validate({"pyright", "node", "npm"})
        self.assertFalse(status["tools"]["pyright"]["ok"])
        self.assertIn("runtime", status["tools"]["pyright"]["error"])
        self.assertFalse(status["components"]["python"]["lsp"])

    def test_structurally_invalid_cache_record_is_ignored(self):
        path = self.private("rg")
        deps = renorm_deps.Dependencies(self.app)
        before = renorm_validation.identity(deps, "rg", path)
        key = renorm_validation._key(deps, "rg", before, "check")
        cache = renorm_validation.cache_root(self.app)
        cache.mkdir(parents=True)
        (cache / (key + ".json")).write_text(json.dumps({
            "version": 2, "revision": 2, "identity": before, "env": {},
            "stable": True}))
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          return_value=("rg 0.75.0", "")) as check:
            status = renorm_validation.probe_candidate(deps, "rg", path)
        self.assertTrue(status["ok"])
        self.assertEqual(check.call_count, 1)

    def test_cache_write_and_prune_failures_do_not_block_validation(self):
        path = self.private("rg")
        deps = renorm_deps.Dependencies(self.app)
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          return_value=("rg 0.75.0", "")), \
                patch.object(renorm_validation, "_atomic_write", side_effect=OSError("full")):
            status = renorm_validation.probe_candidate(deps, "rg", path)
        self.assertTrue(status["ok"])
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          return_value=("rg 0.75.0", "")), \
                patch.object(renorm_validation, "_prune", side_effect=OSError("busy")):
            status = renorm_validation.probe_candidate(deps, "rg", path)
        self.assertTrue(status["ok"])

    def test_cache_tracks_release_companion_and_private_integrity(self):
        entry = self.private("termpdf")
        deps = renorm_deps.Dependencies(self.app)
        member = next(item for item in deps.releases["termpdf"]["members"]
                      if "libpdfium" in item)
        companion = self.runtime / "tools/termpdf" / member
        companion.write_bytes(b"one")
        first = renorm_validation.identity(deps, "termpdf", entry)
        companion.write_bytes(b"two")
        second = renorm_validation.identity(deps, "termpdf", entry)
        self.assertNotEqual(first["companions"], second["companions"])
        saved = {"selected": {"termpdf": "tools/termpdf/termpdf"},
                 "verified": {"termpdf": {"digest": "wrong"}},
                 "releases": {"termpdf": deps.releases["termpdf"]["sha256"]}}
        with patch.object(renorm_deps.Dependencies, "saved", return_value=saved):
            error = renorm_validation._private_integrity(deps, "termpdf", entry)
        self.assertIn("content changed", error)

    def test_private_release_escapes_are_rejected_before_execution(self):
        self.config["features"]["pdf_preview"] = True
        deps = renorm_deps.Dependencies(self.app)
        for shape in ("directory", "entry", "cross-package"):
            with self.subTest(shape=shape):
                shutil.rmtree(self.runtime / "tools", ignore_errors=True)
                marker = self.base / f"marker-{shape}"
                outside = self.base / f"outside-{shape}"
                outside.mkdir()
                target = self.marked_tool(outside / "termpdf", marker, "termpdf 1.0")
                tools = self.runtime / "tools"
                if shape == "directory":
                    tools.mkdir(parents=True)
                    (tools / "termpdf").symlink_to(outside, target_is_directory=True)
                elif shape == "entry":
                    (tools / "termpdf").mkdir(parents=True)
                    (tools / "termpdf" / "termpdf").symlink_to(target)
                else:
                    (tools / "termpdf").mkdir(parents=True)
                    (tools / "typst").mkdir(parents=True)
                    other = self.marked_tool(tools / "typst" / "typst", marker,
                                             "typst 0.15.1")
                    (tools / "termpdf" / "termpdf").symlink_to(other)
                decision = deps.resolve("termpdf", self.config, policy="private",
                                        probe=True, recheck=True)
                self.assertIsNone(decision["target"])
                self.assertEqual(decision["status"], "incompatible")
                self.assertTrue(decision["result"].get("invalid_private"), decision)
                status = self.validate({"termpdf"})
                tool = status["tools"]["termpdf"]
                self.assertFalse(tool["ok"], tool)
                self.assertTrue(tool.get("invalid_private"), tool)
                self.assertNotIn("termpdf", status["approved"])
                self.assertFalse(status["features"]["pdf_preview"])
                self.assertFalse(marker.exists(), "rejected Private release executed")

    def test_valid_internal_private_release_symlink_is_allowed(self):
        self.config["features"]["pdf_preview"] = True
        marker = self.base / "marker-internal"
        tools = self.runtime / "tools" / "termpdf"
        real = self.marked_tool(tools / "termpdf-real", marker, "termpdf 1.0")
        entry = tools / "termpdf"
        entry.symlink_to(real.name)
        self.save_evidence("termpdf", entry)
        status = self.validate({"termpdf"})
        self.assertTrue(status["tools"]["termpdf"]["ok"], status["tools"]["termpdf"])
        self.assertEqual(status["approved"].get("termpdf"), str(entry))
        self.assertTrue(status["features"]["pdf_preview"])
        self.assertTrue(marker.exists())

    def test_private_mason_companion_escapes_are_rejected_before_execution(self):
        self.config["languages"]["python"]["lsp"] = True
        self.config["preset"] = "custom"
        deps = renorm_deps.Dependencies(self.app)
        for shape in ("outside", "cross-package", "parent"):
            with self.subTest(shape=shape):
                shutil.rmtree(self.runtime / "mason", ignore_errors=True)
                marker = self.base / f"mason-marker-{shape}"
                outside_marker = self.base / f"mason-outside-{shape}"
                package = self.runtime / "mason/packages/pyright"
                package.mkdir(parents=True)
                (package / "mason-receipt.json").write_text(json.dumps({
                    "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
                primary = self.marked_tool(package / "pyright-langserver", marker,
                                           "pyright 1.1.414")
                version = self.marked_tool(package / "pyright", marker,
                                           "pyright 1.1.414")
                (self.runtime / "mason/bin").mkdir(parents=True)
                (self.runtime / "mason/bin/pyright-langserver").symlink_to(
                    "../packages/pyright/pyright-langserver")
                if shape == "outside":
                    outside = self.marked_tool(
                        self.base / f"outside-mason-{shape}/pyright",
                        outside_marker, "pyright 1.1.414")
                    (self.runtime / "mason/bin/pyright").symlink_to(outside)
                elif shape == "cross-package":
                    other = self.runtime / "mason/packages/other"
                    other.mkdir(parents=True)
                    escaped = self.marked_tool(other / "pyright", outside_marker,
                                               "pyright 1.1.414")
                    (self.runtime / "mason/bin/pyright").symlink_to(escaped)
                else:
                    # Redirect the package parent after creating the real layout.
                    moved = self.base / "redirected-mason"
                    (self.runtime / "mason").rename(moved)
                    (self.runtime / "mason").symlink_to(moved, target_is_directory=True)
                    primary = moved / "packages/pyright/pyright-langserver"
                    version = moved / "packages/pyright/pyright"
                deps = renorm_deps.Dependencies(self.app)
                decision = deps.resolve("pyright", self.config, policy="private",
                                        probe=True, recheck=True)
                self.assertIsNone(decision["target"])
                self.assertEqual(decision["status"], "incompatible")
                self.assertTrue(decision["result"].get("invalid_private"), decision)
                self.assertFalse(marker.exists(), "private primary started")
                self.assertFalse(outside_marker.exists(), "unsafe companion started")
                if shape != "parent":
                    _, ready = deps._mason_probe(
                        "pyright", self.runtime / "mason/bin/pyright-langserver")
                    self.assertFalse(ready)
                    self.assertFalse(marker.exists())
                    self.assertFalse(outside_marker.exists())

    def test_private_mason_missing_companion_and_valid_internal_layout(self):
        self.config["languages"]["python"]["lsp"] = True
        self.config["preset"] = "custom"
        marker = self.base / "mason-valid"
        package = self.runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        primary = self.marked_tool(package / "pyright-langserver", marker,
                                   "pyright 1.1.414")
        (self.runtime / "mason/bin").mkdir(parents=True)
        (self.runtime / "mason/bin/pyright-langserver").symlink_to(
            "../packages/pyright/pyright-langserver")
        self.app.STATE.mkdir(parents=True, exist_ok=True)
        (self.runtime / "mason-selected.txt").write_text("pyright\n")
        deps = renorm_deps.Dependencies(self.app)
        deps.sync_mason_records(["pyright"], before={})
        self.select_mason("pyright", self.runtime / "mason/bin/pyright-langserver")
        self.select_shared("node", self.tool(self.public / "node", "v22.0.0"))
        self.select_shared("npm", self.tool(self.public / "npm", "10.0.0"))
        with patch.dict(os.environ, {"PATH": str(self.public)}):
            status = self.validate({"pyright"})
        self.assertTrue(status["tools"]["pyright"]["ok"], status["tools"]["pyright"])
        self.assertTrue(marker.exists())
        # Retargeting the primary after cached validation is rejected without running it.
        marker.unlink()
        outside = self.marked_tool(self.base / "outside-retarget/pyright-langserver",
                                   marker, "pyright 1.1.414")
        (self.runtime / "mason/bin/pyright-langserver").unlink()
        (self.runtime / "mason/bin/pyright-langserver").symlink_to(outside)
        self.configured_retarget_check(deps, marker)

    def configured_retarget_check(self, deps, marker):
        cached = renorm_validation.cached_candidate(
            deps, "pyright", self.runtime / "mason/bin/pyright-langserver")
        self.assertFalse(cached["ok"])
        self.assertTrue(cached.get("invalid_private"), cached)
        self.assertFalse(marker.exists())

    def test_private_mason_staged_runtime_uses_staged_root(self):
        real_parent = self.base / "real-stage-parent"
        stage = real_parent / "staged-runtime"
        package = stage / "mason/packages/pyright"
        package.mkdir(parents=True)
        link_parent = self.base / "stage-link"
        link_parent.symlink_to(real_parent, target_is_directory=True)
        explicit_stage = link_parent / "staged-runtime"
        marker = self.base / "stage-marker"
        outside_marker = self.base / "stage-outside-marker"
        self.marked_tool(package / "pyright-langserver", marker, "pyright 1.1.414")
        self.marked_tool(package / "pyright", marker, "pyright 1.1.414")
        (stage / "mason/bin").mkdir(parents=True)
        (stage / "mason/bin/pyright-langserver").symlink_to(
            "../packages/pyright/pyright-langserver")
        (stage / "mason/bin/pyright").symlink_to("../packages/pyright/pyright")
        deps = renorm_deps.Dependencies(self.app)
        version, ready = deps._mason_probe(
            "pyright", explicit_stage / "mason/bin/pyright-langserver",
            runtime=explicit_stage)
        self.assertTrue(ready, version)
        self.assertTrue(marker.exists())
        aliases = renorm_deps.mason_wrapper_aliases(
            deps, {"pyright": "mason/bin/pyright-langserver"}, explicit_stage)
        self.assertEqual(aliases.get("pyright"), "mason/bin/pyright")
        self.assertEqual(aliases.get("pyright-langserver"),
                         "mason/bin/pyright-langserver")
        marker.unlink()
        escaped = self.marked_tool(self.base / "stage-outside/pyright",
                                   outside_marker, "pyright 1.1.414")
        (stage / "mason/bin/pyright").unlink()
        (stage / "mason/bin/pyright").symlink_to(escaped)
        version, ready = deps._mason_probe(
            "pyright", explicit_stage / "mason/bin/pyright-langserver",
            runtime=explicit_stage)
        self.assertFalse(ready)
        self.assertFalse(marker.exists())
        self.assertFalse(outside_marker.exists())
        aliases = renorm_deps.mason_wrapper_aliases(
            deps, {"pyright": "mason/bin/pyright-langserver"}, explicit_stage)
        self.assertNotIn("pyright", aliases)

    def test_symlinked_private_runtime_root_is_rejected_before_execution(self):
        real_runtime = self.base / "real-runtime"
        real_runtime.mkdir()
        self.runtime.rmdir()
        self.runtime.symlink_to(real_runtime, target_is_directory=True)
        release_marker = self.base / "runtime-symlink-release-marker"
        release = self.marked_tool(
            real_runtime / "tools/termpdf/termpdf", release_marker, "termpdf 1.0")
        mason_marker = self.base / "runtime-symlink-mason-marker"
        package = real_runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        self.marked_tool(package / "pyright-langserver", mason_marker,
                         "pyright 1.1.414")
        self.marked_tool(package / "pyright", mason_marker, "pyright 1.1.414")
        (real_runtime / "mason/bin").mkdir(parents=True)
        (real_runtime / "mason/bin/pyright-langserver").symlink_to(
            "../packages/pyright/pyright-langserver")
        (real_runtime / "mason/bin/pyright").symlink_to(
            "../packages/pyright/pyright")
        deps = renorm_deps.Dependencies(self.app)
        for name, marker in (("termpdf", release_marker), ("pyright", mason_marker)):
            with self.subTest(name=name):
                decision = deps.resolve(name, self.config, policy="private",
                                        probe=True, recheck=True)
                self.assertIsNone(decision["target"])
                self.assertEqual(decision["status"], "incompatible")
                self.assertTrue(decision["result"].get("invalid_private"), decision)
                self.assertIn("symlink", decision["result"]["error"])
                self.assertFalse(marker.exists(), "symlinked runtime target executed")
                cached = renorm_validation.cached_candidate(
                    deps, name, self.runtime / ("tools/termpdf/termpdf"
                        if name == "termpdf" else "mason/bin/pyright-langserver"))
                self.assertFalse(cached["ok"])
                self.assertTrue(cached.get("invalid_private"), cached)
                self.assertFalse(marker.exists())

    def test_cached_mason_companion_retargeting_is_rejected_before_execution(self):
        self.config["languages"]["python"]["lsp"] = True
        self.config["preset"] = "custom"
        marker = self.base / "companion-cache-marker"
        outside_marker = self.base / "companion-outside-marker"
        package = self.runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        primary = self.marked_tool(package / "pyright-langserver", marker,
                                   "pyright 1.1.414")
        companion = self.marked_tool(package / "pyright", marker,
                                     "pyright 1.1.414")
        (self.runtime / "mason/bin").mkdir(parents=True)
        (self.runtime / "mason/bin/pyright-langserver").symlink_to(primary)
        (self.runtime / "mason/bin/pyright").symlink_to(companion)
        self.app.STATE.mkdir(parents=True, exist_ok=True)
        deps = renorm_deps.Dependencies(self.app)
        deps.sync_mason_records(["pyright"], before={})
        path = self.runtime / "mason/bin/pyright-langserver"
        first = renorm_validation.probe_candidate(deps, "pyright", path, recheck=True)
        self.assertTrue(first["ok"], first)
        self.assertTrue(marker.exists())
        marker.unlink()
        escaped = self.marked_tool(
            self.base / "outside-companion/pyright", outside_marker,
            "pyright 1.1.414")
        (self.runtime / "mason/bin/pyright").unlink()
        (self.runtime / "mason/bin/pyright").symlink_to(escaped)
        cached = renorm_validation.cached_candidate(deps, "pyright", path)
        self.assertFalse(cached["ok"])
        self.assertTrue(cached.get("invalid_private"), cached)
        self.assertIn("outside", cached["error"].lower())
        self.assertFalse(marker.exists())
        self.assertFalse(outside_marker.exists())
        active = renorm_validation.probe_candidate(deps, "pyright", path, recheck=True)
        self.assertFalse(active["ok"])
        self.assertTrue(active.get("invalid_private"), active)
        self.assertFalse(marker.exists())
        self.assertFalse(outside_marker.exists())

    def test_symlinked_xdg_ancestor_preserves_private_installations(self):
        real_data = self.base / "real-data"
        runtime = real_data / "renormterm/runtime"
        runtime.mkdir(parents=True)
        xdg_data = self.base / "xdg-data"
        xdg_data.symlink_to(real_data, target_is_directory=True)
        runtime_path = xdg_data / "renormterm/runtime"
        release_marker = self.base / "xdg-release-marker"
        target = self.marked_tool(runtime_path / "tools/termpdf/termpdf",
                                  release_marker, "termpdf 1.0")
        app = SimpleNamespace(**vars(self.app))
        app.RUNTIME_DATA = runtime_path
        self.config["features"]["pdf_preview"] = True
        deps = renorm_deps.Dependencies(app)
        entry = runtime_path / "tools/termpdf/termpdf"
        (runtime_path / "dependencies.json").write_text(json.dumps({
            "schema": 3, "selected": {"termpdf": "tools/termpdf/termpdf"},
            "verified": {"termpdf": renorm_deps.signature(entry)},
            "releases": {"termpdf": deps.releases["termpdf"]["sha256"]},
        }))
        deps.ensure_command("termpdf", entry)
        status = renorm_validation.validate_startup(
            app, self.config, platform="linux", names={"termpdf"})
        self.assertTrue(status["tools"]["termpdf"]["ok"], status["tools"]["termpdf"])
        self.assertEqual(status["approved"].get("termpdf"), str(entry))
        self.assertTrue(release_marker.exists())

        mason_marker = self.base / "xdg-mason-marker"
        package = runtime_path / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        self.marked_tool(package / "pyright-langserver", mason_marker,
                         "pyright 1.1.414")
        self.marked_tool(package / "pyright", mason_marker, "pyright 1.1.414")
        (runtime_path / "mason/bin").mkdir(parents=True)
        (runtime_path / "mason/bin/pyright-langserver").symlink_to(
            "../packages/pyright/pyright-langserver")
        (runtime_path / "mason/bin/pyright").symlink_to(
            "../packages/pyright/pyright")
        version, ready = deps._mason_probe(
            "pyright", runtime_path / "mason/bin/pyright-langserver",
            runtime=runtime_path)
        self.assertTrue(ready, version)
        self.assertTrue(mason_marker.exists())

    def test_resolver_boundary_failure_clears_target_and_status(self):
        real_runtime = self.base / "resolver-real-runtime"
        real_runtime.mkdir()
        self.runtime.rmdir()
        self.runtime.symlink_to(real_runtime, target_is_directory=True)
        self.marked_tool(real_runtime / "tools/termpdf/termpdf",
                         self.base / "resolver-release-marker", "termpdf 1.0")
        package = real_runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        self.marked_tool(package / "pyright-langserver",
                         self.base / "resolver-mason-marker", "pyright 1.1.414")
        self.marked_tool(package / "pyright",
                         self.base / "resolver-mason-marker", "pyright 1.1.414")
        (real_runtime / "mason/bin").mkdir(parents=True)
        (real_runtime / "mason/bin/pyright-langserver").symlink_to(
            "../packages/pyright/pyright-langserver")
        (real_runtime / "mason/bin/pyright").symlink_to(
            "../packages/pyright/pyright")
        deps = renorm_deps.Dependencies(self.app)
        with patch.object(deps, "candidate_evidence", autospec=True,
                          return_value={"ok": True, "version": "1.0",
                                        "error": "", "cached": False,
                                        "unverified": False}):
            for name in ("termpdf", "pyright"):
                with self.subTest(name=name):
                    decision = deps.resolve(name, self.config, policy="private")
                    self.assertIsNone(decision["target"])
                    self.assertEqual(decision["status"], "incompatible")
                    self.assertTrue(decision["result"].get("invalid_private"))
                    self.assertFalse(decision["candidates"][-1]["ok"])

    def test_external_mason_layout_keeps_shared_compatibility(self):
        external = self.base / "external/mason/bin"
        real_tools = self.base / "external/portable-pyright"
        primary_marker = self.base / "external-primary-marker"
        companion_marker = self.base / "external-companion-marker"
        primary = self.marked_tool(real_tools / "pyright-langserver",
                                   primary_marker, "pyright 1.1.414")
        companion = self.marked_tool(real_tools / "pyright",
                                     companion_marker, "pyright 1.1.414")
        external.mkdir(parents=True)
        (external / "pyright-langserver").symlink_to(primary)
        (external / "pyright").symlink_to(companion)
        self.config["languages"]["python"]["lsp"] = True
        self.config["preset"] = "custom"
        self.config["dependencies"]["overrides"]["pyright"] = "shared"
        with patch.object(renorm_deps.Dependencies, "public_path",
                          return_value=[external]):
            deps = renorm_deps.Dependencies(self.app)
            decision = deps.resolve("pyright", self.config, policy="shared",
                                    probe=True, recheck=True)
        self.assertEqual(decision["status"], "compatible", decision)
        self.assertEqual(decision["target"], external / "pyright-langserver")
        self.assertEqual(decision["provider"], "shared")
        self.assertTrue(companion_marker.exists())
        self.assertFalse(primary_marker.exists())

    def test_private_escape_does_not_fall_back_to_compatible_shared(self):
        self.config["features"]["pdf_preview"] = True
        self.marked_tool(self.public / "termpdf",
                         self.base / "shared-marker", "termpdf 1.0")
        private_marker = self.base / "private-marker"
        self.config["dependencies"]["overrides"]["termpdf"] = "private"
        outside = self.base / "outside-private"
        outside.mkdir()
        self.marked_tool(outside / "termpdf", private_marker, "termpdf 1.0")
        tools = self.runtime / "tools"
        tools.mkdir(parents=True)
        (tools / "termpdf").symlink_to(outside, target_is_directory=True)
        with patch.object(renorm_deps.Dependencies, "public_path",
                          return_value=[self.public]):
            status = self.evaluate({"termpdf"})
        self.assertFalse(status["tools"]["termpdf"]["ok"])
        self.assertEqual(status["tools"]["termpdf"]["provider"], "private")
        self.assertNotIn("termpdf", status["approved"])
        self.assertFalse(status["features"]["pdf_preview"])
        self.assertFalse(private_marker.exists(), "configured Private escape executed")

    def evaluate(self, names):
        return renorm_validation.evaluate(
            self.app, self.config, platform="linux", names=names)

    def test_startup_summary_filters_ordinary_optional_absence(self):
        config = self.catalog.default_config()
        status = {
            "tools": {
                "termpdf": {"ok": False, "status": "uninstalled",
                            "error": "Private termpdf is not installed"},
                "typst": {"ok": False, "status": "not-checked",
                          "unverified": True,
                          "error": "compatibility has not been checked"},
                "pyright": {"ok": False, "status": "incompatible",
                            "target": str(self.runtime / "mason/bin/pyright-langserver"),
                            "binding_ok": True,
                            "error": "Mason runtime prerequisite is unavailable: node, npm"},
                "node": {"ok": False, "status": "uninstalled",
                         "error": "Shared node is not installed"},
                "npm": {"ok": False, "status": "not-checked",
                        "unverified": True, "error": "not checked"},
            },
            "features": {"pdf_preview": False, "typst_static_preview": False,
                         "python": {}},
            "unavailable": [
                "feature.pdf_preview", "feature.typst_static_preview",
                "python.lsp",
            ],
        }
        # Full diagnostic helpers remain complete for Manager and Doctor.
        self.assertEqual(len(renorm_validation.unavailable_lines(
            self.catalog, config, status)), 3)
        self.assertEqual(renorm_validation.unavailable_summary(
            self.catalog, config, status), "")
        # Explicitly Off features and components are not startup warnings either.
        config["features"]["pdf_preview"] = False
        config["languages"]["python"]["lsp"] = False
        self.assertEqual(renorm_validation.unavailable_summary(
            self.catalog, config, status), "")

    def test_startup_summary_reports_concerns_and_derived_prerequisites(self):
        config = self.catalog.default_config()

        def summary(tools, unavailable):
            return renorm_validation.unavailable_summary(self.catalog, config, {
                "tools": tools, "features": {}, "unavailable": unavailable})

        incompatible = summary({
            "termpdf": {"ok": False, "status": "incompatible",
                        "target": None, "provider": "private",
                        "error": "private release content changed"},
        }, ["feature.pdf_preview"])
        self.assertIn("PDF Preview", incompatible)
        self.assertIn("private release content changed", incompatible)

        invalid_private = summary({
            "termpdf": {"ok": False, "status": "not-checked", "unverified": True,
                        "invalid_private": True, "provider": "private",
                        "error": "private release content evidence is unavailable"},
        }, ["feature.pdf_preview"])
        self.assertIn("PDF Preview", invalid_private)
        self.assertIn("content evidence", invalid_private)

        noisy = summary({
            "pyright": {"ok": False, "status": "incompatible",
                        "target": str(self.runtime / "mason/bin/pyright-langserver"),
                        "binding_ok": True,
                        "error": "Mason runtime prerequisite is unavailable: node, npm"},
            "node": {"ok": False, "status": "uninstalled",
                     "error": "Shared node is not installed"},
            "npm": {"ok": False, "status": "not-checked", "unverified": True,
                    "error": "compatibility has not been checked"},
        }, ["python.lsp"])
        self.assertEqual(noisy, "")

        prerequisite_incompatible = summary({
            "pyright": {"ok": False, "status": "incompatible",
                        "target": str(self.runtime / "mason/bin/pyright-langserver"),
                        "binding_ok": True,
                        "error": "Mason runtime prerequisite is unavailable: node, npm"},
            "node": {"ok": False, "status": "incompatible",
                     "target": None, "error": "node installation is incompatible"},
            "npm": {"ok": True},
        }, ["python.lsp"])
        self.assertIn("Python LSP", prerequisite_incompatible)

        activation = summary({
            "termpdf": {"ok": True},
            "tinymist": {"ok": False, "status": "activation",
                         "binding_ok": False, "binding_error": "activation is pending",
                         "error": "activation is pending",
                         "target": str(self.runtime / "mason/bin/tinymist")},
        }, ["feature.typst_preview"])
        self.assertIn("Typst Live Preview", activation)
        self.assertIn("activation is pending", activation)

    def test_command_specific_runtime_core_excludes_installer_tools(self):
        editor = renorm_validation.command_tools(
            self.catalog, self.config, "linux", "editor")
        workspace = renorm_validation.command_tools(
            self.catalog, self.config, "linux", "workspace")
        self.assertIn("nvim", editor)
        self.assertNotIn("zellij", editor)
        self.assertIn("zellij", workspace)
        self.assertNotIn("cc", editor)
        self.assertIn("git", editor)

    def test_relative_execution_wrapper_matches_validated_target(self):
        self.private("rg")
        commands = self.runtime / "commands"
        commands.mkdir(exist_ok=True)
        (commands / "rg").write_text(renorm_deps.command_script("rg", "tools/rg/rg"))
        (commands / "rg").chmod(0o755)
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          return_value=("rg 0.75.0", "")):
            status = self.validate({"rg"})
        self.assertTrue(status["tools"]["rg"]["ok"], status["tools"]["rg"])

    def test_staged_evaluation_does_not_require_the_applied_wrapper(self):
        private = self.private("rg")
        self.tool(self.public / "rg", "rg 16.0.0")
        commands = self.runtime / "commands"
        commands.mkdir(exist_ok=True)
        (commands / "rg").write_text(renorm_deps.command_script("rg", str(private)))
        self.config["dependencies"]["overrides"]["rg"] = "shared"
        with patch.object(renorm_deps.Dependencies, "public_path",
                          return_value=[self.public]):
            staged = renorm_validation.evaluate(
                self.app, self.config, platform="linux", names={"rg"},
                require_binding=False)
            applied = renorm_validation.evaluate(
                self.app, self.config, platform="linux", names={"rg"})
        self.assertTrue(staged["tools"]["rg"]["ok"], staged["tools"]["rg"])
        self.assertEqual(staged["targets"]["rg"], str(self.public / "rg"))
        self.assertFalse(applied["tools"]["rg"]["ok"])
        self.assertIn("activation", applied["tools"]["rg"]["error"])

    def test_missing_mason_dependency_retains_resolver_status(self):
        self.config["languages"]["python"]["lsp"] = True
        self.config["preset"] = "custom"
        with patch.object(renorm_deps.Dependencies, "public_path",
                          return_value=[self.public]):
            status = self.validate({"pyright"})
        self.assertFalse(status["tools"]["pyright"]["ok"])
        self.assertEqual(status["tools"]["pyright"]["status"], "uninstalled")

    def test_private_release_integrity_fails_closed_without_evidence(self):
        self.config["features"]["pdf_preview"] = True
        self.private("termpdf")
        (self.runtime / "dependencies.json").unlink()
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          return_value=("termpdf 1.0", "")):
            status = self.validate({"termpdf"})
        self.assertFalse(status["tools"]["termpdf"]["ok"])
        self.assertTrue(status["tools"]["termpdf"]["unverified"])
        self.assertIn("pin is unavailable", status["tools"]["termpdf"]["error"])

    def test_mason_receipt_must_match_pinned_version(self):
        self.config["features"]["typst_preview"] = True
        self.private("termpdf")
        self.mason("tinymist", "v0.0.0")
        with patch.dict(os.environ, {"PATH": str(self.public)}):
            status = self.validate({"tinymist", "termpdf"})
        self.assertFalse(status["tools"]["tinymist"]["ok"])
        self.assertIn("does not match pinned", status["tools"]["tinymist"]["error"])

    def test_mason_probe_cache_avoids_repeated_startup_probes(self):
        self.config["features"]["typst_preview"] = True
        self.private("termpdf")
        self.mason("tinymist", "v0.15.12")
        calls = []

        def probe(deps, name, path, env=None):
            calls.append(name)
            return "tinymist 1.0", True

        with patch.dict(os.environ, {"PATH": str(self.public)}), \
                patch.object(renorm_deps.Dependencies, "_mason_probe", autospec=True,
                             side_effect=probe):
            first = self.validate({"tinymist", "termpdf"})
            second = self.validate({"tinymist", "termpdf"})
        self.assertTrue(first["tools"]["tinymist"]["ok"])
        self.assertTrue(second["tools"]["tinymist"]["cached"])
        self.assertEqual(calls, ["tinymist"])

    def test_independent_contexts_keep_their_own_consumers(self):
        import shutil
        import subprocess
        nvim = shutil.which("nvim")
        if nvim is None:
            self.skipTest("Neovim is required for the context integration test")
        state = self.base / "context-state"
        config_dir = self.base / "context-config/renormterm"
        config_dir.mkdir(parents=True)
        config = self.catalog.default_config()
        config["features"]["pdf_preview"] = True
        path = config_dir / "config.json"
        path.write_text(json.dumps(config, indent=2) + "\n")
        digest = __import__("hashlib").sha256(path.read_bytes().rstrip(b"\n")).hexdigest()
        app = SimpleNamespace(STATE=state)
        for context, available in (("context-a", True), ("context-b", False)):
            renorm_validation.write_status(app, {
                "version": 3, "config": digest, "context": context,
                "environment": {}, "targets": {}, "approved": {}, "reasons": {},
                "platform": "linux",
                "status": "ok", "features": {"pdf_preview": available},
                "components": {}, "tools": {},
                "activation": {"features": {"pdf_preview": True},
                               "components": {}, "overrides": {}},
            })
        for context, expected in (("context-a", "on"), ("context-b", "off")):
            env = dict(os.environ, RENORM_ROOT=str(ROOT), RENORM_STATE=str(state),
                       RENORM_VALIDATION_CONTEXT=context,
                       RENORM_TEST_EXPECT=expected,
                       XDG_CONFIG_HOME=str(config_dir.parent),
                       XDG_STATE_HOME=str(state), XDG_RUNTIME_DIR=str(self.base / "run"),
                       NVIM_APPNAME="renormterm/nvim")
            result = subprocess.run(
                [nvim, "--headless", "-i", "NONE", "-n", "-u", "NONE",
                 "-l", str(ROOT / "tests/context-features.lua")],
                env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_configuration_change_during_validation_is_not_published(self):
        self.private("rg")
        config_path = self.config_dir / "config.json"

        def evidence(deps, name, path, recheck=False, probe=True):
            config = dict(self.config)
            config["preset"] = "recommended"
            config_path.write_text(json.dumps(config))
            return {"ok": True, "version": "rg 0.75.0", "error": "",
                    "target": str(path), "cached": False}

        with patch.object(renorm_deps.Dependencies, "candidate_evidence",
                          autospec=True, side_effect=evidence):
            with self.assertRaisesRegex(RuntimeError, "changed during validation"):
                self.validate({"rg"})

    def test_status_context_is_scoped_to_environment(self):
        self.private("rg")
        first_path = self.base / "path-one"
        second_path = self.base / "path-two"
        first_path.mkdir(exist_ok=True)
        second_path.mkdir(exist_ok=True)
        with patch.dict(os.environ, {"PATH": str(first_path)}):
            first = self.validate({"rg"})
        with patch.dict(os.environ, {"PATH": str(second_path)}):
            second = self.validate({"rg"})
        self.assertNotEqual(first["context"], second["context"])
        self.assertIsNotNone(renorm_validation.load_status(
            self.app, context=first["context"]))
        self.assertIsNotNone(renorm_validation.load_status(
            self.app, context=second["context"]))
        self.private("rg")
        first_path = self.base / "path-one"
        second_path = self.base / "path-two"
        first_path.mkdir(exist_ok=True)
        second_path.mkdir(exist_ok=True)
        with patch.dict(os.environ, {"PATH": str(first_path)}):
            first = self.validate({"rg"})
        with patch.dict(os.environ, {"PATH": str(second_path)}):
            second = self.validate({"rg"})
        self.assertNotEqual(first["context"], second["context"])
        self.assertIsNotNone(renorm_validation.load_status(
            self.app, context=first["context"]))
        self.assertIsNotNone(renorm_validation.load_status(
            self.app, context=second["context"]))

    def test_transient_probe_failures_retry_but_stable_errors_cache(self):
        path = self.private("rg")
        deps = renorm_deps.Dependencies(self.app)
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          side_effect=[("rg 0.75.0", "timed out"),
                                       ("rg 0.75.0", "timed out"),
                                       ("rg 0.75.0", "timed out"),
                                       ("rg 0.75.0", "timed out")]) as check:
            status = renorm_validation.probe_candidate(deps, "rg", path)
            self.assertFalse(status["ok"])
            self.assertEqual(check.call_count, 2)
            renorm_validation.probe_candidate(deps, "rg", path)
            self.assertEqual(check.call_count, 4)
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          return_value=("rg 0.1.0", "requires >= 0.75")) as check:
            renorm_validation.probe_candidate(deps, "rg", path)
            renorm_validation.probe_candidate(deps, "rg", path)
            self.assertEqual(check.call_count, 1)

    def test_python_feature_consumer_uses_validation_status(self):
        config_path = self.config_dir
        config = self.catalog.default_config()
        config["features"]["github"] = True
        (config_path / "config.json").write_text(json.dumps(config))
        with patch.multiple(app_module, CONFIG=config_path, STATE=self.app.STATE,
                            RUNTIME_DATA=self.runtime):
            self.assertFalse(app_module.feature_enabled("github"))
            os.environ["RENORM_VALIDATION_CONTEXT"] = "manual"
            self.write_status({"github": False}, {})
            self.assertFalse(app_module.feature_enabled("github"))
            self.write_status({"github": True}, {})
            self.assertTrue(app_module.feature_enabled("github"))

    def test_unrelated_configuration_change_keeps_python_feature_validation(self):
        config = self.catalog.default_config()
        config["features"]["github"] = True
        self.config = config
        (self.config_dir / "config.json").write_text(json.dumps(config, indent=2) + "\n")
        os.environ["RENORM_VALIDATION_CONTEXT"] = "manual"
        self.write_status({"github": True}, {})
        changed = json.loads(json.dumps(config))
        changed["preset"] = "full"
        (self.config_dir / "config.json").write_text(json.dumps(changed, indent=2) + "\n")
        with patch.multiple(app_module, CONFIG=self.config_dir, STATE=self.app.STATE,
                            RUNTIME_DATA=self.runtime):
            self.assertTrue(app_module.feature_enabled("github"))

    def test_editor_consumers_respect_effective_availability(self):
        import shutil
        import subprocess
        nvim = shutil.which("nvim")
        if nvim is None:
            self.skipTest("Neovim is required for the consumer integration test")
        config = self.base / "config"
        state = self.base / "state"
        data = self.base / "data"
        for path in (config, state, data, self.base / "run"):
            path.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, RENORM_ROOT=str(ROOT), RENORM_STATE=str(state),
                   RENORM_DATA=str(data), XDG_CONFIG_HOME=str(config),
                   XDG_STATE_HOME=str(state), XDG_RUNTIME_DIR=str(self.base / "run"),
                   NVIM_APPNAME="renormterm/nvim")
        result = subprocess.run(
            [nvim, "--headless", "-i", "NONE", "-n", "-u", "NONE",
             "-l", str(ROOT / "tests/effective-features.lua")],
            env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_editor_consumers_do_not_fallback_without_checked_commands(self):
        import shutil
        import subprocess
        nvim = shutil.which("nvim")
        if nvim is None:
            self.skipTest("Neovim is required for the consumer integration test")
        config = self.base / "config"
        state = self.base / "state"
        data = self.base / "data"
        for path in (config, state, data, self.base / "run"):
            path.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, RENORM_ROOT=str(ROOT), RENORM_STATE=str(state),
                   RENORM_DATA=str(data), RENORM_CONFIG=str(ROOT / "config/nvim"),
                   RENORM_VALIDATION_CONTEXT="strict-consumers-test",
                   XDG_CONFIG_HOME=str(config), XDG_STATE_HOME=str(state),
                   XDG_RUNTIME_DIR=str(self.base / "run"),
                   NVIM_APPNAME="renormterm/nvim")
        result = subprocess.run(
            [nvim, "--headless", "-i", "NONE", "-n", "-u", "NONE",
             "-l", str(ROOT / "tests/strict-consumers.lua")],
            env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


    def test_python_generated_mason_wrappers_work_in_lua_consumers(self):
        import hashlib
        import shlex
        import subprocess
        nvim = shutil.which("nvim")
        if nvim is None:
            self.skipTest("Neovim is required for the wrapper integration test")
        self.config["preset"] = "custom"
        self.config["languages"]["python"]["lsp"] = True
        self.config["languages"]["json"] = {"lsp": True, "formatter": True}
        config_text = json.dumps(self.config, indent=2) + "\n"
        self.write_config_file(config_text)

        choices = {}
        deps = renorm_deps.Dependencies(self.app)
        for name, executable, version, pin in (
            ("pyright", "pyright-langserver", "pyright", "1.1.414"),
            ("json-lsp", "vscode-json-language-server", None, "4.10.0"),
            ("ruff", "ruff", None, "0.17.6"),
        ):
            package = self.runtime / "mason/packages" / name
            package.mkdir(parents=True)
            (package / "mason-receipt.json").write_text(json.dumps({
                "source": {"id": f"pkg:github/example/{name}@{pin}"}}))
            primary = self.tool(package / executable, f"{name} 1.0")
            if version:
                self.tool(package / version, f"{name} 1.0")
            (self.runtime / "mason/bin").mkdir(parents=True, exist_ok=True)
            link = self.runtime / "mason/bin" / executable
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to(f"../packages/{name}/{executable}")
            choices[name] = f"mason/bin/{executable}"
            if version:
                version_link = self.runtime / "mason/bin" / version
                if version_link.is_symlink() or version_link.exists():
                    version_link.unlink()
                version_link.symlink_to(f"../packages/{name}/{version}")
        self.app.STATE.mkdir(parents=True, exist_ok=True)
        deps.sync_mason_records(["pyright", "json-lsp", "ruff"], before={})
        (self.runtime / "mason-selected.txt").write_text(
            "pyright\njson-lsp\nruff\n")
        for name, version in (("node", "v22.0.0"), ("npm", "10.0.0")):
            tool = self.tool(self.public / name, version)
            choices[name] = str(tool)
        aliases = renorm_deps.mason_wrapper_aliases(deps, choices, self.runtime)
        renorm_deps.write_selection(self.runtime, choices, {
            "schema": 3, "selected": choices, "verified": {}, "releases": {},
        }, aliases=aliases)
        # Confirm the Python generator wrote the realistic primary/version split.
        self.assertEqual(
            renorm_deps.command_target(self.runtime, "pyright-langserver"),
            self.runtime / "mason/bin/pyright-langserver")
        self.assertEqual(
            renorm_deps.command_target(self.runtime, "pyright"),
            self.runtime / "mason/bin/pyright")

        with patch.dict(os.environ, {"PATH": str(self.public)}):
            status = renorm_validation.evaluate(
                self.app, self.config, platform="linux",
                names={"pyright", "json-lsp", "ruff", "node", "npm"})
        self.assertTrue(status["tools"]["pyright"]["ok"], status["tools"]["pyright"])
        self.assertEqual(status["approved"]["pyright"],
                         str(self.runtime / "mason/bin/pyright-langserver"))
        data = config_text.rstrip("\n").encode()
        status = dict(status, config=hashlib.sha256(data).hexdigest())
        state = self.base / "wrapper-state"
        state.mkdir()
        renorm_validation.write_status(SimpleNamespace(STATE=state), status)
        script = self.base / "wrapper-consumer.lua"
        script.write_text(f"""local root = {json.dumps(str(ROOT))}
local data = {json.dumps(str(self.runtime))}
package.path = root .. "/config/nvim/lua/?.lua;" ..
  root .. "/config/nvim/lua/?/init.lua;" .. package.path
local features = require("renorm.features")
local function expect(path, wrapper)
  assert(features.executable(path) == data .. "/commands/" .. wrapper,
    path .. " wrapper mismatch: " .. tostring(features.executable(path)))
end
expect("pyright", "pyright-langserver")
expect("json-lsp", "vscode-json-language-server")
expect("ruff", "ruff")
assert(features.lsp_command("pyright") == data .. "/commands/pyright-langserver")
assert(features.lsp_command("jsonls") == data .. "/commands/vscode-json-language-server")
-- Rewriting the checked wrapper in place must invalidate the cache immediately.
local wrapper = data .. "/commands/pyright-langserver"
local original = vim.fn.readfile(wrapper)
vim.fn.writefile({{ "#!/bin/sh", 'target="/missing/pyright-langserver"',
  'exec "$target" "$@"' }}, wrapper)
vim.fn.setfperm(wrapper, "rwxr-xr-x")
assert(features.lsp_command("pyright") == nil, "incorrect wrapper was accepted")
vim.fn.writefile(original, wrapper)
vim.fn.setfperm(wrapper, "rwxr-xr-x")
assert(features.lsp_command("pyright") == wrapper, "restored wrapper was not accepted")
print("python-generated wrappers: ok")
""")
        env = dict(os.environ, RENORM_ROOT=str(ROOT), RENORM_STATE=str(state),
                   RENORM_DATA=str(self.runtime), RENORM_VALIDATION_CONTEXT=status["context"],
                   XDG_CONFIG_HOME=str(self.config_dir.parent),
                   XDG_STATE_HOME=str(state), XDG_RUNTIME_DIR=str(self.base / "run"),
                   NVIM_APPNAME="renormterm/nvim")
        result = subprocess.run(
            [nvim, "--headless", "-i", "NONE", "-n", "-u", "NONE", "-l", str(script)],
            env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("python-generated wrappers: ok", result.stdout)

    def write_config_file(self, text):
        path = self.config_dir / "config.json"
        path.write_text(text)

if __name__ == "__main__":
    unittest.main()
