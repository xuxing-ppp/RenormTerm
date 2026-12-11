#!/usr/bin/env python3
"""Feature catalog, configuration migration and optional dependency checks."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from contextlib import redirect_stdout
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import io
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

import renorm_config
import renorm_deps
import renorm_maintenance
from renorm_config import (Catalog, config_path, from_options, load, migrate_legacy,
                           save)
from renorm_deps import Dependencies
from renorm_manage import Manager


def load_app():
    loader = SourceFileLoader("renorm_config_fixture", str(ROOT / "bin/renorm"))
    spec = spec_from_loader(loader.name, loader)
    module = module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


def fake_app(base):
    return SimpleNamespace(
        ROOT=ROOT,
        HOME=base / "home",
        CONFIG=base / "config/renormterm",
        DATA=base / "data",
        STATE=base / "state",
        CACHE=base / "cache",
        RUNTIME_DATA=base / "data/renormterm/runtime",
        MANIFEST=base / "state/renormterm/deployment.json",
        ENTRY=base / "home/.local/bin/renorm",
        Manager=Manager,
    )


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.catalog = Catalog(ROOT)

    def test_tool_names_include_declared_language_runtime(self):
        names = self.catalog.tool_names()
        self.assertIn("node", names)
        self.assertIn("npm", names)
        config = self.catalog.default_config()
        config["dependencies"]["overrides"] = {"node": "shared", "npm": "shared"}
        normalized = self.catalog.normalized(config)
        self.assertEqual(normalized["dependencies"]["overrides"],
                         {"node": "shared", "npm": "shared"})
        config["languages"]["python"]["lsp"] = True
        self.assertTrue({"node", "npm"} <= self.catalog.required_tools(config, "linux"))

    def test_tool_usage_includes_core_and_language_runtime(self):
        config = self.catalog.preset_config("recommended")
        config["languages"]["python"]["lsp"] = True
        usage = self.catalog.tool_usage(config)
        self.assertIn("Persistent Terminals", usage["tmux"])
        self.assertIn("Core editor", usage["nvim"])
        self.assertIn("Python LSP", usage["pyright"])
        self.assertIn("Python LSP runtime", usage["node"])
        self.assertIn("Python LSP runtime", usage["npm"])

    def test_legacy_clipboard_setting_is_ignored(self):
        config = self.catalog.normalized(
            {"version": 2, "clipboard": {"allow_remote_read": True}})
        self.assertNotIn("clipboard", config)

    def test_presets_select_expected_features_and_components(self):
        minimal = self.catalog.default_config()
        self.assertEqual(minimal["preset"], "minimal")
        self.assertFalse(any(minimal["features"].values()))
        self.assertFalse(any(role for language in minimal["languages"].values()
                             for role in language.values()))

        recommended = self.catalog.preset_config("recommended")
        self.assertTrue(recommended["features"]["pdf_preview"])
        self.assertTrue(recommended["features"]["image_preview"])
        self.assertTrue(recommended["features"]["git"])
        self.assertFalse(recommended["features"]["typst_preview"])
        self.assertFalse(recommended["features"]["typst_static_preview"])
        self.assertFalse(recommended["features"]["github"])
        self.assertFalse(recommended["features"]["document_preview"])
        self.assertFalse(any(role for language in recommended["languages"].values()
                             for role in language.values()))

        full = self.catalog.preset_config("full")
        self.assertTrue(all(full["features"].values()))
        self.assertTrue(all(role for language in full["languages"].values()
                            for role in language.values()))

    def test_retention_and_global_default_are_rejected(self):
        config = self.catalog.default_config()
        config["retain"] = ["pyright"]
        with self.assertRaises(RuntimeError):
            self.catalog.normalized(config)
        config = self.catalog.default_config()
        config["dependencies"]["default"] = "private"
        with self.assertRaises(RuntimeError):
            self.catalog.normalized(config)

    def test_required_tools_follow_enabled_features(self):
        minimal = self.catalog.default_config()
        required = self.catalog.required_tools(minimal, "darwin")
        self.assertIn("nvim", required)
        for name in ("pandoc", "termpdf", "typst", "lazygit", "gh", "node", "npm"):
            self.assertNotIn(name, required)
        self.assertNotIn("timg", required)
        self.assertNotIn("timg", self.catalog.required_tools(minimal, "linux"))
        self.assertNotIn("tmux", required)
        self.assertNotIn("tmux", self.catalog.required_tools(minimal, "linux"))

        recommended = self.catalog.preset_config("recommended")
        required = self.catalog.required_tools(recommended, "linux")
        self.assertTrue({"termpdf", "lazygit", "git", "tmux"} <= required)
        for name in ("pandoc", "typst", "tinymist", "gh", "pyright"):
            self.assertNotIn(name, required)
        self.assertIn("timg", required)

        full = self.catalog.preset_config("full")
        required = self.catalog.required_tools(full, "linux")
        self.assertTrue({"pandoc", "pyright", "clangd", "ruff", "node", "npm",
                         "typst", "tinymist", "gh", "tmux"} <= required)

    def test_runtime_catalog_excludes_install_and_shell_prerequisites(self):
        config = self.catalog.default_config()
        runtime = self.catalog.runtime_tools(config, "linux")
        install = self.catalog.required_tools(config, "linux")
        for name in ("curl", "cc", "c++", "make", "tree-sitter"):
            self.assertIn(name, install)
            self.assertNotIn(name, runtime)
        for name in ("fzf", "zoxide"):
            self.assertIn(name, install)
            self.assertNotIn(name, runtime)
        self.assertIn("git", runtime)
        self.assertNotIn("tmux", runtime)

    def test_missing_new_feature_inherits_the_preset_default(self):
        self.assertTrue(self.catalog.normalized({
            "version": 2, "preset": "recommended", "features": {},
        })["features"]["persistent_terminals"])
        self.assertFalse(self.catalog.normalized({
            "version": 2, "preset": "minimal", "features": {},
        })["features"]["persistent_terminals"])
        self.assertTrue(self.catalog.normalized({
            "version": 2, "preset": "recommended",
            "features": {"persistent_terminals": False},
        })["features"]["persistent_terminals"] is False)

    def test_preview_features_keep_their_required_order(self):
        identifiers = list(self.catalog.features)
        self.assertLess(identifiers.index("pdf_preview"), identifiers.index("image_preview"))
        self.assertLess(identifiers.index("image_preview"), identifiers.index("typst_static_preview"))
        self.assertLess(identifiers.index("typst_static_preview"), identifiers.index("typst_preview"))
        self.assertEqual(identifiers[-3:], ["document_preview", "git", "github"])
        self.assertEqual(self.catalog.features["typst_preview"]["name"], "Typst Live Preview")
        self.assertEqual(self.catalog.features["typst_static_preview"]["name"],
                         "Typst Static Preview")

    def test_typst_preview_features_and_compiler_are_independent(self):
        config = self.catalog.preset_config("minimal")
        config["features"]["typst_static_preview"] = True
        for platform in ("darwin", "linux"):
            self.assertEqual(self.catalog.feature_tools(config, platform), {"typst", "termpdf"})
            self.assertEqual(self.catalog.component_tools(config), set())
        config["features"]["typst_preview"] = True
        for platform in ("darwin", "linux"):
            self.assertEqual(self.catalog.feature_tools(config, platform),
                             {"typst", "termpdf", "tinymist"})
        config["features"]["typst_static_preview"] = False
        config["languages"]["typst"]["compiler"] = True
        self.assertEqual(self.catalog.component_tools(config), {"typst"})
        self.assertTrue(self.catalog.component_available(config, "typst", "compiler"))
        self.assertEqual(self.catalog.language_runtime(config), set())
        config["languages"]["typst"]["compiler"] = False
        config["features"]["document_preview"] = True
        for platform in ("darwin", "linux"):
            self.assertEqual(self.catalog.feature_tools(config, platform),
                             {"tinymist", "termpdf", "pandoc", "typst"})

    def test_typst_preview_and_language_each_require_tinymist(self):
        config = self.catalog.preset_config("minimal")
        config["features"]["typst_preview"] = True
        self.assertEqual(self.catalog.component_tools(config), set())
        for platform in ("darwin", "linux"):
            self.assertEqual(self.catalog.feature_tools(config, platform), {"tinymist", "termpdf"})
        config["features"]["document_preview"] = True
        for platform in ("darwin", "linux"):
            self.assertEqual(self.catalog.feature_tools(config, platform),
                             {"tinymist", "termpdf", "pandoc", "typst"})
        config["features"]["document_preview"] = False
        config["languages"]["typst"]["lsp"] = True
        self.assertIn("tinymist", self.catalog.component_tools(config))
        self.assertIn("tinymist", self.catalog.required_tools(config, "linux"))
        # The formatter shares Tinymist with the language server and never
        # adds a second package.
        config["languages"]["typst"]["lsp"] = False
        config["languages"]["typst"]["formatter"] = True
        self.assertEqual(self.catalog.component_tools(config), {"tinymist"})
        self.assertEqual(self.catalog.language_runtime(config), set())
        self.assertFalse(self.catalog.component_available(config, "typst", "formatter"))

    def test_github_is_not_required_or_enabled_by_git_integration(self):
        config = self.catalog.preset_config("minimal")
        config["features"]["git"] = True
        self.assertIn("git", self.catalog.required_tools(config, "linux"))
        self.assertIn("lazygit", self.catalog.required_tools(config, "linux"))
        self.assertNotIn("gh", self.catalog.required_tools(config, "linux"))
        config["features"]["github"] = True
        self.assertIn("gh", self.catalog.required_tools(config, "linux"))

    def test_feature_references_exist_in_existing_manifests(self):
        compatibility = json.loads((ROOT / "deps/compatibility.json").read_text())
        releases = json.loads((ROOT / "deps/tools.json").read_text())
        apt = {name for line in (ROOT / "deps/apt.txt").read_text().splitlines()
               if line and not line.startswith("#") for name in line.split()[1:]}
        release_names = {item["name"] for items in releases.values() for item in items}
        mason = {line.split("@", 1)[0]
                 for name in ("mason.txt", "mason-optional.txt")
                 for line in (ROOT / "deps" / name).read_text().splitlines() if line}
        for feature in self.catalog.features.values():
            for tool in feature.get("tools", []):
                self.assertTrue(tool in compatibility or tool in apt or tool in release_names
                                or tool in mason, f"{feature['id']}: {tool}")

    def test_toml_formatter_and_legacy_inheritance(self):
        self.assertEqual(self.catalog.languages["toml"]["components"]["formatter"], ["taplo"])
        normalized = self.catalog.normalized({
            "version": 2,
            "languages": {"toml": {"lsp": True}},
        })
        self.assertTrue(normalized["languages"]["toml"]["lsp"])
        self.assertTrue(normalized["languages"]["toml"]["formatter"])

        explicit = self.catalog.normalized({
            "version": 2,
            "languages": {"toml": {"lsp": True, "formatter": False}},
        })
        self.assertTrue(explicit["languages"]["toml"]["lsp"])
        self.assertFalse(explicit["languages"]["toml"]["formatter"])

        disabled = self.catalog.normalized({
            "version": 2,
            "languages": {"toml": {"lsp": False}},
        })
        self.assertFalse(disabled["languages"]["toml"]["formatter"])

        config = self.catalog.preset_config("minimal")
        self.assertFalse(config["languages"]["toml"]["formatter"])
        config["languages"]["toml"]["formatter"] = True
        self.assertIn("taplo", self.catalog.required_tools(config, "linux"))
        self.assertNotIn("tinymist", self.catalog.required_tools(config, "linux"))

    def test_lsp_formatter_metadata_and_legacy_inheritance(self):
        for identifier, tool in (("c", "clangd"), ("json", "json-lsp"), ("typst", "tinymist")):
            normalized = self.catalog.normalized({
                "version": 2,
                "languages": {identifier: {"lsp": True}},
            })
            self.assertTrue(normalized["languages"][identifier]["formatter"])
            explicit = self.catalog.normalized({
                "version": 2,
                "languages": {identifier: {"lsp": True, "formatter": False}},
            })
            self.assertFalse(explicit["languages"][identifier]["formatter"])
            self.assertEqual(self.catalog.component_backend(identifier, "formatter"), "lsp")
            self.assertEqual(self.catalog.component_requires(identifier, "formatter"), ["lsp"])
            self.assertEqual(self.catalog.languages[identifier]["components"]["formatter"], [tool])
            enabled = self.catalog.default_config()
            enabled["languages"][identifier]["lsp"] = True
            enabled["languages"][identifier]["formatter"] = True
            self.assertTrue(self.catalog.component_available(enabled, identifier, "formatter"))
            enabled["languages"][identifier]["lsp"] = False
            self.assertFalse(self.catalog.component_available(enabled, identifier, "formatter"))

        config = self.catalog.normalized({
            "version": 2,
            "languages": {"c": {"lsp": True, "formatter": True}},
        })
        self.assertIn("formatter", config["languages"]["c"])
        self.assertIn("lsp", config["languages"]["c"])
        self.assertIn("chktex", self.catalog.tool_names())
        self.assertNotIn("chktex", self.catalog.mason)
        self.assertIn("texlab", self.catalog.mason)
        self.assertIn("tex-fmt", self.catalog.mason)

    def test_catalog_unavailable(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(FileNotFoundError):
                Catalog(root)
            (root / "deps").mkdir()
            (root / "deps/catalog.json").write_text("{ invalid")
            with self.assertRaises(json.JSONDecodeError):
                Catalog(root)

    def test_legacy_component_defaults_match_neovim(self):
        nvim = shutil.which("nvim")
        if nvim is None:
            self.skipTest("Neovim is required for the cross-language smoke test")
        languages = ("c", "json", "toml", "typst")
        cases = []
        for settings in ({}, {"lsp": True}, {"lsp": False},
                         {"lsp": True, "formatter": False},
                         {"lsp": False, "formatter": True}):
            config = {"version": 2, "languages": {name: settings for name in languages}}
            config["languages"]["markdown"] = {"linter": True}
            cases.append({"config": config,
                          "expected": self.catalog.normalized(config)["languages"]})
        with TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "cases.json").write_text(json.dumps(cases))
            catalog = json.loads((ROOT / "deps/catalog.json").read_text())
            status = {
                "version": 2,
                "config": __import__("hashlib").sha256(
                    (base / "config.json").read_bytes().rstrip(b"\n")).hexdigest()
                if (base / "config.json").is_file() else "",
                "context": "inheritance-test",
                "environment": {},
                "targets": {},
                "platform": "darwin",
                "features": {item["id"]: True for item in catalog.get("features", [])},
                "components": {
                    item["id"]: {role: True for role in item.get("components", {})}
                    for item in catalog.get("languages", [])
                },
            }
            (base / "validation.json").write_text(json.dumps(status))
            env = dict(os.environ, RENORM_ROOT=str(ROOT), NVIM_APPNAME="renormterm/nvim",
                       RENORM_STATE=directory,
                       RENORM_VALIDATION_CONTEXT="inheritance-test",
                       NVIM_LOG_FILE=str(base / "nvim.log"), XDG_RUNTIME_DIR=directory)
            for name in ("CONFIG", "DATA", "STATE", "CACHE"):
                env[f"XDG_{name}_HOME"] = directory
            result = subprocess.run(
                [nvim, "--headless", "-i", "NONE", "-n", "-u", "NONE",
                 "-l", str(ROOT / "tests/features-inheritance.lua"), directory],
                env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_shared_component_tools_remain_required_until_all_uses_are_off(self):
        config = self.catalog.preset_config("minimal")
        config["languages"]["c"]["lsp"] = True
        self.assertIn("clangd", self.catalog.required_tools(config, "linux"))
        config["languages"]["c"]["lsp"] = False
        config["languages"]["c"]["formatter"] = True
        self.assertIn("clangd", self.catalog.required_tools(config, "linux"))
        config["languages"]["c"]["formatter"] = False
        self.assertNotIn("clangd", self.catalog.required_tools(config, "linux"))

        config["languages"]["json"]["lsp"] = True
        config["languages"]["json"]["formatter"] = True
        self.assertIn("json-lsp", self.catalog.required_tools(config, "linux"))
        config["languages"]["json"].update(lsp=False, formatter=False)
        self.assertNotIn("json-lsp", self.catalog.required_tools(config, "linux"))

        config["languages"]["typst"].update(lsp=True, formatter=True)
        self.assertIn("tinymist", self.catalog.required_tools(config, "linux"))
        config["languages"]["typst"].update(lsp=False, formatter=False)
        self.assertNotIn("tinymist", self.catalog.required_tools(config, "linux"))

        config["languages"]["latex"].update(lsp=True, formatter=True, linter=True)
        required = self.catalog.required_tools(config, "linux")
        self.assertTrue({"texlab", "tex-fmt", "chktex"} <= required)
        config["languages"]["latex"].update(lsp=False)
        required = self.catalog.required_tools(config, "linux")
        self.assertNotIn("texlab", required)
        self.assertTrue({"tex-fmt", "chktex"} <= required)
        config["languages"]["latex"].update(formatter=False, linter=False)
        required = self.catalog.required_tools(config, "linux")
        self.assertFalse({"texlab", "tex-fmt", "chktex"} & required)

    def test_latex_defaults_and_presets(self):
        minimal = self.catalog.preset_config("minimal")
        recommended = self.catalog.preset_config("recommended")
        full = self.catalog.preset_config("full")
        for config in (minimal, recommended):
            self.assertEqual(config["languages"]["latex"],
                             {"lsp": False, "formatter": False, "linter": False})
        self.assertEqual(full["languages"]["latex"],
                         {"lsp": True, "formatter": True, "linter": True})
        self.assertEqual(self.catalog.component_backend("latex", "formatter"), "cli")
        self.assertEqual(self.catalog.component_requires("latex", "formatter"), [])
        self.assertEqual(self.catalog.languages["latex"]["filetypes"],
                         ["tex", "plaintex", "bib"])

        old = self.catalog.normalized({"version": 2, "languages": {}})
        self.assertFalse(old["languages"]["latex"]["lsp"])
        self.assertFalse(old["languages"]["latex"]["formatter"])
        self.assertFalse(old["languages"]["latex"]["linter"])

    def test_language_components_reference_known_tools(self):
        pinned = {line.split("@", 1)[0]
                  for name in ("mason.txt", "mason-optional.txt")
                  for line in (ROOT / "deps" / name).read_text().splitlines() if line}
        system = {name for line in (ROOT / "deps/apt.txt").read_text().splitlines()
                  if line and not line.startswith("#")
                  for name in line.split()[1:]}
        releases = {item["name"] for items in
                    json.loads((ROOT / "deps/tools.json").read_text()).values()
                    for item in items}
        for language in self.catalog.languages.values():
            for tools in language.get("components", {}).values():
                for tool in tools:
                    if tool in self.catalog.mason:
                        self.assertIn(tool, pinned)
                    else:
                        self.assertTrue(tool in system or tool in releases, tool)
                        self.assertIn(tool, self.catalog.tool_names())

    def test_macos_typst_release_is_pinned_to_the_same_version(self):
        releases = json.loads((ROOT / "deps/tools.json").read_text())
        linux = next(item for item in releases["linux-x86_64"] if item["name"] == "typst")
        darwin = next(item for item in releases["darwin-arm64"] if item["name"] == "typst")
        self.assertIn("v0.15.1/typst-aarch64-apple-darwin.tar.xz", darwin["url"])
        self.assertIn("v0.15.1/", linux["url"])
        self.assertRegex(darwin["sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(darwin["members"], [
            "typst-aarch64-apple-darwin/typst",
            "typst-aarch64-apple-darwin/LICENSE",
            "typst-aarch64-apple-darwin/NOTICE",
        ])


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.app = fake_app(self.base)
        self.catalog = Catalog(ROOT)

    def test_fresh_configuration_is_minimal_and_is_not_written_by_planning(self):
        config, source = renorm_config.load_or_migrate(self.app, self.catalog, "linux")
        self.assertEqual(source, "default")
        self.assertEqual(config["version"], 2)
        self.assertEqual(config["preset"], "minimal")
        self.assertNotIn("retain", config)
        self.assertNotIn("default", config["dependencies"])
        self.assertFalse(config_path(self.app).exists())

    def test_legacy_configuration_is_rejected_by_normal_loading(self):
        self.app.CONFIG.mkdir(parents=True)
        config_path(self.app).write_text(json.dumps({
            "version": 1, "preset": "minimal", "features": {},
            "languages": {}, "dependencies": {"default": "auto", "overrides": {}},
            "retain": [], "python": {"mode": "auto", "path": None}}))
        with self.assertRaisesRegex(RuntimeError, "--migrate-legacy"):
            renorm_config.load_or_migrate(self.app, self.catalog, "linux")

    def test_missing_config_with_runtime_evidence_is_legacy(self):
        self.app.RUNTIME_DATA.mkdir(parents=True)
        self.assertTrue(renorm_config.legacy_evidence(self.app))
        with self.assertRaisesRegex(RuntimeError, "--migrate-legacy"):
            renorm_config.load_or_migrate(self.app, self.catalog, "linux")
        config, report = migrate_legacy(self.app, self.catalog, "linux")
        self.assertTrue(report["config_was_missing"])
        self.assertEqual(config["version"], 2)

    def test_damaged_configuration_is_preserved_and_blocks_migration(self):
        self.app.CONFIG.mkdir(parents=True)
        path = config_path(self.app)
        path.write_text("{ damaged user configuration")
        with self.assertRaisesRegex(RuntimeError, "could not be read"):
            migrate_legacy(self.app, self.catalog, "linux")
        self.assertEqual(path.read_text(), "{ damaged user configuration")
        with self.assertRaisesRegex(RuntimeError, "repair or restore"):
            renorm_config.load(self.app, self.catalog)

    def test_damaged_legacy_transaction_evidence_blocks_migration(self):
        self.app.CONFIG.mkdir(parents=True)
        config_path(self.app).write_text(json.dumps({
            "version": 1, "preset": "minimal", "features": {},
            "languages": {}, "dependencies": {"default": "auto", "overrides": {}},
            "retain": [], "python": {"mode": "auto", "path": None}}))
        self.app.STATE.mkdir(parents=True)
        evidence = self.app.STATE / "dependencies.json"
        evidence.write_text("{ damaged transaction")
        with self.assertRaisesRegex(RuntimeError, "transaction records could not be read"):
            migrate_legacy(self.app, self.catalog, "linux")
        self.assertEqual(evidence.read_text(), "{ damaged transaction")

    def test_policy_validation_accepts_only_shared_and_private(self):
        for policy in ("auto", "manual", "invalid"):
            config = self.catalog.default_config()
            config["dependencies"]["overrides"]["typst"] = policy
            with self.assertRaises(RuntimeError):
                self.catalog.normalized(config)
        config = self.catalog.default_config()
        config["dependencies"]["overrides"]["typst"] = "shared"
        self.assertEqual(self.catalog.normalized(config)["dependencies"]["overrides"],
                         {"typst": "shared"})

    def test_configuration_rejects_unsupported_policy_and_retains_explicit_default(self):
        options = SimpleNamespace(preset=None, feature=[], language=[], component=[],
                                  dep=[("tmux", "private")], update=False, local=False,
                                  dry_run=True)
        with self.assertRaisesRegex(RuntimeError, "private policy is not supported"):
            from_options(self.app, options)
        options = SimpleNamespace(preset=None, feature=[], language=[], component=[],
                                  dep=[("typst", "private")], update=False, local=False,
                                  dry_run=True)
        config = from_options(self.app, options)
        self.assertEqual(config["dependencies"]["overrides"]["typst"], "private")
        with patch.object(renorm_deps.host, "DARWIN", True):
            options = SimpleNamespace(preset=None, feature=[], language=[], component=[],
                                      dep=[("zellij", "shared")], update=False, local=False,
                                      dry_run=True)
            config = from_options(self.app, options)
            self.assertEqual(config["dependencies"]["overrides"]["zellij"], "shared")

    def test_migration_reports_retained_and_external_software(self):
        self.app.CONFIG.mkdir(parents=True)
        config_path(self.app).write_text(json.dumps({
            "version": 1, "preset": "custom", "features": {},
            "languages": {}, "dependencies": {"default": "auto", "overrides": {}},
            "retain": ["typst"], "python": {"mode": "auto", "path": None}}))
        self.app.STATE.mkdir(parents=True)
        (self.app.STATE / "dependencies.json").write_text(json.dumps({
            "files": {"pandoc": {}}, "apt": {"timg": ["installed", "1", False]},
            "brew": {}, "transactions": []}))
        config, report = migrate_legacy(self.app, self.catalog, "linux")
        self.assertEqual(report["retained"], ["typst"])
        self.assertEqual(report["external"], ["pandoc", "timg"])
        self.assertNotIn("retain", config)

    def test_migration_uses_managed_identity_and_platform_policy(self):
        runtime = self.app.RUNTIME_DATA
        runtime.mkdir(parents=True)
        managed_path = runtime / "tools/nvim/nvim-macos-arm64/bin/nvim"
        (runtime / "dependencies.json").write_text(json.dumps({
            "policy": {"default": "auto"},
            "selected": {"nvim": str(managed_path)},
        }))
        config, report = migrate_legacy(self.app, self.catalog, "linux")
        self.assertNotIn("nvim", config["dependencies"]["overrides"])
        zellij = self.app.RUNTIME_DATA / "dependencies.json"
        zellij.write_text(json.dumps({
            "policy": {"default": "shared"},
            "selected": {"zellij": "/opt/homebrew/bin/zellij"},
        }))
        config, report = migrate_legacy(self.app, self.catalog, "darwin")
        self.assertEqual(config["dependencies"]["overrides"]["zellij"], "shared")
        mapping = {item["name"]: item for item in report["policy"]}
        self.assertEqual(mapping["zellij"]["after"], "shared")

    def test_migration_preserves_legacy_policy_and_available_features(self):
        runtime = self.app.RUNTIME_DATA
        runtime.mkdir(parents=True)
        selected = {"nvim": "/usr/bin/nvim", "termpdf": "tools/termpdf/termpdf",
                    "pandoc": "tools/pandoc/pandoc", "typst": "/usr/bin/typst",
                    "git": "/usr/bin/git", "lazygit": "/usr/bin/lazygit",
                    "gh": "/usr/bin/gh"}
        (runtime / "dependencies.json").write_text(json.dumps({
            "policy": {"default": "manual", "overrides": {"lazygit": "shared"}},
            "selected": selected,
        }))
        package = runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text("{}")
        config, report = migrate_legacy(self.app, self.catalog, "darwin")
        self.assertEqual(config["preset"], "custom")
        self.assertNotIn("default", config["dependencies"])
        self.assertNotIn("retain", config)
        self.assertEqual(config["dependencies"]["overrides"].get("lazygit"), "shared")
        self.assertEqual(config["dependencies"]["overrides"].get("typst"), "shared")
        self.assertTrue(config["features"]["pdf_preview"])
        self.assertTrue(config["features"]["document_preview"])
        self.assertTrue(config["features"]["github"])
        self.assertTrue(config["languages"]["python"]["lsp"])
        self.assertFalse(config["languages"]["lua"]["lsp"])
        self.assertTrue(report["policy"])
        mapping = {item["name"]: item for item in report["policy"]}
        self.assertEqual(mapping["typst"]["after"], "shared")
        self.assertEqual(mapping["termpdf"]["after"], "private")
        self.assertFalse(config_path(self.app).exists())

    def test_migration_keeps_recorded_feature_enabled_when_tool_is_temporarily_missing(self):
        runtime = self.app.RUNTIME_DATA
        runtime.mkdir(parents=True)
        (runtime / "dependencies.json").write_text(json.dumps({
            "policy": {"default": "private"},
            "selected": {"nvim": "tools/nvim/nvim", "gh": "tools/gh/gh",
                         "lazygit": "tools/lazygit/lazygit", "git": "/usr/bin/git"},
        }))
        config, _ = migrate_legacy(self.app, self.catalog, "linux")
        self.assertTrue(config["features"]["github"])

    def test_migration_does_not_enable_new_typst_capabilities_from_packages(self):
        runtime = self.app.RUNTIME_DATA
        runtime.mkdir(parents=True)
        (runtime / "dependencies.json").write_text(json.dumps({
            "policy": {"default": "private"},
            "selected": {"typst": "tools/typst/typst", "termpdf": "tools/termpdf/termpdf"},
        }))
        config, _ = migrate_legacy(self.app, self.catalog, "linux")
        self.assertFalse(config["features"]["typst_static_preview"])
        self.assertFalse(config["languages"]["typst"]["compiler"])

    def test_migration_preserves_selected_shared_release_under_private_policy(self):
        runtime = self.app.RUNTIME_DATA
        runtime.mkdir(parents=True)
        (runtime / "dependencies.json").write_text(json.dumps({
            "policy": {"default": "private", "overrides": {}},
            "selected": {"nvim": "tools/nvim/nvim-macos-arm64/bin/nvim",
                         "typst": "/opt/homebrew/bin/typst"},
        }))
        config, _ = migrate_legacy(self.app, self.catalog, "darwin")
        self.assertEqual(config["dependencies"]["overrides"].get("typst"), "shared")
        self.assertNotIn("nvim", config["dependencies"]["overrides"])

    def test_migration_is_independent_of_the_recommended_preset(self):
        runtime = self.app.RUNTIME_DATA
        runtime.mkdir(parents=True)
        (runtime / "dependencies.json").write_text(json.dumps({
            "policy": {"default": "private"},
            "selected": {"nvim": "tools/nvim/nvim-macos-arm64/bin/nvim",
                         "termpdf": "tools/termpdf/termpdf",
                         "git": "/usr/bin/git", "lazygit": "/usr/bin/lazygit"},
        }))
        config, _ = migrate_legacy(self.app, self.catalog, "linux")
        self.assertEqual(config["preset"], "custom")
        self.assertTrue(config["features"]["pdf_preview"])
        self.assertTrue(config["features"]["git"])
        self.assertFalse(config["features"]["typst_preview"])
        self.assertFalse(config["features"]["typst_static_preview"])
        self.assertFalse(config["features"]["github"])
        self.assertFalse(config["languages"]["typst"]["lsp"])
        self.assertFalse(config["languages"]["typst"]["compiler"])

    def test_existing_config_is_not_replaced_by_a_new_default(self):
        save(self.app, self.catalog.preset_config("full"))
        config, source = renorm_config.load_or_migrate(self.app, self.catalog, "linux")
        self.assertEqual(source, "existing")
        self.assertEqual(config["preset"], "full")
        options = SimpleNamespace(preset=None, feature=[], language=[], component=[],
                                  mode=None, dep=[], update=False, local=False, dry_run=True)
        selected = from_options(self.app, options)
        self.assertEqual(selected["preset"], "full")
        self.assertTrue(selected["features"]["document_preview"])

    def test_explicit_preset_and_customization(self):
        options = SimpleNamespace(preset="recommended", feature=[("document_preview", True)],
                                  language=[("python", True)], component=[],
                                  dep=[("pandoc", "shared")],
                                  update=False, local=False, dry_run=True)
        config = from_options(self.app, options)
        self.assertEqual(config["preset"], "custom")
        self.assertTrue(config["features"]["document_preview"])
        self.assertTrue(config["languages"]["python"]["lsp"])
        self.assertNotIn("default", config["dependencies"])
        self.assertEqual(config["dependencies"]["overrides"]["pandoc"], "shared")

    def test_configuration_lives_under_config_home(self):
        config = self.catalog.default_config()
        save(self.app, config)
        path = config_path(self.app)
        self.assertEqual(path.parent, self.app.CONFIG)
        self.assertFalse((self.app.STATE / "config.json").exists())
        self.assertEqual(load(self.app, self.catalog), config)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)


class InstallConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.app = load_app()
        self.addCleanup(lambda: sys.modules.pop("renorm_config_fixture", None))
        self.patch = patch.multiple(
            self.app,
            HOME=self.base / "home",
            CONFIG=self.base / "config/renormterm",
            DATA=self.base / "data",
            STATE=self.base / "state",
            CACHE=self.base / "cache",
            RUNTIME_DATA=self.base / "data/renormterm/runtime",
            MANIFEST=self.base / "state/renormterm/deployment.json",
        )
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.base.joinpath("state/renormterm").mkdir(parents=True)

    def test_install_writes_configuration_under_config_home(self):
        options = SimpleNamespace(dry_run=False, local=True, archives=None, pilot=True,
                                  update=False, mode=None, dep=[], preset=None,
                                  feature=[], language=[], component=[],
                                  config_data=Catalog(ROOT).default_config())
        with patch.object(self.app, "dependency_plan", return_value=(None, {}, {}, {})), \
                patch.object(self.app, "setup_runtime", return_value=None), \
                patch.object(self.app, "paths", return_value={}), \
                patch.object(self.app, "run", return_value=SimpleNamespace(stdout="revision")):
            self.app.install(options)
        path = config_path(self.app)
        self.assertEqual(path, self.base / "config/renormterm/config.json")
        self.assertEqual(load(self.app, Catalog(ROOT))["preset"], "minimal")
        self.assertFalse((self.base / "state/config.json").exists())

    def test_dry_run_does_not_write_configuration(self):
        options = SimpleNamespace(dry_run=True, local=True, archives=None, pilot=True,
                                  update=False, mode=None, dep=[], preset=None,
                                  feature=[], language=[], component=[])
        with patch.object(self.app, "dependency_plan", return_value=None), \
                patch.object(self.app, "paths", return_value={}), \
                patch.object(self.app, "run", return_value=SimpleNamespace(stdout="revision")):
            self.app.install(options)
        self.assertFalse((self.base / "config/renormterm/config.json").exists())


class OptionalDependencyTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.app = fake_app(self.base)
        self.app.RUNTIME_DATA.mkdir(parents=True)
        (self.base / "home/.local/bin").mkdir(parents=True)
        renorm_config.save(self.app, Catalog(ROOT).default_config())
        self.deps = Dependencies(self.app)

    def tool(self, path, version):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{version}'\n")
        path.chmod(0o755)
        return path

    def test_private_and_shared_copy_are_reported_as_duplicate(self):
        shared = self.base / "home/.local/bin/fzf"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text("#!/bin/sh\ncase \"$1\" in --version) echo 'fzf 0.75.0';; *) echo '--bash';; esac\n")
        shared.chmod(0o755)
        private = self.app.RUNTIME_DATA / "tools/fzf/fzf"
        self.tool(private, "fzf 0.75.0")
        private.write_text("#!/bin/sh\ncase \"$1\" in --version) echo 'fzf 0.75.0';; *) echo '--bash';; esac\n")
        private.chmod(0o755)
        self.deps.base_path = [shared.parent]
        self.deps.names = ["fzf"]
        self.deps.libraries = {}
        self.app.host = SimpleNamespace(DARWIN=False)
        context = renorm_maintenance.Context(self.app, deps=self.deps)
        duplicates = renorm_maintenance.inventory(self.app, context=context,
                                                base_config=context.config)["duplicates"]
        self.assertEqual(len(duplicates), 1)
        self.assertEqual({item["source"] for item in duplicates[0]["candidates"]},
                         {"private", "shared"})
        ownership = {item["source"]: item["ownership"] for item in duplicates[0]["candidates"]}
        self.assertEqual(ownership["private"], "renormterm")
        self.assertEqual(ownership["shared"], "unknown")

    def test_shared_and_private_policies_do_not_cross_sources(self):
        shared = self.base / "home/.local/bin/nvim"
        shared.parent.mkdir(parents=True, exist_ok=True)
        private = self.app.RUNTIME_DATA / "tools/nvim" / self.deps.release_entry("nvim")
        for path in (shared, private):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\nprintf '%s\\n' 'NVIM v0.13.0'\n")
            path.chmod(0o755)
        self.deps.app.RUNTIME_DATA.mkdir(parents=True, exist_ok=True)
        (self.deps.app.RUNTIME_DATA / "dependencies.json").write_text(json.dumps({
            "schema": 3, "selected": {},
            "releases": {"nvim": self.deps.releases["nvim"]["sha256"]},
            "verified": {"nvim": renorm_deps.signature(private)}}))
        self.deps.base_path = [shared.parent]
        self.deps.names = ["nvim"]
        self.deps.libraries = {}
        with redirect_stdout(io.StringIO()):
            selected, _ = self.deps.scan(names=["nvim"], policies={"nvim": "shared"})
            self.assertEqual(selected["nvim"], shared)
            selected, _ = self.deps.scan(names=["nvim"], policies={"nvim": "private"})
            self.assertEqual(selected["nvim"], private)

    def test_mason_state_distinguishes_private_and_shared(self):
        private = self.app.RUNTIME_DATA / "mason/bin/ruff"
        self.tool(private, "ruff 0.17.6")
        receipt = self.app.RUNTIME_DATA / "mason/packages/ruff/mason-receipt.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({"source": {"id": "pkg:github/astral-sh/ruff@0.17.6"}}))
        state = self.deps.mason_state("ruff")
        self.assertEqual(state["private"], private)
        self.assertEqual(state["version"], "0.17.6")


if __name__ == "__main__":
    unittest.main()
