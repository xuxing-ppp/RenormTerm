#!/usr/bin/env python3
"""Feature catalog, configuration loading and optional dependency checks."""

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
sys.path.insert(0, str(ROOT / "tests"))
import private_fixture
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

import renorm_config
import renorm_deps
import renorm_maintenance
from renorm_config import (Catalog, config_path, from_options, load, save)
from renorm_deps import Dependencies
from renorm_manage import Manager


def load_app():
    loader = SourceFileLoader("renorm_config_fixture", str(ROOT / "bin/renorm_app.py"))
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

    def config_with(self, preset="minimal", features=(), components=()):
        config = self.catalog.preset_config(preset)
        for identifier in config["features"]:
            config["features"][identifier] = False
        for language in config["languages"].values():
            for role in language:
                language[role] = False
        for identifier in features:
            config["features"][identifier] = True
        for identifier, role in components:
            config["languages"][identifier][role] = True
        return config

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
        self.assertTrue({"node", "npm"} <= self.catalog.runtime_tools(config, "linux"))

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

    def test_presets_provision_packages_while_features_default_on(self):
        minimal = self.catalog.default_config()
        self.assertEqual(minimal["preset"], "minimal")
        self.assertTrue(all(minimal["features"].values()))
        self.assertTrue(all(role for language in minimal["languages"].values()
                            for role in language.values()))
        for preset in ("recommended", "full"):
            config = self.catalog.preset_config(preset)
            self.assertTrue(all(config["features"].values()))
            self.assertTrue(all(role for language in config["languages"].values()
                                for role in language.values()))

        minimal_required = self.catalog.preset_tools("minimal", "linux")
        recommended_required = self.catalog.preset_tools("recommended", "linux")
        full_required = self.catalog.preset_tools("full", "linux")
        self.assertTrue({"nvim", "rg"} <= minimal_required)
        self.assertFalse({"termpdf", "tmux", "pyright", "tinymist"} & minimal_required)
        self.assertTrue({"termpdf", "tmux", "lazygit", "timg"} <= recommended_required)
        self.assertFalse({"pandoc", "pyright", "tinymist", "gh"} & recommended_required)
        self.assertTrue({"pandoc", "pyright", "clangd", "tinymist", "gh"} <= full_required)

    def test_retention_and_global_default_are_rejected(self):
        config = self.catalog.default_config()
        config["retain"] = ["pyright"]
        with self.assertRaises(RuntimeError):
            self.catalog.normalized(config)
        config = self.catalog.default_config()
        config["dependencies"]["default"] = "private"
        with self.assertRaises(RuntimeError):
            self.catalog.normalized(config)

    def test_feature_activation_does_not_change_provisioning(self):
        minimal = self.config_with()
        before = self.catalog.preset_tools("minimal", "linux")
        minimal["features"]["typst_preview"] = True
        minimal["languages"]["python"]["lsp"] = True
        self.assertEqual(self.catalog.preset_tools("minimal", "linux"), before)
        self.assertIn("tinymist", self.catalog.runtime_tools(minimal, "linux"))
        self.assertIn("pyright", self.catalog.runtime_tools(minimal, "linux"))

        recommended = self.catalog.preset_tools("recommended", "linux")
        self.assertTrue({"termpdf", "lazygit", "git", "tmux"} <= recommended)
        full = self.catalog.preset_tools("full", "linux")
        self.assertTrue({"pandoc", "pyright", "clangd", "ruff", "node", "npm",
                         "typst", "tinymist", "gh", "tmux"} <= full)

    def test_runtime_catalog_includes_all_on_features_not_install_prerequisites(self):
        config = self.catalog.default_config()
        runtime = self.catalog.runtime_tools(config, "linux")
        install = self.catalog.preset_tools("minimal", "linux")
        for name in ("curl", "cc", "c++", "make", "tree-sitter"):
            self.assertIn(name, install)
            self.assertNotIn(name, runtime)
        for name in ("fzf", "zoxide"):
            self.assertNotIn(name, self.catalog.tool_names())
            self.assertNotIn(name, install)
            self.assertNotIn(name, runtime)
        self.assertIn("git", runtime)
        self.assertIn("tmux", runtime)
        self.assertIn("pandoc", runtime)

    def test_missing_settings_default_on_and_explicit_off_is_preserved(self):
        for preset in ("minimal", "recommended", "full", "custom"):
            config = self.catalog.normalized({
                "version": 2, "preset": preset, "features": {},
                "languages": {"toml": {}},
            })
            self.assertTrue(config["features"]["persistent_terminals"])
            self.assertTrue(config["languages"]["toml"]["formatter"])
        explicit = self.catalog.normalized({
            "version": 2, "preset": "minimal",
            "features": {"persistent_terminals": False},
            "languages": {"toml": {"lsp": False}},
        })
        self.assertFalse(explicit["features"]["persistent_terminals"])
        self.assertFalse(explicit["languages"]["toml"]["lsp"])
        self.assertTrue(explicit["languages"]["toml"]["formatter"])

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
        config = self.config_with(features=("typst_static_preview",))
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
        self.assertTrue(config["languages"]["typst"]["compiler"])
        self.assertEqual(self.catalog.language_runtime(config), set())
        config["languages"]["typst"]["compiler"] = False
        config["features"]["document_preview"] = True
        for platform in ("darwin", "linux"):
            self.assertEqual(self.catalog.feature_tools(config, platform),
                             {"tinymist", "termpdf", "pandoc", "typst"})

    def test_typst_preview_and_language_each_require_tinymist(self):
        config = self.config_with(features=("typst_preview",))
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
        self.assertIn("tinymist", self.catalog.runtime_tools(config, "linux"))
        self.assertNotIn("tinymist", self.catalog.preset_tools("minimal", "linux"))
        # The formatter shares Tinymist with the language server and never
        # adds a second package.
        config["languages"]["typst"]["lsp"] = False
        config["languages"]["typst"]["formatter"] = True
        self.assertEqual(self.catalog.component_tools(config), {"tinymist"})
        self.assertEqual(self.catalog.language_runtime(config), set())
        self.assertFalse(config["languages"]["typst"]["formatter"]
                         and config["languages"]["typst"]["lsp"])

    def test_github_is_not_enabled_by_git_integration(self):
        config = self.config_with(features=("git",))
        runtime = self.catalog.runtime_tools(config, "linux")
        self.assertIn("lazygit", runtime)
        self.assertNotIn("gh", runtime)
        config["features"]["github"] = True
        self.assertIn("gh", self.catalog.runtime_tools(config, "linux"))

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

    def test_toml_missing_components_default_on(self):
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
        self.assertFalse(disabled["languages"]["toml"]["lsp"])
        self.assertTrue(disabled["languages"]["toml"]["formatter"])

        config = self.config_with(components=(("toml", "formatter"),))
        config["languages"]["toml"]["lsp"] = True
        self.assertTrue(config["languages"]["toml"]["formatter"]
                        and config["languages"]["toml"]["lsp"])
        self.assertIn("taplo", self.catalog.runtime_tools(config, "linux"))
        self.assertNotIn("taplo", self.catalog.preset_tools("minimal", "linux"))

    def test_lsp_formatter_metadata_and_prerequisites(self):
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
            enabled = self.config_with(components=(
                (identifier, "lsp"), (identifier, "formatter")))
            self.assertTrue(enabled["languages"][identifier]["lsp"]
                            and enabled["languages"][identifier]["formatter"])
            enabled["languages"][identifier]["lsp"] = False
            self.assertFalse(enabled["languages"][identifier]["lsp"]
                             and enabled["languages"][identifier]["formatter"])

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
        try:
            nvim = load_app().tool_command("nvim")
        except (OSError, RuntimeError):
            self.skipTest("A compatible configured Neovim is required for the cross-language smoke test")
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

    def test_runtime_tools_follow_component_activation(self):
        config = self.config_with(components=(("c", "lsp"),))
        self.assertIn("clangd", self.catalog.runtime_tools(config, "linux"))
        config["languages"]["c"]["lsp"] = False
        config["languages"]["c"]["formatter"] = True
        self.assertIn("clangd", self.catalog.runtime_tools(config, "linux"))
        config["languages"]["c"]["formatter"] = False
        self.assertNotIn("clangd", self.catalog.runtime_tools(config, "linux"))

        config["languages"]["json"].update(lsp=True, formatter=True)
        self.assertIn("json-lsp", self.catalog.runtime_tools(config, "linux"))
        config["languages"]["json"].update(lsp=False, formatter=False)
        self.assertNotIn("json-lsp", self.catalog.runtime_tools(config, "linux"))

        config["languages"]["typst"].update(lsp=True, formatter=True)
        self.assertIn("tinymist", self.catalog.runtime_tools(config, "linux"))
        config["languages"]["typst"].update(lsp=False, formatter=False)
        self.assertNotIn("tinymist", self.catalog.runtime_tools(config, "linux"))

        config["languages"]["latex"].update(lsp=True, formatter=True, linter=True)
        runtime = self.catalog.runtime_tools(config, "linux")
        self.assertTrue({"texlab", "tex-fmt", "chktex"} <= runtime)
        config["languages"]["latex"].update(lsp=False)
        runtime = self.catalog.runtime_tools(config, "linux")
        self.assertNotIn("texlab", runtime)
        self.assertTrue({"tex-fmt", "chktex"} <= runtime)
        config["languages"]["latex"].update(formatter=False, linter=False)
        runtime = self.catalog.runtime_tools(config, "linux")
        self.assertFalse({"texlab", "tex-fmt", "chktex"} & runtime)

    def test_latex_defaults_and_provisioning(self):
        for preset in ("minimal", "recommended", "full"):
            config = self.catalog.preset_config(preset)
            self.assertEqual(config["languages"]["latex"],
                             {"lsp": True, "formatter": True, "linter": True})
        self.assertEqual(self.catalog.component_backend("latex", "formatter"), "cli")
        self.assertEqual(self.catalog.component_requires("latex", "formatter"), [])
        self.assertEqual(self.catalog.languages["latex"]["filetypes"],
                         ["tex", "plaintex", "bib"])

        old = self.catalog.normalized({"version": 2, "languages": {}})
        self.assertTrue(old["languages"]["latex"]["lsp"])
        self.assertTrue(old["languages"]["latex"]["formatter"])
        self.assertTrue(old["languages"]["latex"]["linter"])
        self.assertNotIn("texlab", self.catalog.preset_tools("minimal", "linux"))
        self.assertIn("texlab", self.catalog.preset_tools("full", "linux"))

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
        config, source = renorm_config.load_or_default(self.app, self.catalog, "linux")
        self.assertEqual(source, "default")
        self.assertEqual(config["version"], 2)
        self.assertEqual(config["preset"], "minimal")
        self.assertTrue(all(config["features"].values()))
        self.assertTrue(all(role for language in config["languages"].values()
                            for role in language.values()))
        self.assertNotIn("retain", config)
        self.assertNotIn("default", config["dependencies"])
        self.assertFalse(config_path(self.app).exists())

    def test_legacy_configuration_is_rejected_by_normal_loading(self):
        self.app.CONFIG.mkdir(parents=True)
        config_path(self.app).write_text(json.dumps({
            "version": 1, "preset": "minimal", "features": {},
            "languages": {}, "dependencies": {"default": "auto", "overrides": {}},
            "retain": [], "python": {"mode": "auto", "path": None}}))
        with self.assertRaises(RuntimeError) as caught:
            renorm_config.load_or_default(self.app, self.catalog, "linux")
        message = str(caught.exception)
        self.assertIn("incompatible format", message.lower())
        self.assertIn("cannot be upgraded directly", message)
        self.assertIn("Uninstall RenormTerm", message)
        self.assertIn("back up and move aside", message.lower())
        self.assertIn("or remove it", message.lower())
        self.assertIn("release notes", message.lower())
        self.assertNotIn("v0.1.0", message)
        self.assertNotIn("installation.md", message)

    def test_legacy_ownership_evidence_without_config_is_rejected_without_changes(self):
        evidence = self.app.STATE / "dependencies.json"
        evidence.parent.mkdir(parents=True)
        evidence.write_text('{"preserve": true}')
        before = evidence.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "cannot be upgraded directly"):
            renorm_config.load_or_default(self.app, self.catalog, "linux")
        self.assertEqual(evidence.read_bytes(), before)

    def test_legacy_recovery_index_without_config_is_rejected_without_changes(self):
        index = self.app.STATE / "managed/index.json"
        index.parent.mkdir(parents=True)
        index.write_text(json.dumps({"version": 2, "workspaces": {}, "terminals": {}}))
        before = index.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "cannot be upgraded directly"):
            renorm_config.load_or_default(self.app, self.catalog, "linux")
        self.assertEqual(index.read_bytes(), before)

    def test_valid_current_config_does_not_conceal_legacy_recovery_index(self):
        config_path(self.app).parent.mkdir(parents=True)
        save(self.app, self.catalog.default_config())
        index = self.app.STATE / "managed/index.json"
        index.parent.mkdir(parents=True)
        index.write_text(json.dumps({"version": 2, "workspaces": {}, "terminals": {}}))
        config_before = config_path(self.app).read_bytes()
        index_before = index.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "cannot be upgraded directly"):
            renorm_config.load_or_default(self.app, self.catalog, "linux")
        self.assertEqual(config_path(self.app).read_bytes(), config_before)
        self.assertEqual(index.read_bytes(), index_before)

    def test_malformed_or_unsafe_recovery_index_is_not_classified_as_legacy(self):
        config_path(self.app).parent.mkdir(parents=True)
        save(self.app, self.catalog.default_config())
        index = self.app.STATE / "managed/index.json"
        index.parent.mkdir(parents=True)
        cases = {
            "malformed": b"{broken",
            "future": json.dumps({"version": 4, "workspaces": {}, "terminals": {}}).encode(),
        }
        for label, content in cases.items():
            with self.subTest(label=label):
                index.write_bytes(content)
                with self.assertRaises(RuntimeError) as caught:
                    renorm_config.load_or_default(self.app, self.catalog, "linux")
                message = str(caught.exception)
                self.assertIn("Invalid RenormTerm recovery index", message)
                self.assertNotIn("cannot be upgraded directly", message)
                self.assertEqual(index.read_bytes(), content)
        index.unlink()
        target = self.app.STATE / "managed/current.json"
        target.write_text(json.dumps({"version": 3, "workspaces": {}, "terminals": {}}))
        index.symlink_to(target)
        with self.assertRaisesRegex(RuntimeError, "Invalid RenormTerm recovery index"):
            renorm_config.load_or_default(self.app, self.catalog, "linux")
        self.assertTrue(index.is_symlink())

    def test_current_config_and_recovery_index_load_without_changes(self):
        config_path(self.app).parent.mkdir(parents=True)
        save(self.app, self.catalog.default_config())
        index = self.app.STATE / "managed/index.json"
        index.parent.mkdir(parents=True)
        index.write_text(json.dumps({"version": 3, "workspaces": {}, "terminals": {}}))
        before = (config_path(self.app).read_bytes(), index.read_bytes())
        config, source = renorm_config.load_or_default(self.app, self.catalog, "linux")
        self.assertEqual(source, "existing")
        self.assertEqual(config["version"], 2)
        self.assertEqual((config_path(self.app).read_bytes(), index.read_bytes()), before)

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

    def test_explicit_default_override_round_trips_while_missing_override_inherits(self):
        config = self.catalog.default_config()
        config["dependencies"]["overrides"]["typst"] = "private"
        save(self.app, config)
        saved = load(self.app, self.catalog)
        self.assertEqual(saved["dependencies"]["overrides"], {"typst": "private"})
        deps = Dependencies(self.app)
        self.assertEqual(deps.configured_policy(saved, "typst"), "private")
        saved["dependencies"]["overrides"].clear()
        self.assertEqual(deps.configured_policy(saved, "typst"), "private")
        self.assertIsNone(saved["dependencies"].get("default"))

    def test_existing_config_is_not_replaced_by_a_new_default(self):
        save(self.app, self.catalog.preset_config("full"))
        config, source = renorm_config.load_or_default(self.app, self.catalog, "linux")
        self.assertEqual(source, "existing")
        self.assertEqual(config["preset"], "full")
        options = SimpleNamespace(preset=None, feature=[], language=[], component=[],
                                  mode=None, dep=[], update=False, local=False, dry_run=True)
        selected = from_options(self.app, options)
        self.assertEqual(selected["preset"], "full")
        self.assertTrue(selected["features"]["document_preview"])

    def test_explicit_preset_keeps_activation_and_changes_provisioning(self):
        options = SimpleNamespace(preset="recommended", feature=[("document_preview", False)],
                                  language=[("python", False)], component=[],
                                  dep=[("pandoc", "shared")],
                                  update=False, local=False, dry_run=True)
        config = from_options(self.app, options)
        self.assertEqual(config["preset"], "recommended")
        self.assertFalse(config["features"]["document_preview"])
        self.assertFalse(config["languages"]["python"]["lsp"])
        self.assertNotIn("default", config["dependencies"])
        self.assertEqual(config["dependencies"]["overrides"]["pandoc"], "shared")
        self.assertIn("termpdf", Catalog(ROOT).preset_tools("recommended", "linux"))
        self.assertNotIn("tinymist", Catalog(ROOT).preset_tools("recommended", "linux"))

    def test_feature_override_does_not_change_preset_or_provisioning(self):
        catalog = Catalog(ROOT)
        minimal = catalog.preset_tools("minimal", "linux")
        options = SimpleNamespace(preset=None, feature=[("typst_preview", True)],
                                  language=[], component=[("latex", "lsp", True)],
                                  dep=[], update=False, local=False, dry_run=True)
        config = from_options(self.app, options)
        self.assertEqual(config["preset"], "minimal")
        self.assertTrue(config["features"]["typst_preview"])
        self.assertTrue(config["languages"]["latex"]["lsp"])
        self.assertEqual(catalog.preset_tools("minimal", "linux"), minimal)
        self.assertNotIn("tinymist", catalog.preset_tools("minimal", "linux"))
        self.assertIn("tinymist", catalog.runtime_tools(config, "linux"))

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

    def test_nvim_child_receives_original_user_init_path(self):
        original = self.base / "original xdg"
        runtime = self.base / "runtime"
        (runtime / "tools").mkdir(parents=True)
        with patch.dict(os.environ, {
                "RENORM_ORIGINAL_XDG_CONFIG_HOME": str(original),
                "PATH": os.environ.get("PATH", "")}):
            env = self.app.nvim_env(runtime)
        self.assertEqual(env["RENORM_USER_NVIM_INIT"], str(original / "nvim/init.lua"))
        self.assertEqual(env["XDG_CONFIG_HOME"], str(self.app.CONFIG.parent))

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
        shared = self.base / "home/.local/bin/gh"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text("#!/bin/sh\ncase \"$1\" in --version) echo 'gh 2.106.0';; *) exit 0;; esac\n")
        shared.chmod(0o755)
        private = self.app.RUNTIME_DATA / "tools/gh/gh"
        self.tool(private, "gh 2.106.0")
        self.deps.base_path = [shared.parent]
        self.deps.names = ["gh"]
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
            "schema": renorm_deps.DEPENDENCY_SCHEMA_VERSION, "selected": {}}))
        private_fixture.seed_release(self.deps.app, "nvim",
                                     path=self.deps.app.RUNTIME_DATA / "tools/nvim")
        self.deps.base_path = [shared.parent]
        self.deps.names = ["nvim"]
        self.deps.libraries = {}
        with redirect_stdout(io.StringIO()):
            selected = self.deps.scan(names=["nvim"], policies={"nvim": "shared"})
            self.assertEqual(selected["nvim"], shared)
            selected = self.deps.scan(names=["nvim"], policies={"nvim": "private"})
            self.assertEqual(selected["nvim"], private)

    def test_mason_state_distinguishes_private_and_shared(self):
        private = self.app.RUNTIME_DATA / "mason/bin/ruff"
        self.tool(private, "ruff 0.17.6")
        receipt = self.app.RUNTIME_DATA / "mason/packages/ruff/mason-receipt.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({"source": {"id": "pkg:github/astral-sh/ruff@0.17.6"}}))
        presence = self.deps.mason_presence("ruff")
        self.assertEqual(presence["private"], private)
        self.assertEqual(presence["version"], "0.17.6")


    def test_documented_no_backup_removal_clears_only_legacy_records(self):
        removal = """(
  set -eu
  config_dir="${XDG_CONFIG_HOME:-$HOME/.config}/renormterm"
  state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/renormterm"
  rm -f -- "$config_dir/config.json" "$state_dir/dependencies.json"
  rm -rf -- "$state_dir/managed"
)"""
        catalog = Catalog(ROOT)
        platform = "darwin" if sys.platform == "darwin" else "linux"
        temp_root = "/var/tmp" if Path("/var/tmp").is_dir() else None
        asset_runtime = None
        asset_selected = {}
        asset_nvim = None
        candidates = []
        if os.environ.get("RENORM_DATA"):
            candidates.append(Path(os.environ["RENORM_DATA"]))
        if os.environ.get("XDG_DATA_HOME"):
            candidates.append(Path(os.environ["XDG_DATA_HOME"]) / "renormterm/runtime")
        candidates.append(Path.home() / ".local/share/renormterm/runtime")
        for candidate in dict.fromkeys(candidates):
            try:
                saved = json.loads((candidate / "dependencies.json").read_text())
                selected = saved.get("selected") or {}
                value = selected.get("nvim")
                if not isinstance(value, str):
                    continue
                nvim = Path(value)
                if not nvim.is_absolute():
                    nvim = candidate / nvim
                if (not (candidate / "lazy").is_dir()
                        or not (candidate / "site").is_dir()
                        or not nvim.is_file() or not os.access(nvim, os.X_OK)):
                    continue
            except (OSError, ValueError):
                continue
            asset_runtime, asset_selected, asset_nvim = candidate, selected, nvim
            break
        if asset_runtime is None:
            self.skipTest("verified runtime assets with a selected Neovim are unavailable")
        with TemporaryDirectory(prefix="rt-minimal-artifact-", dir=temp_root) as artifacts:
            artifact_dir = Path(artifacts)
            built = subprocess.run(
                [sys.executable, "-B", str(ROOT / "scripts/package_release.py"),
                 "build", "--local", "--output-dir", str(artifact_dir)],
                cwd=ROOT, text=True, capture_output=True, timeout=60)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            archive = Path(built.stdout.strip())
            verified = subprocess.run(
                [sys.executable, "-B", str(ROOT / "scripts/package_release.py"),
                 "verify", str(archive)],
                cwd=ROOT, text=True, capture_output=True, timeout=60)
            self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
            for custom in (False, True):
                base = None
                with self.subTest(custom_xdg=custom), TemporaryDirectory(
                        prefix="rt-minimal-install-", dir=temp_root) as folder:
                    base = Path(folder)
                    home = base / "home"
                    home.mkdir()
                    (base / "run").mkdir(mode=0o700)
                    (base / "tmp").mkdir(mode=0o700)
                    tools = base / "bin"
                    tools.mkdir(mode=0o700)
                    # Hydrate the disposable runtime with the verified plugin and
                    # parser cache so the minimal install runs without downloads.
                    nvim_wrapper = tools / "nvim"
                    nvim_wrapper.write_text(
                        "#!" + sys.executable + "\n"
                        "import os, shutil, sys\n"
                        "from pathlib import Path\n"
                        "runtime = os.environ.get('RENORM_DATA')\n"
                        "if runtime:\n"
                        "    target = Path(runtime)\n"
                        "    for name, source in (('lazy', Path(" + repr(str(asset_runtime / "lazy")) + ")),\n"
                        "                          ('site', Path(" + repr(str(asset_runtime / "site")) + "))):\n"
                        "        destination = target / name\n"
                        "        if not destination.exists():\n"
                        "            shutil.copytree(source, destination, symlinks=True)\n"
                        "os.execv(" + repr(str(asset_nvim)) + ", ["
                        + repr(str(asset_nvim)) + ", *sys.argv[1:]])\n")
                    nvim_wrapper.chmod(0o755)
                    for name in catalog.preset_tools("minimal", platform):
                        if name == "nvim":
                            continue
                        value = asset_selected.get(name)
                        if not isinstance(value, str):
                            continue
                        source = Path(value)
                        if not source.is_absolute():
                            source = asset_runtime / source
                        if source.is_file() and os.access(source, os.X_OK):
                            (tools / name).symlink_to(source)
                    env = {key: value for key, value in os.environ.items()
                           if not key.startswith("RENORM_")
                           and key not in ("XDG_CONFIG_HOME", "XDG_STATE_HOME",
                                           "XDG_DATA_HOME", "XDG_CACHE_HOME")}
                    env["HOME"] = str(home)
                    env["RENORM_PYTHON"] = sys.executable
                    env["XDG_RUNTIME_DIR"] = str(base / "run")
                    env["TMPDIR"] = str(base / "tmp")
                    env["PATH"] = os.pathsep.join((str(tools), os.environ.get("PATH", os.defpath)))
                    if custom:
                        config_home = base / "xdg-config"
                        state_home = base / "xdg-state"
                        data_home = base / "xdg-data"
                        cache_home = base / "xdg-cache"
                        env.update({
                            "XDG_CONFIG_HOME": str(config_home),
                            "XDG_STATE_HOME": str(state_home),
                            "XDG_DATA_HOME": str(data_home),
                            "XDG_CACHE_HOME": str(cache_home),
                        })
                    else:
                        config_home = home / ".config"
                        state_home = home / ".local/state"
                        data_home = home / ".local/share"
                        cache_home = home / ".cache"
                    config_dir = config_home / "renormterm"
                    state_dir = state_home / "renormterm"
                    config_dir.mkdir(parents=True)
                    state_dir.mkdir(parents=True)
                    legacy_config = {
                        "version": 1, "preset": "minimal", "features": {},
                        "languages": {},
                        "dependencies": {"default": "auto", "overrides": {}},
                        "retain": [], "python": {"mode": "auto", "path": None},
                    }
                    (config_dir / "config.json").write_text(json.dumps(legacy_config))
                    (state_dir / "dependencies.json").write_text('{"preserve": true}')
                    (state_dir / "managed").mkdir()
                    (state_dir / "managed/index.json").write_text(json.dumps({
                        "version": 2, "workspaces": {}, "terminals": {}}))
                    local_lua = config_dir / "local.lua"
                    local_lua.write_text("-- user customization\n")
                    settings = config_dir / "settings.json"
                    settings.write_text('{"version": 1}\n')
                    keep = state_dir / "keep.txt"
                    keep.write_text("unrelated\n")
                    app = SimpleNamespace(
                        CONFIG=config_dir, STATE=state_dir,
                        MANIFEST=state_dir / "deployment.json",
                        RUNTIME_DATA=data_home / "renormterm/runtime")
                    with self.assertRaisesRegex(RuntimeError, "cannot be upgraded directly"):
                        renorm_config.load_or_default(app, catalog, "linux")

                    subprocess.run(["/bin/sh", "-c", removal], env=env, check=True,
                                   timeout=30)

                    self.assertFalse((config_dir / "config.json").exists())
                    self.assertFalse((state_dir / "dependencies.json").exists())
                    self.assertFalse((state_dir / "managed").exists())
                    self.assertTrue(local_lua.is_file())
                    self.assertEqual(local_lua.read_text(), "-- user customization\n")
                    self.assertTrue(settings.is_file())
                    self.assertTrue(settings.read_text() == '{"version": 1}\n')
                    self.assertTrue(keep.is_file())
                    self.assertEqual(keep.read_text(), "unrelated\n")
                    self.assertFalse(renorm_config.legacy_evidence(app))
                    loaded, source = renorm_config.load_or_default(app, catalog, "linux")
                    self.assertEqual(source, "default")
                    self.assertEqual(loaded["version"], renorm_config.CONFIG_VERSION)
                    self.assertEqual(loaded["preset"], "minimal")
                    self.assertNotIn("retain", loaded)
                    self.assertFalse((config_dir / "config.json").exists(),
                                     "legacy configuration was implicitly migrated")

                    install = subprocess.run(
                        ["/bin/sh", str(ROOT / "install.sh"), "--archive", str(archive),
                         "--yes", "--preset", "minimal", "--dependency-mode", "auto",
                         "--pilot", "--local"],
                        env=env, cwd=home, text=True, capture_output=True, timeout=120)
                    self.assertEqual(install.returncode, 0, install.stdout + install.stderr)
                    config_file = config_dir / "config.json"
                    self.assertTrue(config_file.is_file())
                    installed = json.loads(config_file.read_text())
                    self.assertEqual(installed["version"], renorm_config.CONFIG_VERSION)
                    self.assertEqual(installed["preset"], "minimal")
                    self.assertEqual(set(installed["dependencies"]), {"overrides"})
                    self.assertNotIn("retain", installed)
                    manifest_path = state_dir / "deployment.json"
                    self.assertTrue(manifest_path.is_file())
                    manifest = json.loads(manifest_path.read_text())
                    self.assertEqual(manifest["application_owner"], "renormterm")
                    version_root = Path(manifest["root"])
                    self.assertEqual(version_root.parent,
                                     (data_home / "renormterm-app/versions").resolve())
                    self.assertEqual(version_root.name, manifest["artifact_id"])
                    entry = home / ".local/bin/renorm"
                    self.assertTrue(entry.is_symlink())
                    self.assertEqual(entry.readlink(), version_root / "bin/renorm")
                    self.assertTrue((config_dir / "nvim").is_symlink())
                    self.assertEqual((config_dir / "nvim").readlink(), version_root / "config/nvim")
                    runtime = data_home / "renormterm/runtime"
                    self.assertTrue(runtime.is_dir() and not runtime.is_symlink())
                    deps_data = json.loads((runtime / "dependencies.json").read_text())
                    self.assertEqual(deps_data.get("schema"), renorm_deps.DEPENDENCY_SCHEMA_VERSION)
                    self.assertEqual(set(deps_data), {"schema", "selected"})
                    self.assertTrue((runtime / "lazy").is_dir())
                    self.assertTrue((runtime / "site").is_dir())
                    unsupported = ({"gio", "systemctl", "systemd-run"}
                                   if sys.platform == "darwin" else set())
                    platform_core = [name for name in catalog.core if name not in unsupported]
                    for name in platform_core:
                        command = runtime / "commands" / name
                        self.assertTrue(command.is_file() and not command.is_symlink(),
                                        f"missing applied binding: {name}")

                    doctor = subprocess.run(
                        [str(entry), "manage", "doctor", "--recheck"],
                        env=env, cwd=home, text=True, capture_output=True, timeout=120)
                    self.assertNotIn("Traceback", doctor.stderr)
                    self.assertNotIn("Dependency validation error:", doctor.stdout)
                    self.assertIn("Deployment: registered", doctor.stdout)
                    self.assertIn("Dependency validation: ok", doctor.stdout)
                    self.assertIn("Runtime lock: matches application", doctor.stdout)
                    statuses = [path for path in (state_dir / "validation").glob("*.json")
                                if path.is_file()]
                    self.assertTrue(statuses, "doctor did not publish validation evidence")
                    status = json.loads(max(statuses, key=lambda path: path.stat().st_mtime_ns).read_text())
                    self.assertEqual(status.get("status"), "ok")
                    for name in platform_core:
                        tool = (status.get("tools") or {}).get(name)
                        self.assertIsNotNone(tool, f"core binding missing from validation: {name}")
                        self.assertTrue(tool.get("ok"), (name, tool))
                        self.assertTrue(tool.get("binding_ok"), (name, tool))
                    self.assertTrue(local_lua.is_file())
                    self.assertEqual(local_lua.read_text(), "-- user customization\n")
                    self.assertTrue(settings.is_file())
                    self.assertTrue(keep.is_file())
                    self.assertEqual(keep.read_text(), "unrelated\n")
                    self.assertEqual(list((base / "tmp").glob("renorm-install.*")), [])
                    self.assertEqual(list((base / "tmp").glob("renorm-local.*")), [])
                    self.assertEqual(list((data_home / "renormterm").glob(".candidate-*")), [])
                self.assertFalse(base.exists(), "disposable environment was not fully cleaned")
        self.assertFalse(Path(artifacts).exists(), "artifact workspace was not fully cleaned")


if __name__ == "__main__":
    unittest.main()
