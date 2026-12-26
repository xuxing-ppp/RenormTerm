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


    def test_tool_usage_includes_core_and_language_runtime(self):
        config = self.catalog.preset_config("recommended")
        config["languages"]["python"]["lsp"] = True
        usage = self.catalog.tool_usage(config)
        self.assertIn("Persistent Terminals", usage["tmux"])
        self.assertIn("Core editor", usage["nvim"])
        self.assertIn("Python LSP", usage["pyright"])
        self.assertIn("Python LSP runtime", usage["node"])
        self.assertIn("Python LSP runtime", usage["npm"])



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




if __name__ == "__main__":
    unittest.main()
