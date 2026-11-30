#!/usr/bin/env python3
"""Feature catalog, configuration migration and optional dependency checks."""

import json
import os
from pathlib import Path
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
from renorm_config import Catalog, config_path, from_options, load, migrate, save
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
        config = self.catalog.default_config()
        config["languages"]["python"]["lsp"] = True
        usage = self.catalog.tool_usage(config)
        self.assertIn("Persistent terminals", usage["tmux"])
        self.assertIn("Core editor", usage["nvim"])
        self.assertIn("Python LSP", usage["pyright"])
        self.assertIn("Python LSP runtime", usage["node"])
        self.assertIn("Python LSP runtime", usage["npm"])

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
        self.assertFalse(recommended["features"]["github"])
        self.assertFalse(recommended["features"]["document_preview"])
        self.assertFalse(any(role for language in recommended["languages"].values()
                             for role in language.values()))

        full = self.catalog.preset_config("full")
        self.assertTrue(all(full["features"].values()))
        self.assertTrue(all(role for language in full["languages"].values()
                            for role in language.values()))

    def test_required_tools_follow_enabled_features(self):
        minimal = self.catalog.default_config()
        required = self.catalog.required_tools(minimal, "darwin")
        self.assertIn("nvim", required)
        for name in ("pandoc", "termpdf", "typst", "lazygit", "gh", "node", "npm"):
            self.assertNotIn(name, required)
        self.assertNotIn("timg", required)
        self.assertNotIn("timg", self.catalog.required_tools(minimal, "linux"))

        recommended = self.catalog.preset_config("recommended")
        required = self.catalog.required_tools(recommended, "linux")
        self.assertTrue({"termpdf", "lazygit", "git"} <= required)
        for name in ("pandoc", "typst", "tinymist", "gh", "pyright"):
            self.assertNotIn(name, required)
        self.assertIn("timg", required)

        full = self.catalog.preset_config("full")
        required = self.catalog.required_tools(full, "linux")
        self.assertTrue({"pandoc", "pyright", "clangd", "ruff", "node", "npm",
                         "typst", "tinymist", "gh"} <= required)

    def test_typst_preview_and_language_each_require_tinymist(self):
        config = self.catalog.preset_config("minimal")
        config["features"]["typst_preview"] = True
        self.assertEqual(self.catalog.component_tools(config), set())
        self.assertIn("tinymist", self.catalog.required_tools(config, "linux"))
        config["languages"]["typst"]["lsp"] = True
        self.assertIn("tinymist", self.catalog.component_tools(config))
        self.assertIn("tinymist", self.catalog.required_tools(config, "linux"))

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
        mason = {line.split("@", 1)[0] for line in (ROOT / "deps/mason.txt").read_text().splitlines()}
        for feature in self.catalog.features.values():
            for tool in feature.get("tools", []):
                self.assertTrue(tool in compatibility or tool in apt or tool in release_names
                                or tool in mason, f"{feature['id']}: {tool}")

    def test_language_components_reference_pinned_mason_tools(self):
        pinned = {line.split("@", 1)[0] for line in (ROOT / "deps/mason.txt").read_text().splitlines()}
        for language in self.catalog.languages.values():
            for tools in language.get("components", {}).values():
                for tool in tools:
                    self.assertIn(tool, pinned)
                    self.assertIn(tool, self.catalog.mason)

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
        self.assertEqual(config["preset"], "minimal")
        self.assertFalse(config_path(self.app).exists())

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
        config, source = migrate(self.app, self.catalog, "darwin")
        self.assertEqual(source, "migrated")
        self.assertEqual(config["preset"], "custom")
        self.assertEqual(config["dependencies"]["default"], "manual")
        self.assertEqual(config["dependencies"]["overrides"], {"lazygit": "shared"})
        self.assertTrue(config["features"]["pdf_preview"])
        self.assertTrue(config["features"]["document_preview"])
        self.assertTrue(config["features"]["github"])
        self.assertTrue(config["languages"]["python"]["lsp"])
        self.assertFalse(config["languages"]["lua"]["lsp"])
        self.assertFalse(config_path(self.app).exists())

    def test_migration_keeps_recorded_feature_enabled_when_tool_is_temporarily_missing(self):
        runtime = self.app.RUNTIME_DATA
        runtime.mkdir(parents=True)
        (runtime / "dependencies.json").write_text(json.dumps({
            "policy": {"default": "private"},
            "selected": {"nvim": "tools/nvim/nvim", "gh": "tools/gh/gh",
                         "lazygit": "tools/lazygit/lazygit", "git": "/usr/bin/git"},
        }))
        config, _ = migrate(self.app, self.catalog, "linux")
        self.assertTrue(config["features"]["github"])

    def test_migration_preserves_selected_shared_release_under_private_policy(self):
        runtime = self.app.RUNTIME_DATA
        runtime.mkdir(parents=True)
        (runtime / "dependencies.json").write_text(json.dumps({
            "policy": {"default": "private", "overrides": {}},
            "selected": {"nvim": "tools/nvim/nvim-macos-arm64/bin/nvim",
                         "typst": "/opt/homebrew/bin/typst"},
        }))
        config, _ = migrate(self.app, self.catalog, "darwin")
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
        config, _ = migrate(self.app, self.catalog, "linux")
        self.assertEqual(config["preset"], "custom")
        self.assertTrue(config["features"]["pdf_preview"])
        self.assertTrue(config["features"]["git"])
        self.assertFalse(config["features"]["typst_preview"])
        self.assertFalse(config["features"]["github"])
        self.assertFalse(config["languages"]["typst"]["lsp"])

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
                                  mode="private", dep=[("pandoc", "shared")],
                                  update=False, local=False, dry_run=True)
        config = from_options(self.app, options)
        self.assertEqual(config["preset"], "custom")
        self.assertTrue(config["features"]["document_preview"])
        self.assertTrue(config["languages"]["python"]["lsp"])
        self.assertEqual(config["dependencies"]["default"], "private")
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
        duplicates = self.deps.duplicates(["fzf"])
        self.assertEqual(len(duplicates), 1)
        self.assertEqual({item["source"] for item in duplicates[0]["candidates"]},
                         {"private", "shared"})
        ownership = {item["source"]: item["ownership"] for item in duplicates[0]["candidates"]}
        self.assertEqual(ownership["private"], "renormterm")
        self.assertEqual(ownership["shared"], "unknown")

    def test_shared_and_private_policies_do_not_cross_sources(self):
        shared = self.base / "home/.local/bin/nvim"
        shared.parent.mkdir(parents=True, exist_ok=True)
        private = self.app.RUNTIME_DATA / "tools/nvim/nvim-macos-arm64/bin/nvim"
        for path in (shared, private):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\nprintf '%s\\n' 'NVIM v0.12.0'\n")
            path.chmod(0o755)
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
