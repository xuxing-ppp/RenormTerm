#!/usr/bin/env python3
"""Focused tests for dependency validation, probe caching and availability."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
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

    def tool(self, path, version="fixture 1.0"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "#!/bin/sh\n"
            f"case \"$1\" in --version) echo '{version}';; "
            "--help) echo '--bash';; *) echo '--bash';; esac\n")
        path.chmod(0o755)
        return path

    def private(self, name):
        return self.tool(self.runtime / "tools" / name / name, f"{name} 1.0")

    def validate(self, names=None, **options):
        return renorm_validation.validate_startup(
            self.app, self.config, platform="linux", names=names, **options)

    def test_cache_hit_miss_invalidation_and_explicit_recheck(self):
        self.private("fzf")
        calls = []
        result = ("fzf 0.75.0", "")

        def check(deps, name, path, env=None):
            calls.append(name)
            return result

        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          side_effect=check):
            first = self.validate({"fzf"})
            second = self.validate({"fzf"})
            self.assertFalse(first["tools"]["fzf"]["cached"])
            self.assertTrue(second["tools"]["fzf"]["cached"])
            self.assertEqual(calls, ["fzf"])
            self.private("fzf").write_text("#!/bin/sh\nexit 0\n")
            self.private("fzf").chmod(0o755)
            third = self.validate({"fzf"})
            self.assertFalse(third["tools"]["fzf"]["cached"])
            self.assertEqual(calls, ["fzf", "fzf"])
            self.validate({"fzf"}, recheck=True)
            self.assertEqual(calls, ["fzf", "fzf", "fzf"])

    def test_corrupt_cache_is_ignored_and_does_not_block_validation(self):
        self.private("fzf")
        cache = renorm_validation.cache_root(self.app)
        cache.mkdir(parents=True)
        (cache / "damaged.json").write_text("{ invalid")
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          return_value=("fzf 0.75.0", "")) as check:
            status = self.validate({"fzf"})
        self.assertTrue(status["tools"]["fzf"]["ok"])
        self.assertEqual(check.call_count, 1)

    def test_concurrent_writes_keep_unrelated_cache_records(self):
        self.private("fzf")
        self.private("rg")
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          side_effect=lambda deps, name, path, env=None: (name, "")):
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda name: self.validate({name}), ("fzf", "rg")))
        records = list(renorm_validation.cache_root(self.app).glob("*.json"))
        self.assertGreaterEqual(len(records), 2)

    def test_installation_replaced_during_probe_is_discarded(self):
        path = self.private("fzf")
        deps = renorm_deps.Dependencies(self.app)

        def replace(deps, name, target, env=None):
            target.write_text("#!/bin/sh\necho replaced\n")
            return "fzf 0.75.0", ""

        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          side_effect=replace):
            status = renorm_validation.probe_tool(deps, "fzf", path)
        self.assertFalse(status["ok"])
        self.assertIn("changed", status["error"])
        self.assertEqual(list(renorm_validation.cache_root(self.app).glob("*.json")), [])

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
        self.private("fzf")
        self.private("rg")
        self.config["features"]["pdf_preview"] = True
        failures = {"termpdf"}

        def probe(deps, name, path, recheck=False):
            return {"ok": name not in failures, "version": name,
                    "error": "" if name not in failures else "missing",
                    "target": str(path), "cached": False}

        with patch.object(renorm_deps.Dependencies, "resolve_target",
                          autospec=True, return_value=self.private("termpdf")), \
                patch.object(renorm_validation, "probe_tool", side_effect=probe):
            status = self.validate()
            self.assertFalse(status["features"]["pdf_preview"])
            failures.clear()
            status = self.validate()
            self.assertTrue(status["features"]["pdf_preview"])

    def test_core_failure_is_actionable_and_recorded(self):
        def probe(deps, name, path, recheck=False):
            ok = name != "fzf"
            return {"ok": ok, "version": name, "error": "" if ok else "missing",
                    "target": str(path), "cached": False}

        with patch.object(renorm_deps.Dependencies, "resolve_target",
                          autospec=True, return_value=self.private("fzf")), \
                patch.object(renorm_validation, "probe_tool", side_effect=probe):
            with self.assertRaisesRegex(RuntimeError, "fzf.*renorm manage doctor"):
                self.validate()
        status = renorm_validation.load_status(self.app)
        self.assertEqual(status["status"], "error")
        self.assertTrue(any("fzf" in item for item in status["core_errors"]))

    def test_shared_policy_selects_the_shared_target(self):
        private = self.private("fzf")
        shared = self.tool(self.public / "fzf", "fzf 0.75.0")
        self.config["dependencies"]["overrides"]["fzf"] = "shared"
        with patch.dict(os.environ, {"PATH": str(self.public)}), \
                patch.object(renorm_deps.Dependencies, "check", autospec=True,
                             return_value=("fzf 0.75.0", "")):
            status = self.validate({"fzf"})
        self.assertEqual(status["tools"]["fzf"]["target"], str(shared))
        self.assertNotEqual(status["tools"]["fzf"]["target"], str(private))

    def test_transient_probe_failures_retry_but_stable_errors_cache(self):
        path = self.private("fzf")
        deps = renorm_deps.Dependencies(self.app)
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          side_effect=[("fzf 0.75.0", "timed out"),
                                       ("fzf 0.75.0", "timed out"),
                                       ("fzf 0.75.0", "timed out"),
                                       ("fzf 0.75.0", "timed out")]) as check:
            status = renorm_validation.probe_tool(deps, "fzf", path)
            self.assertFalse(status["ok"])
            self.assertEqual(check.call_count, 2)
            renorm_validation.probe_tool(deps, "fzf", path)
            self.assertEqual(check.call_count, 4)
        with patch.object(renorm_deps.Dependencies, "check", autospec=True,
                          return_value=("fzf 0.1.0", "requires >= 0.75")) as check:
            renorm_validation.probe_tool(deps, "fzf", path)
            renorm_validation.probe_tool(deps, "fzf", path)
            self.assertEqual(check.call_count, 1)

    def test_python_feature_consumer_uses_validation_status(self):
        config_path = self.base / "config/renormterm"
        config_path.mkdir(parents=True)
        config = self.catalog.default_config()
        config["features"]["github"] = True
        (config_path / "config.json").write_text(json.dumps(config))
        with patch.multiple(app_module, CONFIG=config_path, STATE=self.app.STATE,
                            RUNTIME_DATA=self.runtime):
            self.assertFalse(app_module.feature_enabled("github"))
            renorm_validation.write_status(self.app, {
                "version": 1, "features": {"github": False}, "components": {}})
            self.assertFalse(app_module.feature_enabled("github"))
            renorm_validation.write_status(self.app, {
                "version": 1, "features": {"github": True}, "components": {}})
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


if __name__ == "__main__":
    unittest.main()
