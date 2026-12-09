#!/usr/bin/env python3
"""Update, migration, clean and uninstall plans and transactions."""

from contextlib import contextmanager, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

import renorm_config
import renorm_deps
import renorm_maintenance as maintenance
import renorm_platform
from renorm_config import Catalog


def load_app():
    loader = SourceFileLoader("renorm_maintenance_fixture", str(ROOT / "bin/renorm"))
    spec = spec_from_loader(loader.name, loader)
    module = module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


class FakeManager:
    def __init__(self, base):
        self.socket = base / "run/zellij/tmux"
        self.store = base / "state/renormterm/managed"
        self.reaper = "renorm-test-reap"

    def zellij_sessions(self, **options):
        return {}

    def live(self):
        return {}

    def terminals(self, workspace=None):
        return []

    def terminal_activity(self):
        return [row["id"] for row in self.terminals()]

    def scope(self, kind, key=""):
        return set()

    def systemctl(self, *args, **kwargs):
        return SimpleNamespace(returncode=1, stderr="")

    @contextmanager
    def locked(self, write=False):
        index = self.store / "index.json"
        data = json.loads(index.read_text()) if index.is_file() else {"workspaces": {}, "terminals": {}}
        data.setdefault("workspaces", {})
        data.setdefault("terminals", {})
        yield data

    def pick(self, title, items, default=None, dangerous=()):
        return default


def fake_tool(path, name="typst", version="typst 0.15.1"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"""#!/bin/sh
case "$1" in
  compile)
    if [ "$2" = "--help" ]; then printf '%s\\n' '--root'; else
      out="$4"; [ -n "$out" ] && printf '%%PDF-1.4\\n' > "$out"
    fi ;;
  --version) printf '%s\\n' '{version}' ;;
  *) printf '%s\\n' '{version}' ;;
esac
""")
    path.chmod(0o755)
    return path


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        # The transaction fixtures invoke the installer without a terminal.
        stdin = patch.object(sys.stdin, "isatty", return_value=False)
        stdin.start()
        self.addCleanup(stdin.stop)
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.app = load_app()
        self.addCleanup(lambda: sys.modules.pop("renorm_maintenance_fixture", None))
        self.manager = FakeManager(self.base)
        self.patch = patch.multiple(
            self.app,
            HOME=self.base / "home",
            CONFIG=self.base / "config/renormterm",
            DATA=self.base / "data/renormterm",
            STATE=self.base / "state/renormterm",
            CACHE=self.base / "cache/renormterm",
            RUNTIME_DATA=self.base / "data/renormterm/runtime",
            MANIFEST=self.base / "state/renormterm/deployment.json",
            ENTRY=self.base / "home/.local/bin/renorm",
            host=SimpleNamespace(
                DARWIN=False, LINUX=True, MANAGED=False,
                copy_runtime=renorm_platform.copy_runtime, preview_ended=renorm_platform.preview_ended),
            manager=lambda: self.manager,
            zellij_env=lambda make=True: {"ZELLIJ_SOCKET_DIR": str(self.base / "run/zellij")},
            paths=lambda: {},
            install_lazy=lambda runtime: None,
            editor_check=lambda *args, **kwargs: None,
            needs_lua_launcher_repair=lambda runtime: False,
        )
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.stdout = patch("sys.stdout", new=io.StringIO())
        self.stdout.start()
        self.addCleanup(self.stdout.stop)
        self.app.STATE.mkdir(parents=True)
        self.catalog = Catalog(ROOT)

    def save_config(self, feature=None):
        config = self.catalog.default_config()
        if feature:
            config["features"][feature] = True
            config["preset"] = "custom"
        renorm_config.save(self.app, config)
        return config

    def runtime(self):
        self.app.RUNTIME_DATA.mkdir(parents=True, exist_ok=True)
        return self.app.RUNTIME_DATA

    def selection(self, selected, policy=None, releases=None):
        runtime = self.runtime()
        (runtime / "dependencies.json").write_text(json.dumps({
            "policy": policy or {"default": "private", "overrides": {}},
            "selected": selected, "verified": {},
            "releases": releases or {},
        }))
        return runtime

    def deps(self):
        return renorm_deps.Dependencies(self.app)

    def receipt(self, name, version="0.17.6"):
        package = self.app.RUNTIME_DATA / "mason/packages" / name
        package.mkdir(parents=True)
        receipt = package / "mason-receipt.json"
        receipt.write_text(json.dumps({"source": {"id": f"pkg:github/example/{name}@{version}"}}))
        return package, receipt

    def test_existing_unchanged_mason_package_is_not_claimed_as_managed(self):
        self.runtime()
        self.receipt("ruff")
        deps = self.deps()
        before = deps.mason_receipts()
        deps.sync_mason_records(["ruff"], before=before)
        self.assertFalse(deps.mason_record("ruff"))
        deps.sync_mason_records(["ruff"], before={})
        self.assertTrue(deps.mason_record("ruff"))

    def test_status_reports_duplicates_and_protects_manual_mason(self):
        config = self.save_config("document_preview")
        config["features"]["persistent_terminals"] = True
        renorm_config.save(self.app, config)
        private = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        shared = fake_tool(self.app.ENTRY.parent / "typst")
        self.selection({"typst": "tools/typst/typst"})
        package, _ = self.receipt("ruff")
        manual, _ = self.receipt("marksman", "2026-02-08")
        deps = self.deps()
        meta = deps.mason_receipts()["ruff"]
        deps.records["mason"] = {"ruff": {key: meta[key] for key in
                                          ("source", "version", "receipt_sha256")}}
        deps.store()

        with patch.object(renorm_deps.Dependencies, "public_path",
                          return_value=[self.app.ENTRY.parent]):
            report = maintenance.status(self.app)
        self.assertIsInstance(report["shared"], list)
        self.assertEqual([item["name"] for item in report["duplicates"]], ["typst"])
        sources = {item["source"] for item in report["duplicates"][0]["candidates"]}
        self.assertEqual(sources, {"private", "shared"})
        typst = next(item for item in report["tools"] if item["name"] == "typst")
        self.assertEqual(typst["backend"], "Official Release")
        tmux = next(item for item in report["tools"] if item["name"] == "tmux")
        self.assertIn("Persistent Terminals", tmux["used_by"])
        self.assertEqual(typst["policy"], "auto")
        self.assertEqual(report["mason"]["managed_unused"][0]["backend"], "Mason")
        self.assertEqual(report["mason"]["managed_unused"][0]["source"], "private")
        self.assertEqual([item["name"] for item in report["mason"]["managed_unused"]], ["ruff"])
        self.assertEqual([item["name"] for item in report["mason"]["manual"]], ["marksman"])
        self.assertEqual(report["python"]["configuration"]["mode"], "auto")
        self.assertTrue(private.is_file() and shared.is_file())
        self.assertTrue(package.is_dir() and manual.is_dir())

    def test_duplicate_same_class_removal_keeps_selected_external_installation(self):
        config = self.save_config("document_preview")
        external = fake_tool(self.base / "external/typst")
        alias = self.base / "alias/typst"
        alias.parent.mkdir()
        alias.symlink_to(external)
        runtime = self.selection({"typst": str(external)})
        selection = runtime / "dependencies.json"
        (runtime / "mason-selected.txt").write_text("")
        payload = json.loads(selection.read_text())
        payload["verified"] = {"typst": renorm_deps.signature(external)}
        selection.write_text(json.dumps(payload))
        deps = self.deps()
        with patch.object(deps, "unpack", side_effect=lambda name, folder: fake_tool(folder / name)):
            owned = deps.publish("typst")
        dependencies = renorm_deps.Dependencies

        def fixture(app):
            deps = dependencies(app)
            deps.names = ["typst"]
            deps.mason = deps.libraries = {}
            deps.base_path = [external.parent, alias.parent, owned.parent]
            return deps

        with patch.object(renorm_deps, "Dependencies", side_effect=fixture):
            data = maintenance.inventory(self.app, config, config, observe=True)
            record = data["by_name"]["typst"]
            installed = record["candidates"]
            self.assertEqual(len(installed), 2)
            self.assertEqual(data["duplicates"], [{"name": "typst", "candidates": installed}])
            self.assertEqual(record["active_candidate"]["path"], str(external))
            shared = next(item for item in installed if item["ownership"] == "renormterm")
            plan = maintenance.plan_package_uninstall(
                self.app, "typst", installation=maintenance.package_installation(shared))
            self.assertEqual(plan["errors"], [])
            self.assertEqual(plan["blockers"], [])
            self.assertEqual(plan["install_signature"]["paths"]["typst"], str(external))
            self.assertEqual([item["kind"] for item in plan["remove"]], ["shared"])
            payload["selected"]["typst"] = str(owned)
            selection.write_text(json.dumps(payload))
            plan = maintenance.plan_package_uninstall(
                self.app, "typst", switch="shared",
                installation=maintenance.package_installation(shared))
            self.assertEqual(plan["errors"], [])
            self.assertEqual(plan["blockers"], [])
            self.assertEqual(plan["install_signature"]["paths"]["typst"], str(external))
            with maintenance.locked(self.app):
                maintenance.apply_package_uninstall(self.app, plan)
            self.assertTrue(external.exists() and alias.exists())
            self.assertFalse(os.path.lexists(owned))
            self.assertEqual(renorm_config.load(self.app, self.catalog)["features"], config["features"])

    def test_removing_inactive_mason_keeps_config_and_nonpreferred_external_path(self):
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["retain"] = ["taplo"]
        renorm_config.save(self.app, config)
        preferred = fake_tool(self.base / "first/taplo", version="taplo 0.10.0")
        active = fake_tool(self.base / "active/taplo", version="taplo 0.9.3")
        runtime = self.selection({"taplo": str(active)}, policy=config["dependencies"])
        (runtime / "mason-selected.txt").write_text("")
        package, _ = self.receipt("taplo")
        executable = fake_tool(package / "taplo", version="taplo 0.9.2")
        link = runtime / "mason/bin/taplo"
        link.parent.mkdir()
        link.symlink_to(executable)
        self.deps().sync_mason_records(["taplo"], before={})
        dependencies = renorm_deps.Dependencies

        def fixture(app):
            deps = dependencies(app)
            deps.names = []
            deps.libraries = {}
            deps.base_path = [preferred.parent, active.parent]
            return deps

        with patch.object(renorm_deps, "Dependencies", side_effect=fixture):
            with maintenance.locked(self.app):
                plan = maintenance.plan_package_uninstall(self.app, "taplo", installation={
                    "source": "private", "backend": "Mason", "installation": str(package)})
                self.assertEqual(plan["errors"], [])
                self.assertEqual(plan["blockers"], [])
                self.assertEqual(plan["install_signature"]["paths"]["taplo"], str(active))
                self.assertEqual(plan["affected"], {"features": [], "components": []})
                maintenance.apply_package_uninstall(self.app, plan)
        self.assertEqual(renorm_config.load(self.app, self.catalog), config)
        self.assertEqual(self.deps().saved()["selected"]["taplo"], str(active))
        self.assertFalse(package.exists())
        self.assertTrue(preferred.exists() and active.exists())

    def test_display_inventory_reuses_observations_and_reads_changes_next_time(self):
        config = self.save_config("document_preview")
        private = fake_tool(self.runtime() / "tools/typst/typst")
        self.selection({"typst": "tools/typst/typst"})
        _, receipt = self.receipt("ruff")
        deps = self.deps()
        deps.sync_mason_records(["ruff"], before={})
        with patch.object(deps, "unpack", side_effect=lambda name, folder: fake_tool(folder / name)):
            shared = deps.publish("typst")

        with patch.object(renorm_deps.Dependencies, "public_path",
                          return_value=[self.app.ENTRY.parent]), \
                patch.object(renorm_deps.Dependencies, "apt_available",
                             return_value=False), \
                patch.object(renorm_deps, "probe", wraps=renorm_deps.probe) as probe, \
                patch.object(renorm_deps, "path_size", wraps=renorm_deps.path_size) as size:
            observed = maintenance.inventory(self.app, config, config, observe=True)
            commands = [call.args[0] for call in probe.call_args_list]
            for path in (private, shared):
                self.assertEqual(commands.count([path, "--version"]), 1)
                self.assertEqual(commands.count([path, "compile", "--help"]), 1)
            self.assertEqual([call.args[0] for call in size.call_args_list].count(private.parent), 1)
            self.assertEqual(observed, maintenance.inventory(self.app, config, config))
            self.assertEqual(observed["by_name"]["ruff"]["ownership"], "renormterm")

            receipt.write_text(json.dumps({"source": {"id": "pkg:github/example/ruff@9.0"}}))
            fake_tool(shared.resolve(), version="typst 0.16.0")
            private.unlink()
            self.selection({"typst": str(shared)})
            updated = maintenance.inventory(self.app, config, config, observe=True)["by_name"]
            self.assertEqual(updated["typst"]["version"], "typst 0.16.0")
            self.assertEqual(updated["typst"]["actual_provider"], "shared")
            self.assertEqual(updated["typst"]["ownership"], "unknown")
            self.assertFalse(updated["typst"]["damaged"])
            self.assertEqual(updated["ruff"]["ownership"], "user")
            self.assertEqual(updated["ruff"]["version"], "9.0")

            self.selection({"typst": "tools/typst/typst"})
            broken = maintenance.inventory(self.app, config, config, observe=True)["by_name"]
            self.assertTrue(broken["typst"]["damaged"])
            fake_tool(private, version="typst 0.17.0")
            fixed = maintenance.inventory(self.app, config, config, observe=True)["by_name"]
            self.assertFalse(fixed["typst"]["damaged"])
            self.assertEqual(fixed["typst"]["version"], "typst 0.17.0")

    def test_inventory_deduplicates_packages_and_exposes_relations(self):
        config = self.save_config("document_preview")
        config["features"]["typst_preview"] = True
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        private = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        shared = fake_tool(self.app.ENTRY.parent / "typst")
        self.selection({"typst": "tools/typst/typst"})
        package, _ = self.receipt("ruff")
        manual, _ = self.receipt("marksman", "2026-02-08")
        unknown = self.app.RUNTIME_DATA / "mason/packages/mystery"
        unknown.mkdir(parents=True)
        for directory, executable in ((package, "ruff"), (manual, "marksman"),
                                      (unknown, "mystery")):
            path = directory / executable
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
        deps = self.deps()
        meta = deps.mason_receipts()["ruff"]
        deps.records["mason"] = {"ruff": {key: meta[key] for key in
                                          ("source", "version", "receipt_sha256")}}
        deps.store()

        # Keep host-installed tools out of this fixture so "missing" reflects
        # the isolated runtime rather than the developer machine's PATH.
        with patch.dict(os.environ, {"PATH": str(self.base / "empty-bin")}):
            report = maintenance.inventory(self.app)
        names = [item["name"] for item in report["packages"]]
        self.assertEqual(len(names), len(set(names)))
        typst = report["by_name"]["typst"]
        self.assertEqual(typst["category"], "language-tools")
        self.assertEqual(typst["source"], "private")
        self.assertEqual({item["source"] for item in typst["candidates"]},
                         {"private", "shared"})
        self.assertTrue(typst["applied_required"])
        self.assertIn("Extended Document Preview", typst["used_by"])
        self.assertTrue(typst["needs_update"])
        self.assertEqual(typst["refresh_reason"], "Missing pin: redeploy")
        self.assertEqual(typst["refresh_label"], "Redeploy")
        self.assertEqual(typst["status_label"], "Refresh needed")

        taplo = report["by_name"]["taplo"]
        self.assertEqual(taplo["category"], "language-tools")
        self.assertIn("TOML LSP", taplo["used_by"])
        self.assertIn("TOML FORMATTER", taplo["used_by"])
        self.assertIn("node", report["by_name"])
        self.assertIn("pyright", report["by_name"]["node"]["dependents"])

        self.assertTrue(report["by_name"]["termpdf"]["missing"])
        self.assertTrue(report["by_name"]["tinymist"]["missing"])
        self.assertEqual(report["by_name"]["ruff"]["status"], "unused")
        self.assertTrue(report["by_name"]["ruff"]["retained_manual"] is False)
        self.assertTrue(report["by_name"]["marksman"]["retained_manual"])
        self.assertEqual(report["by_name"]["mystery"]["ownership"], "unknown")
        self.assertTrue(report["by_name"]["mystery"]["retained_manual"])
        self.assertTrue(report["by_name"]["mystery"]["unverified"])
        self.assertTrue(report["by_name"]["mystery"]["evidence"])
        self.assertFalse(report["by_name"]["mystery"]["installed"])
        self.assertTrue(private.is_file() and shared.is_file()
                        and package.is_dir() and manual.is_dir())

    def test_inventory_separates_applied_and_staged_requirements(self):
        base = self.save_config("pdf_preview")
        staged = json.loads(json.dumps(base))
        staged["languages"]["latex"] = {"lsp": True, "formatter": True, "linter": True}
        staged["features"]["pdf_preview"] = False
        staged["preset"] = "custom"
        report = maintenance.inventory(self.app, staged, base_config=base)
        texlab = report["by_name"]["texlab"]
        self.assertFalse(texlab["applied_required"])
        self.assertTrue(texlab["staged_required"])
        self.assertTrue(texlab["missing"])
        self.assertIn("LaTeX LSP (staged)", texlab["used_by"])
        termpdf = report["by_name"]["termpdf"]
        self.assertTrue(termpdf["applied_required"])
        self.assertFalse(termpdf["staged_required"])

    def test_status_and_inventory_use_the_dependency_policy_resolution(self):
        config = self.save_config()
        config["languages"]["python"]["lsp"] = True
        config["dependencies"]["default"] = "private"
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        deps = renorm_deps.Dependencies(self.app)
        resolution = deps.policy_resolution(config, "node")
        self.assertEqual(resolution["configured"], "private")
        self.assertEqual(resolution["effective"], "auto")
        self.assertFalse(resolution["explicit"])
        report = maintenance.status(self.app)
        node = next(item for item in report["tools"] if item["name"] == "node")
        self.assertEqual(node["policy"], resolution["effective"])
        inventory = maintenance.inventory(self.app)
        self.assertEqual(inventory["by_name"]["node"]["policy"]["effective"],
                         resolution["effective"])

    def test_system_shared_tool_satisfies_shared_policy(self):
        self.save_config()
        shared = fake_tool(self.app.ENTRY.parent / "git", version="git version 2.53.0")
        self.selection({"git": str(shared)})
        record = maintenance.inventory(self.app)["by_name"]["git"]
        self.assertEqual(record["source"], "system")
        self.assertTrue(record["installed"])
        self.assertTrue(record["policy_satisfied"], record)
        self.assertFalse(record["policy_pending"])

    def test_inventory_omits_tools_unsupported_on_the_current_platform(self):
        config = self.save_config("image_preview")
        with patch.object(self.app.host, "DARWIN", True), \
                patch.object(self.app.host, "LINUX", False), \
                patch.object(renorm_deps.host, "DARWIN", True), \
                patch.object(renorm_deps.host, "LINUX", False):
            report = maintenance.inventory(self.app, config)
        self.assertNotIn("timg", report["by_name"])
        self.assertNotIn("gio", report["by_name"])
        self.assertNotIn("systemctl", report["by_name"])
        self.assertNotIn("timg", report["staged_required"])
        self.assertNotIn("gio", report["staged_required"])

    def test_inventory_actual_provider_is_independent_of_staged_policy(self):
        config = self.save_config()
        config["languages"]["python"]["lsp"] = True
        config["dependencies"] = {"default": "private",
                                  "overrides": {"pyright": "private"}}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        runtime = self.runtime()
        package = runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        for name, version in (("pyright", "pyright 1.1.414"),
                              ("pyright-langserver", "pyright 1.1.414")):
            path = package / name
            path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{version}'\n")
            path.chmod(0o755)
        (runtime / "mason/bin").mkdir(parents=True)
        (runtime / "mason/bin/pyright-langserver").symlink_to(
            "../packages/pyright/pyright-langserver")
        (runtime / "mason-selected.txt").write_text("pyright\n")
        shared = fake_tool(self.app.ENTRY.parent / "pyright-langserver",
                           version="pyright 9.9.9")
        deps = self.deps()
        deps.sync_mason_records(["pyright"], before={})
        staged = json.loads(json.dumps(config))
        staged["dependencies"]["overrides"]["pyright"] = "shared"

        report = maintenance.inventory(self.app, staged, config)
        record = report["by_name"]["pyright"]
        self.assertEqual(record["source"], "private")
        self.assertEqual(record["version"], "1.1.414")
        self.assertEqual(record["ownership"], "renormterm")
        self.assertEqual(record["actual_provider"], "private")
        self.assertTrue(record["provider_active"])
        self.assertEqual(record["planned_provider"], "shared")
        self.assertFalse(record["policy_satisfied"])
        self.assertTrue(record["policy_pending"])
        candidates = {item["source"]: item for item in record["candidates"]}
        self.assertEqual(candidates["private"]["version"], "1.1.414")
        self.assertEqual(candidates["private"]["ownership"], "renormterm")
        self.assertTrue(candidates["private"]["active"])
        self.assertEqual(candidates["shared"]["version"], "pyright 9.9.9")
        self.assertEqual(candidates["shared"]["ownership"], "user")
        self.assertFalse(candidates["shared"]["active"])
        self.assertTrue(shared.is_file())
        providers, blockers = maintenance.package_provider_plan(self.app, staged)
        self.assertFalse(blockers)
        self.assertEqual(providers.get("pyright"), "shared")

    def test_damaged_installations_are_not_hidden_by_unused_or_missing(self):
        runtime = self.runtime()
        (runtime / "tools/pandoc").mkdir(parents=True)
        termpdf = runtime / "tools/termpdf/termpdf"
        termpdf.parent.mkdir(parents=True)
        termpdf.write_text("#!/bin/sh\nexit 0\n")
        termpdf.chmod(0o644)
        (runtime / "tools/typst").mkdir(parents=True)
        (runtime / "tools/typst/typst").symlink_to("missing")
        ruff = runtime / "mason/packages/ruff"
        ruff.mkdir(parents=True)
        (ruff / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/ruff@0.17.6"}}))
        mystery = runtime / "mason/packages/mystery"
        mystery.mkdir(parents=True)
        executable = mystery / "mystery"
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)

        report = maintenance.inventory(self.app)
        self.assertEqual(report["by_name"]["pandoc"]["status"], "damaged")
        self.assertEqual(report["by_name"]["termpdf"]["status"], "damaged")
        self.assertEqual(report["by_name"]["typst"]["status"], "damaged")
        self.assertEqual(report["by_name"]["ruff"]["status"], "damaged")
        self.assertTrue(report["by_name"]["pandoc"]["needs_attention"])
        mystery_record = report["by_name"]["mystery"]
        self.assertFalse(mystery_record["installed"])
        self.assertTrue(mystery_record["unverified"])
        self.assertFalse(mystery_record["damaged"])
        self.assertEqual(mystery_record["ownership"], "unknown")
        self.assertEqual(mystery_record["status_label"], "Manual / unverified")

    def test_inventory_keeps_observed_tools_after_staged_component_removal(self):
        config = self.save_config("pdf_preview")
        config["features"]["document_preview"] = True
        config["languages"]["python"]["lsp"] = True
        config["dependencies"] = {"default": "shared", "overrides": {}}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        shared = fake_tool(self.app.ENTRY.parent / "typst", version="typst 0.15.1")
        private = self.app.RUNTIME_DATA / "tools/termpdf/termpdf"
        private.parent.mkdir(parents=True)
        private.write_text("#!/bin/sh\n"
                           "case \"$1\" in\n"
                           "  --version) printf '%s\\n' 'termpdf 0.5.0' ;;\n"
                           "  --help) printf '%s\\n' '--watch --force-kitty' ;;\n"
                           "esac\n")
        private.chmod(0o755)
        self.selection({"typst": str(shared), "termpdf": "tools/termpdf/termpdf"})
        runtime = self.runtime()
        package = runtime / "mason/packages/pyright"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        for name in ("pyright", "pyright-langserver"):
            path = package / name
            path.write_text("#!/bin/sh\nprintf '%s\\n' 'pyright 1.1.414'\n")
            path.chmod(0o755)
        (runtime / "mason/bin").mkdir(parents=True)
        (runtime / "mason/bin/pyright-langserver").symlink_to(
            "../packages/pyright/pyright-langserver")
        (runtime / "mason-selected.txt").write_text("pyright\n")
        staged = json.loads(json.dumps(config))
        staged["features"] = {name: False for name in staged["features"]}
        staged["languages"]["python"] = {"lsp": False, "formatter": False, "linter": False}
        staged["preset"] = "custom"

        report = maintenance.inventory(self.app, staged, config)
        for name, source in (("typst", "shared"), ("termpdf", "private"),
                             ("pyright", "private")):
            record = report["by_name"][name]
            self.assertFalse(record["staged_required"])
            self.assertTrue(record["installed"], name)
            self.assertFalse(record["missing"], name)
            self.assertTrue(record["unused"], name)
            self.assertEqual(record["status"], "unused", name)
            self.assertEqual(record["source"], source, name)
        self.assertTrue(shared.is_file() and private.is_file())

    def test_candidate_paths_only_merge_for_the_same_installation(self):
        runtime = self.runtime()
        executable = fake_tool(runtime / "mason/packages/taplo/taplo")
        link = runtime / "mason/bin/taplo"
        link.parent.mkdir()
        link.symlink_to(executable)
        self.assertTrue(maintenance._same_install(executable, link))
        self.assertEqual(maintenance._installation_path(runtime, "taplo", "Mason", link),
                         str(executable.parent))
        self.assertFalse(maintenance._same_install(
            self.base / "shared/a/taplo", self.base / "shared/b/taplo"))

    def test_activity_blockers_show_project_paths(self):
        current = "renormterm-current"
        other = "renormterm-other"
        unresolved = "renormterm-unresolved"
        self.manager.origin = lambda: current
        self.manager.zellij_sessions = lambda **options: {
            current: True, other: True, unresolved: True}
        self.manager.socket.parent.mkdir(parents=True)
        self.manager.store.mkdir(parents=True)
        current_path = self.app.HOME / "Data/project"
        other_path = self.base / "other-project"
        current_path.mkdir(parents=True)
        other_path.mkdir(parents=True)
        (self.manager.store / "index.json").write_text(json.dumps({
            "version": 2,
            "workspaces": {current: {"path": str(current_path)},
                           other: {"path": str(other_path)}},
            "terminals": {}}))
        report = maintenance.activity(self.app)
        self.assertIn(current, report["sessions"])
        self.assertIn(other, report["sessions"])
        message = maintenance._activity_message(report)
        self.assertIn("~/Data/project (Current)", message)
        self.assertIn(str(other_path), message)
        self.assertIn(unresolved, message)


    def test_prune_plan_only_selects_owned_private_and_managed_mason(self):
        self.runtime()
        fake_tool(self.app.RUNTIME_DATA / "tools/pandoc/pandoc")
        package, _ = self.receipt("ruff")
        manual, _ = self.receipt("marksman", "2026-02-08")
        deps = self.deps()
        meta = deps.mason_receipts()["ruff"]
        deps.records["mason"] = {"ruff": {key: meta[key] for key in
                                          ("source", "version", "receipt_sha256")}}
        deps.store()
        private, managed, manual_names = maintenance.prune_plan(deps, set(), set())
        self.assertEqual(private, ["pandoc"])
        self.assertEqual(managed, ["ruff"])
        self.assertEqual(manual_names, ["marksman"])

    def test_private_to_shared_migration_verifies_then_switches_and_removes_private_copy(self):
        self.save_config("document_preview")
        self.selection({"typst": "tools/typst/typst"})
        fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        shared = fake_tool(self.app.ENTRY.parent / "typst")
        path = f"{self.app.ENTRY.parent}:/usr/bin:/bin"
        with patch.dict(os.environ, {"PATH": path}), \
                patch.object(renorm_deps.Dependencies, "verify", lambda *args, **kwargs: None):
            plan = maintenance.plan_migration(self.app, {"typst": "shared"})
            self.assertEqual(plan["errors"], [])
            self.assertEqual(plan["items"][0]["shared"], str(shared))
            maintenance.apply_migration(self.app, plan)
        config = renorm_config.load(self.app, self.catalog)
        self.assertEqual(config["dependencies"]["overrides"]["typst"], "shared")
        self.assertFalse((self.app.RUNTIME_DATA / "tools/typst").exists())
        saved = self.deps().saved()
        self.assertEqual(saved["selected"]["typst"], str(shared))
        self.assertNotIn("typst", saved.get("releases", {}))

    def test_shared_to_private_migration_installs_and_keeps_user_shared_copy(self):
        self.save_config("document_preview")
        shared = fake_tool(self.app.ENTRY.parent / "typst")
        self.selection({"typst": str(shared)},
                       {"default": "shared", "overrides": {"typst": "shared"}})
        plan = maintenance.plan_migration(self.app, {"typst": "private"})
        self.assertEqual(plan["errors"], [])
        self.assertTrue(plan["items"][0]["install_private"])

        def unpack(deps, name, target, archive=None):
            target.mkdir()
            path = target / name
            fake_tool(path)
            return path

        with patch.object(renorm_deps.Dependencies, "verify", lambda *args, **kwargs: None), \
                patch.object(renorm_deps.Dependencies, "unpack", unpack):
            maintenance.apply_migration(self.app, plan)
        config = renorm_config.load(self.app, self.catalog)
        self.assertEqual(config["dependencies"]["overrides"]["typst"], "private")
        self.assertTrue((self.app.RUNTIME_DATA / "tools/typst/typst").is_file())
        self.assertTrue(shared.is_file())
        self.assertEqual(self.deps().saved()["selected"]["typst"],
                         "tools/typst/typst")

    def test_failed_config_commit_restores_the_previous_runtime(self):
        self.save_config("document_preview")
        self.selection({"typst": "tools/typst/typst"})
        fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        fake_tool(self.app.ENTRY.parent / "typst")
        plan = maintenance.plan_migration(self.app, {"typst": "shared"})
        with patch.object(renorm_deps.Dependencies, "verify", lambda *args, **kwargs: None), \
                patch.object(renorm_config, "save", side_effect=OSError("commit failed")):
            with self.assertRaisesRegex(OSError, "commit failed"):
                maintenance.apply_migration(self.app, plan)
        self.assertTrue((self.app.RUNTIME_DATA / "tools/typst/typst").is_file())
        config = renorm_config.load(self.app, self.catalog)
        self.assertEqual(config["dependencies"]["overrides"].get("typst"), None)

    def test_clean_removes_owned_unused_items_and_preserves_manual_mason(self):
        self.save_config()
        self.selection({})
        fake_tool(self.app.RUNTIME_DATA / "tools/pandoc/pandoc")
        fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        package, _ = self.receipt("ruff")
        manual, _ = self.receipt("marksman", "2026-02-08")
        deps = self.deps()
        meta = deps.mason_receipts()["ruff"]
        deps.records["mason"] = {"ruff": {key: meta[key] for key in
                                          ("source", "version", "receipt_sha256")}}
        deps.store()
        before = sorted(str(path.relative_to(self.base)) for path in self.base.rglob("*"))
        plan = maintenance.clean(self.app, True)
        after = sorted(str(path.relative_to(self.base)) for path in self.base.rglob("*"))
        self.assertEqual(before, after)
        names = {item["name"] for item in plan["items"]}
        self.assertTrue({"pandoc", "typst", "ruff"} <= names)
        maintenance.apply_clean(self.app, plan)
        self.assertFalse((self.app.RUNTIME_DATA / "tools/pandoc").exists())
        self.assertFalse((self.app.RUNTIME_DATA / "tools/typst").exists())
        self.assertFalse(package.exists())
        self.assertTrue(manual.is_dir())
        self.assertNotIn("ruff", self.deps().records.get("mason", {}))
        self.assertFalse((self.app.STATE / "clean-journal.json").exists())

    def test_running_workspace_blocks_private_cleanup(self):
        self.save_config()
        self.selection({})
        fake_tool(self.app.RUNTIME_DATA / "tools/pandoc/pandoc")
        self.manager.socket.parent.mkdir(parents=True)
        with patch.object(self.manager, "zellij_sessions",
                          return_value={"renormterm-active": True}):
            plan = maintenance.plan_clean(self.app)
            maintenance.apply_clean(self.app, plan)
        private = [item for item in plan["items"] if item["category"] == "private"]
        self.assertTrue(private)
        self.assertTrue(all(item["blocked"] for item in private))
        self.assertTrue((self.app.RUNTIME_DATA / "tools/pandoc").exists())

    def mason_clean_fixture(self, name="ruff"):
        package = self.owned_mason(name)
        mason = package.parent.parent
        staging = mason / "staging" / name
        staging.mkdir(parents=True)
        (staging / "download").write_text("pending")
        return mason / "bin" / name, staging, package

    def test_mason_clean_journal_failure_leaves_all_files_and_records(self):
        self.save_config()
        link, staging, package = self.mason_clean_fixture()
        plan = maintenance.plan_clean(self.app)
        with patch.object(self.app.Manager, "write_file", side_effect=OSError("journal write")):
            with self.assertRaisesRegex(OSError, "journal write"):
                maintenance.apply_clean(self.app, plan)
        self.assertEqual(link.resolve(), (package / "ruff").resolve())
        self.assertEqual((staging / "download").read_text(), "pending")
        self.assertTrue(self.deps().mason_owned("ruff"))
        self.assertEqual(self.deps().mason_selection(), ["ruff"])
        self.assertFalse(maintenance._clean_journal(self.app).exists())

    def test_mason_clean_rolls_back_partial_rename_in_reverse_order(self):
        self.save_config()
        link, staging, package = self.mason_clean_fixture()
        rename = Path.rename
        rename_at = os.rename
        operations = []
        restored = []

        def restore_relative(source, destination, **kwargs):
            if "src_dir_fd" in kwargs:
                restored.append((source, destination))
            return rename_at(source, destination, **kwargs)

        def fail_package(path, destination):
            operations.append((path, Path(destination)))
            if path == package:
                raise OSError("package rename")
            return rename(path, destination)

        plan = maintenance.plan_clean(self.app)
        with patch.object(Path, "rename", fail_package), patch.object(os, "rename", restore_relative):
            with self.assertRaisesRegex(OSError, "package rename"):
                maintenance.apply_clean(self.app, plan)
        self.assertEqual([path for path, _ in operations], [link, staging, package])
        self.assertEqual(restored, [(operations[1][1].name, staging.name), (operations[0][1].name, link.name)])
        self.assertEqual(link.resolve(), (package / "ruff").resolve())
        self.assertEqual((staging / "download").read_text(), "pending")
        self.assertTrue(self.deps().mason_owned("ruff"))
        self.assertEqual(self.deps().mason_selection(), ["ruff"])
        self.assertFalse(maintenance._clean_journal(self.app).exists())

    def test_mason_clean_hard_exit_before_package_move_recovers_and_retries(self):
        self.save_config()
        link, staging, package = self.mason_clean_fixture()
        script = """
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, sys.argv[1])
from renorm_manage import Manager
from renorm_maintenance import _quarantine

app = SimpleNamespace(STATE=Path(sys.argv[2]), Manager=Manager)
paths = [Path(value) for value in sys.argv[3:]]
rename = Path.rename

def interrupted(path, target):
    result = rename(path, target)
    if path == paths[1]:
        os._exit(23)
    return result

with patch.object(Path, "rename", interrupted):
    _quarantine(app, paths)
"""

        def interrupt(app, paths):
            result = subprocess.run(
                [sys.executable, "-B", "-c", script, str(ROOT / "bin"), str(app.STATE),
                 *map(str, paths)], check=False, timeout=10)
            self.assertEqual(result.returncode, 23)
            raise InterruptedError("quarantine worker exited")

        plan = maintenance.plan_clean(self.app)
        with patch.object(maintenance, "_quarantine", interrupt):
            with self.assertRaisesRegex(InterruptedError, "worker exited"):
                maintenance.apply_clean(self.app, plan)
        journal = maintenance._clean_journal(self.app)
        record = json.loads(journal.read_text())
        self.assertEqual(record["phase"], "staging")
        entries = record["entries"]
        self.assertEqual([Path(entry["path"]) for entry in entries], [link, staging, package])
        self.assertFalse(link.is_symlink())
        self.assertFalse(staging.exists())
        self.assertTrue(package.is_dir())
        self.assertTrue(self.deps().mason_owned("ruff"))
        self.assertEqual(self.deps().mason_selection(), ["ruff"])
        maintenance.clean(self.app, False)
        self.assertTrue(all(not os.path.lexists(entry["quarantine"]) for entry in entries))
        self.assertFalse(journal.exists())
        self.assertFalse(package.exists())
        self.assertFalse(self.deps().mason_record("ruff"))
        self.assertEqual(self.deps().mason_selection(), [])
        self.assertEqual(maintenance.clean(self.app, False)["items"], [])

    def test_mason_clean_rejects_symlinked_parents_in_both_entry_points(self):
        self.save_config()
        link, staging, package = self.mason_clean_fixture()
        general = maintenance.plan_clean(self.app)
        explicit = maintenance.plan_mason_removal(self.app, ["ruff"])
        for parent in (self.app.DATA, self.app.RUNTIME_DATA, package.parent.parent,
                       package.parent, link.parent, staging.parent):
            with self.subTest(parent=parent):
                outside = self.base / "outside"
                parent.rename(outside)
                parent.symlink_to(outside, target_is_directory=True)
                try:
                    for apply, plan in ((maintenance.apply_clean, general),
                                        (maintenance.apply_mason_removal, explicit)):
                        with self.assertRaisesRegex(RuntimeError, "symlink"):
                            apply(self.app, plan)
                        self.assertTrue(package.is_dir())
                        self.assertTrue(link.is_symlink())
                        self.assertEqual((staging / "download").read_text(), "pending")
                        self.assertFalse(maintenance._clean_journal(self.app).exists())
                finally:
                    parent.unlink()
                    outside.rename(parent)
        self.assertTrue(self.deps().mason_owned("ruff"))
        self.assertEqual(self.deps().mason_selection(), ["ruff"])

    def test_mason_clean_preflights_all_packages_before_quarantine(self):
        self.save_config()
        first = self.mason_clean_fixture("marksman")
        second = self.mason_clean_fixture("ruff")
        self.deps().sync_mason_records(["marksman", "ruff"])
        plan = maintenance.plan_clean(self.app)
        names = [item["name"] for item in plan["items"] if item["category"] == "mason"]
        self.assertEqual(names, ["marksman", "ruff"])
        outside = self.base / "outside"
        outside.write_text("keep")
        plan["items"][-1]["path"] = str(outside)
        with self.assertRaisesRegex(RuntimeError, "Unexpected Mason package path"):
            maintenance.apply_clean(self.app, plan)
        self.assertTrue(all(os.path.lexists(path) for path in (*first, *second)))
        self.assertEqual(outside.read_text(), "keep")
        self.assertFalse(maintenance._clean_journal(self.app).exists())

        package = second[2]
        external_package = self.base / "external-package"
        package.rename(external_package)
        package.symlink_to(external_package, target_is_directory=True)
        explicit = maintenance.plan_mason_removal(self.app, names)
        with self.assertRaisesRegex(RuntimeError, "Unsafe Mason package path"):
            maintenance.apply_mason_removal(self.app, explicit)
        self.assertTrue(all(os.path.lexists(path) for path in (*first, *second)))
        self.assertTrue((external_package / "mason-receipt.json").is_file())
        self.assertFalse(maintenance._clean_journal(self.app).exists())

    def test_mason_clean_preserves_leaf_symlink_rules_and_unrelated_files(self):
        self.save_config()
        link, staging, package = self.mason_clean_fixture()
        external = self.base / "external"
        external.mkdir()
        sentinel = external / "keep"
        sentinel.write_text("keep")
        unrelated = link.with_name("unrelated")
        unrelated.symlink_to(sentinel)
        shutil.rmtree(staging)
        staging.symlink_to(external, target_is_directory=True)
        manual, _ = self.receipt("marksman")
        unknown = package.with_name("unknown-tool")
        unknown.mkdir()
        redirected = package.with_name("redirected")
        redirected.symlink_to(external, target_is_directory=True)
        maintenance.clean(self.app, False)
        self.assertFalse(package.exists())
        self.assertFalse(link.is_symlink())
        self.assertFalse(staging.is_symlink())
        self.assertTrue(manual.is_dir() and unknown.is_dir() and redirected.is_symlink())
        self.assertFalse(self.deps().mason_record("ruff"))
        self.assertEqual(self.deps().mason_selection(), [])

        staging = staging.with_name("unknown-tool")
        staging.symlink_to(external, target_is_directory=True)
        plan = maintenance.plan_mason_removal(self.app, ["redirected"])
        with self.assertRaisesRegex(RuntimeError, "Unsafe Mason package path"):
            maintenance.apply_mason_removal(self.app, plan)
        plan = maintenance.plan_mason_removal(self.app, ["marksman", "unknown-tool"])
        self.assertEqual({item["ownership"] for item in plan["items"]}, {"user", "unknown"})
        maintenance.apply_mason_removal(self.app, plan)
        self.assertFalse(manual.exists() or unknown.exists())
        self.assertTrue(staging.is_symlink() and redirected.is_symlink())
        self.assertEqual(unrelated.resolve(), sentinel.resolve())
        self.assertEqual(sentinel.read_text(), "keep")

    def test_mason_clean_preserves_required_retained_and_active_packages(self):
        config = self.catalog.default_config()
        config["languages"]["python"]["lsp"] = True
        config["retain"] = ["marksman"]
        renorm_config.save(self.app, config)
        for name in ("pyright", "marksman", "ruff"):
            self.mason_clean_fixture(name)
        self.deps().sync_mason_records(["pyright", "marksman", "ruff"])
        plan = maintenance.plan_clean(self.app)
        self.assertEqual([item["name"] for item in plan["items"]], ["ruff"])
        explicit = maintenance.plan_mason_removal(self.app, ["pyright", "marksman"])
        self.assertEqual(len(explicit["errors"]), 2)
        self.manager.socket.parent.mkdir(parents=True)
        with patch.object(self.manager, "zellij_sessions",
                          return_value={"renormterm-active": True}):
            maintenance.apply_clean(self.app, plan)
        for name in ("pyright", "marksman", "ruff"):
            self.assertTrue(self.deps().mason_owned(name))
            self.assertTrue((self.app.RUNTIME_DATA / "mason/bin" / name).is_symlink())
            self.assertTrue((self.app.RUNTIME_DATA / "mason/staging" / name).is_dir())
        self.assertFalse(maintenance._clean_journal(self.app).exists())

    def test_named_mason_removal_handles_manual_and_managed_packages(self):
        self.save_config()
        self.selection({})
        manual, _ = self.receipt("marksman", "2026-02-08")
        managed, _ = self.receipt("ruff")
        deps = self.deps()
        meta = deps.mason_receipts()["ruff"]
        deps.records["mason"] = {"ruff": {key: meta[key] for key in
                                          ("source", "version", "receipt_sha256")}}
        deps.store()
        plan = maintenance.plan_mason_removal(self.app, ["marksman", "ruff"])
        self.assertEqual(plan["errors"], [])
        ownership = {item["name"]: item["ownership"] for item in plan["items"]}
        self.assertEqual(ownership, {"marksman": "user", "ruff": "renormterm"})
        maintenance.apply_mason_removal(self.app, plan)
        self.assertFalse(manual.exists())
        self.assertFalse(managed.exists())
        self.assertNotIn("ruff", self.deps().records.get("mason", {}))

    def test_named_mason_removal_blocks_enabled_and_running_tools(self):
        config = self.catalog.default_config()
        config["languages"]["python"]["lsp"] = True
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        self.selection({})
        self.receipt("pyright", "1.1.414")
        plan = maintenance.plan_mason_removal(self.app, ["pyright"])
        self.assertTrue(any("enabled feature" in error for error in plan["errors"]))
        self.receipt("marksman", "2026-02-08")
        plan = maintenance.plan_mason_removal(self.app, ["marksman"])
        self.assertEqual(plan["errors"], [])
        self.manager.socket.parent.mkdir(parents=True)
        with patch.object(self.manager, "zellij_sessions",
                          return_value={"renormterm-active": True}):
            with self.assertRaisesRegex(RuntimeError, "Close running RenormTerm work"):
                maintenance.apply_mason_removal(self.app, plan)
        self.assertTrue((self.app.RUNTIME_DATA / "mason/packages/marksman").is_dir())

    def clean_recovery_entry(self, path):
        quarantine = path.with_name(f".renorm-clean-{uuid.uuid4().hex}-{path.name}")
        return {"path": str(path), "quarantine": str(quarantine)}

    def write_clean_journal(self, entries):
        journal = maintenance._clean_journal(self.app)
        journal.write_text(json.dumps(entries))
        return journal

    def test_clean_recovers_an_interrupted_quarantine(self):
        self.save_config()
        entry = self.clean_recovery_entry(self.app.CACHE / "nvim")
        quarantine = Path(entry["quarantine"])
        quarantine.parent.mkdir(parents=True)
        quarantine.mkdir()
        (quarantine / "file").write_text("old")
        journal = self.write_clean_journal([entry])
        maintenance.clean(self.app, True)
        self.assertTrue(quarantine.is_dir())
        maintenance.clean(self.app, False)
        self.assertFalse(quarantine.exists())
        self.assertFalse(journal.exists())

    def test_clean_recovery_preflights_a_parent_replaced_with_a_symlink(self):
        cache = self.clean_recovery_entry(self.app.CACHE / "nvim")
        cached = Path(cache["quarantine"])
        cached.parent.mkdir(parents=True)
        cached.mkdir()
        _, staging, _ = self.mason_clean_fixture()
        entry = self.clean_recovery_entry(staging)
        original_quarantine = Path(entry["quarantine"])
        staging.rename(original_quarantine)
        backup = staging.parent.with_name("previous-staging")
        staging.parent.rename(backup)
        outside = self.base / "external"
        outside.mkdir()
        redirected = outside / original_quarantine.name
        redirected.mkdir()
        (redirected / "keep").write_text("outside")
        staging.parent.symlink_to(outside, target_is_directory=True)
        journal = self.write_clean_journal([cache, entry])
        with self.assertRaisesRegex(RuntimeError, "unsafe or unreadable Clean parent"):
            maintenance._recover_clean(self.app)
        self.assertTrue(cached.is_dir())
        self.assertEqual((redirected / "keep").read_text(), "outside")
        self.assertEqual((backup / original_quarantine.name / "download").read_text(), "pending")
        self.assertEqual(json.loads(journal.read_text()), [cache, entry])

    def test_clean_recovery_rejects_bad_entries_and_does_not_replace_journal(self):
        entry = self.clean_recovery_entry(self.app.STATE / "nvim" / ".1")
        quarantine = Path(entry["quarantine"])
        quarantine.parent.mkdir()
        quarantine.write_text("quarantined log")
        other = self.clean_recovery_entry(self.app.STATE / "nvim" / "log.1")
        for invalid in (
            None, {"quarantine": entry["quarantine"]},
            dict(entry, path=other["path"]),
            dict(entry, quarantine=str(quarantine.parent.parent / quarantine.name)),
            dict(entry, quarantine=str(quarantine.with_name(".renorm-clean-not-a-uuid-.1"))),
            dict(entry, path=str(quarantine.parent / ".." / "nvim" / ".1")),
            dict(entry, quarantine=str(quarantine.parent / ".." / "nvim" / quarantine.name)),
            dict(entry, path="./.1"),
            self.clean_recovery_entry(self.app.STATE / "deployment.json"),
            self.clean_recovery_entry(self.app.RUNTIME_DATA / "tools" / "a" / "b"),
            self.clean_recovery_entry(self.base / "outside"),
        ):
            with self.subTest(invalid=invalid):
                journal = self.write_clean_journal([entry, invalid])
                with self.assertRaisesRegex(RuntimeError, "Could not recover Clean journal"):
                    maintenance._recover_clean(self.app)
                self.assertEqual(quarantine.read_text(), "quarantined log")
                self.assertEqual(json.loads(journal.read_text()), [entry, invalid])

        for data in ("{", "{}", "null"):
            with self.subTest(data=data):
                journal.write_text(data)
                for recover in (maintenance._recover_clean, maintenance.plan_clean):
                    with self.assertRaisesRegex(RuntimeError, "Could not recover Clean journal"):
                        recover(self.app)
                with self.assertRaisesRegex(RuntimeError, "existing Clean journal"):
                    maintenance._quarantine(self.app, [Path(entry["path"])])
                self.assertEqual(journal.read_text(), data)
        journal = self.write_clean_journal([entry])
        open_file = os.open

        def unreadable(path, *args, **kwargs):
            if path == journal.name:
                raise PermissionError("injected journal read error")
            return open_file(path, *args, **kwargs)

        with patch.object(os, "open", unreadable):
            with self.assertRaisesRegex(RuntimeError, "injected journal read error"):
                maintenance._recover_clean(self.app)
        self.assertEqual(json.loads(journal.read_text()), [entry])
        self.assertEqual(quarantine.read_text(), "quarantined log")
        journal.unlink()
        journal.symlink_to(quarantine)
        with self.assertRaisesRegex(RuntimeError, "Could not recover Clean journal"):
            maintenance._recover_clean(self.app)
        self.assertTrue(journal.is_symlink())
        self.assertEqual(quarantine.read_text(), "quarantined log")

    def test_clean_recovery_refuses_directories_in_file_only_scope(self):
        self.save_config()
        entry = self.clean_recovery_entry(self.app.CONFIG / "notes.txt")
        quarantine = Path(entry["quarantine"])
        quarantine.mkdir()
        (quarantine / "keep").write_text("keep")
        journal = self.write_clean_journal([entry])
        with self.assertRaisesRegex(RuntimeError, "unexpected quarantine directory"):
            maintenance._recover_clean(self.app)
        self.assertTrue(journal.is_file())
        self.assertEqual((quarantine / "keep").read_text(), "keep")

    def test_clean_recovery_accepts_general_clean_runtime_cache_and_logs(self):
        directories = (
            self.app.DATA / ".candidate-test",
            self.app.RUNTIME_DATA / "lazy" / "unused-plugin",
            self.app.RUNTIME_DATA / "tools" / "pandoc",
            self.app.CACHE / "preview" / "1234",
            self.app.CACHE / "workspaces" / f"{self.app.APP}-test" / "preview" / "5678",
        )
        log = self.app.STATE / "nvim" / "log.1"
        command = self.app.RUNTIME_DATA / "commands" / "pandoc"
        entries = [self.clean_recovery_entry(path) for path in (*directories, log, command)]
        for entry in entries:
            path, quarantine = Path(entry["path"]), Path(entry["quarantine"])
            quarantine.parent.mkdir(parents=True, exist_ok=True)
            if path in directories:
                quarantine.mkdir()
            else:
                quarantine.write_text("quarantined file")
        journal = self.write_clean_journal(entries)
        maintenance._recover_clean(self.app)
        self.assertFalse(journal.exists())
        self.assertTrue(all(not os.path.lexists(entry["quarantine"]) for entry in entries))

    def test_clean_recovery_accepts_deployment_targets_and_unlinks_leaf_symlinks(self):
        self.save_config()
        config = self.app.CONFIG / "local" / "notes.txt"
        config.parent.mkdir()
        config.write_text("config")
        data, cache, state = self.app.DATA, self.app.CACHE, self.app.STATE
        socket = Path(self.app.zellij_env(False)["ZELLIJ_SOCKET_DIR"])
        for directory in (data, cache, state / "nvim", state / "managed", socket):
            directory.mkdir(parents=True)
        (state / "dependencies.json").write_text("{}")
        items = maintenance._category_paths(
            self.app, {"runtime", "cache", "state", "recovery", "ownership", "config"})
        originals = [Path(item["path"]) for item in items]
        self.assertTrue({config, data, cache, state / "nvim", state / "managed",
                         state / "dependencies.json", socket} <= set(originals))
        outside = self.base / "external"
        outside.mkdir()
        (outside / "keep").write_text("keep")
        entries = [self.clean_recovery_entry(original) for original in originals]
        for entry in entries:
            original = Path(entry["path"])
            original.rename(entry["quarantine"])
        for original in (self.app.RUNTIME_DATA / "mason/bin" / "ruff",
                         self.app.RUNTIME_DATA / "mason/staging" / "ruff"):
            original.parent.mkdir(parents=True)
            entry = self.clean_recovery_entry(original)
            Path(entry["quarantine"]).symlink_to(outside, target_is_directory=True)
            entries.append(entry)
        journal = self.write_clean_journal(entries)
        maintenance._recover_clean(self.app)
        maintenance._recover_clean(self.app)
        self.assertFalse(journal.exists())
        self.assertTrue(all(not os.path.lexists(entry["quarantine"]) for entry in entries))
        self.assertEqual((outside / "keep").read_text(), "keep")

    def test_clean_recovery_keeps_journal_until_all_deletions_succeed(self):
        originals = [self.app.CACHE / name for name in ("nvim", "npm", "zellij-runtime")]
        entries = [self.clean_recovery_entry(path) for path in originals]
        first, second, missing = (Path(entry["quarantine"]) for entry in entries)
        first.mkdir(parents=True)
        second.mkdir()
        journal = self.write_clean_journal(entries)
        rmtree = shutil.rmtree

        def fail_second(path, **kwargs):
            if path == second.name:
                raise PermissionError("injected recovery failure")
            return rmtree(path, **kwargs)

        with patch.object(shutil, "rmtree", fail_second):
            with self.assertRaisesRegex(RuntimeError, "injected recovery failure"):
                maintenance._recover_clean(self.app)
        self.assertFalse(first.exists())
        self.assertTrue(second.is_dir())
        self.assertFalse(missing.exists())
        self.assertEqual(json.loads(journal.read_text()), entries)
        maintenance._recover_clean(self.app)
        maintenance._recover_clean(self.app)
        self.assertFalse(second.exists())
        self.assertFalse(journal.exists())

    def test_default_uninstall_keeps_recovery_configuration_and_ownership(self):
        self.save_config()
        self.selection({"nvim": "/usr/bin/nvim"})
        runtime = self.app.RUNTIME_DATA
        (runtime / "marker").write_text("runtime")
        (self.app.CACHE / "preview").mkdir(parents=True)
        (self.app.STATE / "nvim").mkdir()
        (self.app.STATE / "managed").mkdir()
        (self.app.STATE / "managed/index.json").write_text(json.dumps({
            "version": 2, "workspaces": {}, "terminals": {}}))
        (self.app.STATE / "dependencies.json").write_text("{}")
        config_file = renorm_config.config_path(self.app)
        self.assertTrue(config_file.is_file())
        link = self.app.CONFIG / "nvim"
        target = self.base / "checkout/nvim"
        target.mkdir(parents=True)
        link.symlink_to(target)
        self.app.paths = lambda: {self.app.ENTRY: self.base / "checkout/bin/renorm",
                                  link: target}
        bashrc = self.app.HOME / ".bashrc"
        bashrc.parent.mkdir(parents=True)
        bashrc.write_bytes(b"export KEEP_ME=1\n" + self.app.HOOK)
        self.app.MANIFEST.write_text(json.dumps({"root": str(ROOT), "links": {
            str(self.app.ENTRY): str(self.base / "checkout/bin/renorm"),
            str(link): str(target)}, "bash_hook": {"path": str(bashrc.resolve())}}))

        plan = maintenance.uninstall(self.app, True)
        self.assertIn("recovery", plan["retained"])
        self.assertIn("config", plan["retained"])
        self.assertIn("ownership", plan["retained"])
        maintenance.apply_uninstall(self.app, plan)
        self.assertFalse(runtime.exists())
        self.assertFalse(self.app.CACHE.exists())
        self.assertFalse((self.app.STATE / "nvim").exists())
        self.assertTrue((self.app.STATE / "managed/index.json").is_file())
        self.assertTrue((self.app.STATE / "dependencies.json").is_file())
        self.assertTrue(config_file.is_file())
        self.assertFalse(self.app.MANIFEST.exists())
        self.assertFalse(link.is_symlink())
        self.assertEqual(bashrc.read_bytes(), b"export KEEP_ME=1\n")

    def test_uninstall_keeps_shared_release_independent_of_the_runtime(self):
        self.save_config()
        self.selection({})
        deps = self.deps()

        def unpack(instance, name, target, archive=None):
            target.mkdir()
            return fake_tool(target / name)

        with patch.object(renorm_deps.Dependencies, "unpack", unpack):
            link = deps.publish("typst")
        self.app.MANIFEST.write_text(json.dumps({"root": str(ROOT), "links": {}}))
        plan = maintenance.plan_uninstall(self.app)
        maintenance.apply_uninstall(self.app, plan)
        self.assertFalse(self.app.RUNTIME_DATA.exists())
        self.assertTrue(link.is_symlink())
        self.assertTrue(link.resolve().is_file())
        self.assertIn("typst", subprocess.check_output([str(link)], text=True))

    def test_shared_bundle_cleanup_is_retryable_after_partial_deletion(self):
        self.save_config()
        self.selection({})
        deps = self.deps()

        def unpack(instance, name, target, archive=None):
            target.mkdir()
            return fake_tool(target / name)

        with patch.object(renorm_deps.Dependencies, "unpack", unpack):
            link = deps.publish("typst")
        directory = deps.shared_destination("typst")
        (directory / "typst").unlink()
        deps.remove_shared_bundle("typst")
        self.assertFalse(directory.exists())
        self.assertFalse(link.is_symlink())
        self.assertNotIn("typst", deps.records.get("files", {}))

    def test_uninstall_requires_explicit_manual_mason_confirmation(self):
        self.save_config()
        self.selection({})
        self.receipt("marksman", "2026-02-08")
        self.app.MANIFEST.write_text(json.dumps({"root": str(ROOT), "links": {}}))
        plan = maintenance.plan_uninstall(self.app)
        self.assertTrue(any("manual Mason" in message or "Manual Mason" in message
                            for message in plan["blockers"]))
        with self.assertRaisesRegex(RuntimeError, "Manual Mason"):
            maintenance.apply_uninstall(self.app, plan)
        plan = maintenance.plan_uninstall(self.app, remove={"manual-mason"})
        self.assertFalse(any("Manual Mason" in message for message in plan["blockers"]))
        maintenance.apply_uninstall(self.app, plan)
        self.assertFalse(self.app.RUNTIME_DATA.exists())

    def test_unregistered_runtime_removal_requires_manual_mason_authorization(self):
        manual, _receipt = self.receipt("ruff")
        unknown = manual.with_name("unknown")
        unknown.mkdir()
        default = maintenance.plan_uninstall(self.app)
        self.assertEqual(default["items"], [])
        self.assertFalse(default["blockers"])

        for remove, keep in (({"runtime"}, set()),
                             ({"runtime", "manual-mason"}, {"manual-mason"})):
            with self.subTest(remove=remove, keep=keep):
                plan = maintenance.plan_uninstall(self.app, remove=remove, keep=keep)
                self.assertFalse(plan["registered"])
                self.assertEqual(plan["manual_mason"], ["ruff", "unknown"])
                with self.assertRaisesRegex(RuntimeError, "Manual Mason.*ruff, unknown"):
                    maintenance.apply_uninstall(self.app, plan)
                self.assertTrue(manual.is_dir())
                self.assertTrue(unknown.is_dir())

        plan = maintenance.plan_uninstall(self.app, remove={"runtime", "manual-mason"})
        self.assertFalse(plan["blockers"])
        maintenance.apply_uninstall(self.app, plan)
        self.assertFalse(self.app.RUNTIME_DATA.exists())

    def test_uninstall_rechecks_mason_before_recovery_and_shared_removal(self):
        self.runtime()
        with patch.object(renorm_deps.Dependencies, "shared_eligible_names", return_value={"typst"}):
            for registered in (False, True):
                with self.subTest(registered=registered):
                    if registered:
                        self.app.MANIFEST.write_text(json.dumps({"root": str(ROOT), "links": {}}))
                    plan = maintenance.plan_uninstall(
                        self.app, remove={"runtime"}, remove_shared={"typst"})
                    self.assertFalse(plan["blockers"])
                    self.assertEqual(plan["manual_mason"], [])
                    manual, _receipt = self.receipt("ruff")
                    with patch.object(maintenance, "_recover_clean") as recover, \
                            patch.object(renorm_deps, "shared_cleanup") as cleanup:
                        with self.assertRaisesRegex(RuntimeError, "Manual Mason.*ruff"):
                            maintenance.apply_uninstall(self.app, plan)
                        recover.assert_not_called()
                        cleanup.assert_not_called()
                    self.assertTrue(manual.is_dir())
                    self.assertEqual(self.app.MANIFEST.exists(), registered)
                    shutil.rmtree(manual)

    def test_uninstall_checks_mason_before_migrating_a_private_release(self):
        self.receipt("ruff")
        with patch.object(maintenance, "plan_migration", return_value={"items": [], "errors": []}), \
                patch.object(maintenance, "apply_migration") as migrate:
            with self.assertRaisesRegex(RuntimeError, "Manual Mason.*ruff"):
                self.app.uninstall(False, remove={"runtime"}, migrate=[("typst", "shared")])
        migrate.assert_not_called()

    def test_uninstall_keep_links_preserves_bash_hook_and_manifest(self):
        manual, _receipt = self.receipt("ruff")
        self.app.CACHE.mkdir(parents=True)
        link = self.app.ENTRY
        target = ROOT / "bin/renorm"
        link.parent.mkdir(parents=True)
        link.symlink_to(target)
        self.app.paths = lambda: {link: target}
        bashrc = self.app.HOME / ".bashrc"
        bashrc.write_bytes(self.app.HOOK)
        manifest = json.dumps({"root": str(ROOT), "links": {str(link): str(target)},
                               "bash_hook": {"path": str(bashrc.resolve()), "created": True}})
        self.app.MANIFEST.write_text(manifest)

        plan = maintenance.plan_uninstall(self.app, keep={"links", "runtime"})
        self.assertEqual([item["category"] for item in plan["items"]], ["cache"])
        self.assertFalse(plan["manual_mason"])
        self.assertFalse(plan["blockers"])
        maintenance.apply_uninstall(self.app, plan)
        self.assertFalse(self.app.CACHE.exists())
        self.assertTrue(manual.is_dir())
        self.assertEqual(link.readlink(), target)
        self.assertEqual(bashrc.read_bytes(), self.app.HOOK)
        self.assertEqual(self.app.MANIFEST.read_text(), manifest)

    def test_unregistered_uninstall_keeps_explicitly_excluded_categories(self):
        manual, _receipt = self.receipt("ruff")
        self.save_config()
        self.app.CACHE.mkdir(parents=True)
        plan = maintenance.plan_uninstall(self.app, remove={"runtime", "config", "cache"},
                                          keep={"runtime", "config"})
        self.assertEqual(plan["remove"], ["cache"])
        self.assertFalse(plan["manual_mason"])
        self.assertFalse(plan["blockers"])
        maintenance.apply_uninstall(self.app, plan)
        self.assertFalse(self.app.CACHE.exists())
        self.assertTrue(manual.is_dir())
        self.assertTrue(renorm_config.config_path(self.app).is_file())

    def test_explicit_uninstall_categories_remove_recovery_and_configuration(self):
        self.save_config()
        self.selection({})
        self.app.STATE.joinpath("managed").mkdir()
        self.app.STATE.joinpath("managed/index.json").write_text(
            json.dumps({"version": 2, "workspaces": {}, "terminals": {}}))
        (self.app.STATE / "dependencies.json").write_text("{}")
        self.app.MANIFEST.write_text(json.dumps({"root": str(ROOT), "links": {}}))
        plan = maintenance.plan_uninstall(self.app, remove={"recovery", "config", "ownership"})
        self.assertTrue({"recovery", "config", "ownership"} <= set(plan["remove"]))
        self.assertFalse({"recovery", "config", "ownership"} & set(plan["retained"]))
        maintenance.apply_uninstall(self.app, plan)
        self.assertFalse((self.app.STATE / "managed").exists())
        self.assertFalse((self.app.STATE / "dependencies.json").exists())
        self.assertFalse(renorm_config.config_path(self.app).exists())

    def test_update_plan_skips_missing_optional_but_fails_for_missing_core(self):
        self.save_config("document_preview")
        self.selection({})
        with patch.object(maintenance.Context, "installed",
                          lambda context: (context.required - {"typst"}, {})):
            plan = maintenance.plan_update(self.app)
        self.assertIn("typst", plan["missing_optional"])
        self.assertNotIn("typst", plan["missing_core"])
        with patch.object(maintenance.Context, "installed",
                          lambda context: (context.required - {"nvim"}, {})):
            plan = maintenance.plan_update(self.app)
        self.assertIn("nvim", plan["missing_core"])

    def test_policy_only_change_keeps_an_existing_provider_without_reinstall(self):
        config = self.save_config("document_preview")
        config["dependencies"]["overrides"]["typst"] = "auto"
        self.selection({"typst": "tools/typst/typst"},
                       {"default": "auto", "overrides": {}})
        private = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst",
                            "typst", "0.15.1")
        options = SimpleNamespace(config_data=config, update=False, local=False,
                                  dry_run=True, mode=None, dep=[], preset=None,
                                  feature=[], language=[], component=[],
                                  archives=None, prune_unused_private=False)
        with patch.object(renorm_deps.Dependencies, "scan",
                          return_value=({"typst": private}, set())), \
                patch.object(renorm_deps.Dependencies, "apt_available",
                             return_value=False), \
                patch.object(self.app, "installed_package", return_value=False), \
                redirect_stdout(io.StringIO()):
            _deps, selected, actions, _policy = self.app.dependency_plan(options)
        self.assertEqual(selected["typst"], private)
        self.assertNotIn("typst", actions)

    def test_update_does_not_switch_a_missing_private_tool_to_shared(self):
        config = self.save_config("document_preview")
        self.selection({"typst": "tools/typst/typst"})
        fake_tool(self.app.ENTRY.parent / "typst", "typst", "0.15.1")
        options = SimpleNamespace(config_data=config, update=True, local=False,
                                  dry_run=True, mode=None, dep=[], preset=None,
                                  feature=[], language=[], component=[],
                                  archives=None, prune_unused_private=False)
        with patch.object(renorm_deps.Dependencies, "apt_available",
                          return_value=False), \
                patch.object(renorm_config.Catalog, "required_tools",
                             return_value={"typst"}), \
                patch.object(self.app, "installed_package", return_value=False), \
                redirect_stdout(io.StringIO()):
            _deps, selected, _actions, _policy = self.app.dependency_plan(options)
        self.assertNotIn("typst", selected)
        self.assertIn("typst", maintenance.plan_update(self.app)["missing_optional"])

    def test_update_plan_reports_mason_provider_and_plugin_sync_scope(self):
        config = self.catalog.default_config()
        config["languages"]["python"]["lsp"] = True
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        fake_tool(self.app.ENTRY.parent / "pyright-langserver", "pyright", "1.1.414")
        runtime = self.runtime()
        plan = maintenance.plan_update(self.app)
        self.assertEqual(plan["mason_shared"], ["pyright"])
        self.assertEqual(plan["mason_selection"], [])
        self.assertEqual(plan["mason_install"], [])
        self.assertTrue(plan["plugins_sync"])
        (runtime / ".locks").write_text(self.app.lock_hash([]))
        self.assertFalse(maintenance.plan_update(self.app)["plugins_sync"])

        config["dependencies"]["overrides"]["pyright"] = "private"
        renorm_config.save(self.app, config)
        plan = maintenance.plan_update(self.app)
        self.assertEqual(plan["mason_selection"], [])
        self.assertEqual(plan["mason_install"], ["pyright"])
        self.assertEqual(plan["mason_shared"], [])

        provider = self.deps().mason_provider("pyright", "private")
        self.assertEqual(provider["provider"], "mason")
        self.assertTrue(provider["install"])
        shared = self.deps().mason_provider("pyright", "shared")
        self.assertEqual(shared["provider"], "shared")
        self.assertFalse(shared["install"])

        fake_tool(self.app.RUNTIME_DATA / "mason/bin/pyright-langserver",
                  "pyright", "1.1.414")
        (runtime / ".locks").write_text(self.app.lock_hash([]))
        plan = maintenance.plan_update(self.app)
        self.assertEqual(plan["mason_selection"], ["pyright"])
        self.assertEqual(plan["mason_install"], [])
        self.assertTrue(plan["plugins_sync"])

    def test_update_keeps_existing_mason_provider_when_shared_appears(self):
        config = self.catalog.default_config()
        config["languages"]["python"]["lsp"] = True
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        runtime = self.runtime()
        self.receipt("pyright")
        fake_tool(runtime / "mason/bin/pyright-langserver", name="pyright", version="pyright 1.1.414")
        fake_tool(runtime / "mason/bin/pyright", name="pyright", version="pyright 1.1.414")
        (runtime / "mason-selected.txt").write_text("pyright\n")
        (runtime / ".locks").write_text(self.app.lock_hash(["pyright"]))

        fake_tool(self.app.ENTRY.parent / "pyright-langserver",
                  name="pyright", version="pyright 9.9.9")
        fake_tool(self.app.ENTRY.parent / "pyright",
                  name="pyright", version="pyright 9.9.9")
        plan = maintenance.plan_update(self.app)
        self.assertEqual(plan["mason_selection"], ["pyright"])
        self.assertEqual(plan["mason_shared"], [])
        self.assertEqual(plan["provider_issues"], [])
        self.assertFalse(plan["plugins_sync"])

        (runtime / "mason/bin/pyright-langserver").unlink()
        plan = maintenance.plan_update(self.app)
        self.assertEqual(plan["mason_selection"], ["pyright"])
        self.assertEqual(plan["mason_shared"], [])
        self.assertEqual([item["name"] for item in plan["provider_issues"]], ["pyright"])
        self.assertIn("repair", plan["provider_issues"][0]["reason"])
        self.assertFalse(plan["plugins_sync"])

    def test_update_dry_run_prints_plan_and_blockers(self):
        options = SimpleNamespace(dry_run=True, update=True, local=False, archives=None,
                                  pilot=True)
        plan = {
            "refresh_private": ["typst"], "refresh_shared": [], "reasons": {},
            "missing_core": [], "missing_optional": [], "mason_selection": [],
            "mason_install": [], "mason_shared": [], "provider_issues": [],
            "plugins_sync": False, "blocked": ["Commit local changes before applying a locked update."],
        }
        with patch.object(maintenance, "plan_update", return_value=plan):
            code = maintenance.update(self.app, options)
        self.assertEqual(code, 1)
        output = sys.stdout.getvalue()
        self.assertIn("Refresh typst:", output)
        self.assertIn("Blocked: Commit local changes", output)

    def test_lua_cache_filename_matches_neovim_uri_encoding(self):
        self.assertEqual(
            self.app.lua_cache_filename(Path("/cache"), Path("/a/b.lua")),
            Path("/cache/%2fa%2fb.luac"))
        self.assertEqual(
            self.app.lua_cache_filename(Path("/cache"), Path("/a/b.txt")),
            Path("/cache/%2fa%2fb.txt.luac"))

    def path_limits(self, name_max=255, path_max=4096):
        """Use fixed filesystem limits so the test does not depend on the host OS."""
        def pathconf(_path, name):
            return {"PC_NAME_MAX": name_max, "PC_PATH_MAX": path_max}[name]
        return patch.object(self.app.os, "pathconf", side_effect=pathconf)

    def test_long_cache_root_uses_name_max_not_path_max(self):
        # A valid long XDG cache root may push the complete cache path beyond
        # 255 bytes while the encoded cache filename stays within NAME_MAX.
        self.app.CACHE = self.base / ("cache-" + "x" * 140) / ("nested-" + "y" * 140)
        self.assertGreater(len(str(self.app.CACHE)), 255)
        with self.path_limits():
            self.app.verify_lua_cache_path(self.app.RUNTIME_DATA)

    def test_overlong_encoded_cache_filename_is_reported(self):
        self.app.ROOT = Path("/private/tmp") / ("root-" + "x" * 200) / ("nested-" + "y" * 60)
        with self.path_limits():
            with self.assertRaisesRegex(RuntimeError, "encoded cache filename is too long"):
                self.app.verify_lua_cache_path(self.app.RUNTIME_DATA)

    def test_overlong_full_cache_path_is_reported(self):
        self.app.CACHE = Path("/cache") / ("c" * 200)
        with self.path_limits(path_max=300):
            with self.assertRaisesRegex(RuntimeError, "full cache path is too long"):
                self.app.verify_lua_cache_path(self.app.RUNTIME_DATA)

    def test_indeterminate_pathconf_limits_use_safe_defaults(self):
        self.app.CACHE = Path("/cache")
        with patch.object(self.app.os, "pathconf", return_value=-1):
            self.app.verify_lua_cache_path(self.app.RUNTIME_DATA)

    def mason_runtime_case(self, state):
        shutil.rmtree(self.app.RUNTIME_DATA, ignore_errors=True)
        try:
            (self.app.STATE / "dependencies.json").unlink()
        except FileNotFoundError:
            pass
        runtime = self.runtime()
        package, _receipt = self.receipt("ruff")
        target = package / "ruff"
        target.write_text("#!/bin/sh\nexit 0\n")
        target.chmod(0o755)
        deps = self.deps()
        deps.sync_mason_records(["ruff"], before={})
        self.selection({})
        (runtime / "mason-selected.txt").write_text("ruff\n")
        (runtime / ".locks").write_text(self.app.lock_hash(["ruff"]))
        executable = runtime / "mason/bin/ruff"
        executable.parent.mkdir(parents=True, exist_ok=True)
        if state == "normal":
            executable.symlink_to("../packages/ruff/ruff")
        elif state == "non-executable":
            target.chmod(0o644)
            executable.symlink_to("../packages/ruff/ruff")
        elif state == "broken":
            executable.symlink_to("../packages/ruff/missing")
        return deps, package, runtime

    def test_mason_executable_readiness_prevents_false_early_return(self):
        cases = {"normal": True, "missing": False, "broken": False,
                 "non-executable": False}
        for state, package_exists in cases.items():
            with self.subTest(state=state):
                deps, package, runtime = self.mason_runtime_case(state)
                checked = []
                with patch.object(self.app, "editor_check",
                                  lambda path, **kwargs: checked.append(path)):
                    self.app.setup_runtime(
                        deps, {}, {}, {"default": "private", "overrides": {}}, False,
                        mason_selection=["ruff"])
                self.assertEqual(package.exists(), package_exists)
                self.assertEqual(checked[-1] == runtime, package_exists)

    def test_update_does_not_restore_missing_optional_mason_tool(self):
        deps, package, runtime = self.mason_runtime_case("missing")
        checked = []
        with patch.object(self.app, "editor_check",
                          lambda path, **kwargs: checked.append(path)):
            self.app.setup_runtime(
                deps, {}, {}, {"default": "private", "overrides": {}}, False,
                mason_selection=["ruff"], mason_update_only=True)
        self.assertTrue(package.exists())
        self.assertEqual(checked[-1], runtime)

    def test_runtime_transaction_drops_private_tools_and_managed_mason_in_one_swap(self):
        self.save_config()
        self.selection({})
        fake_tool(self.app.RUNTIME_DATA / "tools/pandoc/pandoc")
        package, _ = self.receipt("ruff")
        deps = self.deps()
        meta = deps.mason_receipts()["ruff"]
        deps.records["mason"] = {"ruff": {key: meta[key] for key in
                                          ("source", "version", "receipt_sha256")}}
        deps.store()
        with patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.setup_runtime(
                deps, {}, {}, {"default": "auto", "overrides": {}}, False,
                mason_selection=[], drop={"pandoc"}, prune_mason={"ruff"})
        self.assertFalse((self.app.RUNTIME_DATA / "tools/pandoc").exists())
        self.assertFalse(package.exists())
        self.assertFalse(deps.mason_owned("ruff"))

    def test_shared_language_tool_is_reused_without_mason_install(self):
        config = self.catalog.default_config()
        config["languages"]["python"]["lsp"] = True
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        shared = fake_tool(self.app.ENTRY.parent / "pyright-langserver",
                           "pyright", "1.1.414")
        version_tool = fake_tool(self.app.ENTRY.parent / "pyright",
                                 "pyright", "1.1.414")
        options = SimpleNamespace(config_data=config, update=False, local=False,
                                  dry_run=True, mode=None, dep=[], preset=None,
                                  feature=[], language=[], component=[],
                                  archives=None, prune_unused_private=False)
        with patch.object(renorm_deps.Dependencies, "scan",
                          return_value=({"pyright": shared}, set())), \
                patch.object(self.app.host, "DARWIN", True), \
                patch.object(self.app.host, "LINUX", False), \
                redirect_stdout(io.StringIO()):
            deps, selected, actions, _policy = self.app.dependency_plan(options)
        self.assertEqual(selected["pyright"], shared)
        self.assertNotIn("pyright", options.mason_selection)
        self.assertNotIn("pyright", actions)

        with patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.setup_runtime(
                deps, selected, {name: value for name, value in actions.items()
                                 if name == "pyright"},
                {"default": "auto", "overrides": {}}, True,
                mason_selection=options.mason_selection)
        self.assertFalse((self.app.RUNTIME_DATA / "mason/packages/pyright").exists())
        selection = (self.app.RUNTIME_DATA / "mason-selected.txt").read_text()
        self.assertNotIn("pyright", selection)
        wrapper = self.app.RUNTIME_DATA / "commands/pyright-langserver"
        self.assertTrue(wrapper.is_file())
        self.assertIn(str(shared), wrapper.read_text())
        version_wrapper = self.app.RUNTIME_DATA / "commands/pyright"
        self.assertTrue(version_wrapper.is_file())
        self.assertIn(str(version_tool), version_wrapper.read_text())

    def test_private_language_policy_selects_mason_not_shared(self):
        config = self.catalog.default_config()
        config["languages"]["python"]["lsp"] = True
        config["dependencies"]["overrides"]["pyright"] = "private"
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        fake_tool(self.app.ENTRY.parent / "pyright-langserver", "pyright", "1.1.414")
        options = SimpleNamespace(config_data=config, update=False, local=False,
                                  dry_run=True, mode=None, dep=[], preset=None,
                                  feature=[], language=[], component=[],
                                  archives=None, prune_unused_private=False)
        with patch.object(renorm_deps.Dependencies, "scan", return_value=({}, set())), \
                patch.object(self.app.host, "DARWIN", True), \
                patch.object(self.app.host, "LINUX", False), \
                redirect_stdout(io.StringIO()):
            _deps, selected, actions, _policy = self.app.dependency_plan(options)
        self.assertIn("pyright", options.mason_selection)
        self.assertEqual(actions.get("pyright"), ("mason", None))

    def test_first_private_install_records_real_archive_pin(self):
        self.selection({})
        deps = self.deps()
        archive_dir = self.base / "archives"
        archive_dir.mkdir()
        source = archive_dir / "fzf"
        source.write_text("#!/bin/sh\n"
                          "case \"$1\" in\n"
                          "  --version) echo 0.75.0 ;;\n"
                          "  --help) echo --bash ;;\n"
                          "  *) echo ok ;;\n"
                          "esac\n")
        source.chmod(0o755)
        archive = archive_dir / "fzf-test.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            bundle.add(source, arcname="fzf")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        release = dict(deps.releases["fzf"])
        release.update(url="https://example.invalid/fzf-test.tar.gz",
                       sha256=digest, members=["fzf"])
        deps.releases["fzf"] = release
        with patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.setup_runtime(
                deps, {}, {"fzf": ("private", None)},
                {"default": "private", "overrides": {}}, False, archives=archive_dir)
        saved = self.deps().saved()
        self.assertEqual(saved["releases"]["fzf"], digest)
        self.assertTrue((self.app.RUNTIME_DATA / "tools/fzf/fzf").is_file())

    def test_failed_first_install_does_not_commit_a_pin(self):
        self.selection({})
        deps = self.deps()
        archive_dir = self.base / "archives"
        archive_dir.mkdir()
        source = archive_dir / "fzf"
        source.write_text("#!/bin/sh\n"
                          "case \"$1\" in\n"
                          "  --version) echo 0.75.0 ;;\n"
                          "  --help) echo unsupported ;;\n"
                          "  *) exit 1 ;;\n"
                          "esac\n")
        source.chmod(0o755)
        archive = archive_dir / "fzf-test.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            bundle.add(source, arcname="fzf")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        release = dict(deps.releases["fzf"])
        release.update(url="https://example.invalid/fzf-test.tar.gz",
                       sha256=digest, members=["fzf"])
        deps.releases["fzf"] = release
        with patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            with self.assertRaises(RuntimeError):
                self.app.setup_runtime(
                    deps, {}, {"fzf": ("private", None)},
                    {"default": "private", "overrides": {}}, False, archives=archive_dir)
        saved = self.deps().saved()
        self.assertNotIn("fzf", saved.get("releases", {}))
        self.assertFalse((self.app.RUNTIME_DATA / "tools/fzf").exists())

    def test_plain_apply_preserves_pending_verification_after_external_change(self):
        self.selection({"fzf": "tools/fzf/fzf"})
        path = fake_tool(self.app.RUNTIME_DATA / "tools/fzf/fzf", "fzf", "0.75.0")
        deps = self.deps()
        digest = deps.releases["fzf"]["sha256"]
        verified = renorm_deps.signature(path)
        (self.app.RUNTIME_DATA / "dependencies.json").write_text(json.dumps({
            "policy": {"default": "private", "overrides": {}},
            "selected": {"fzf": "tools/fzf/fzf"},
            "verified": {"fzf": verified}, "releases": {"fzf": digest},
        }))
        path.write_text(path.read_text() + "\n# changed outside RenormTerm\n")
        deps = self.deps()
        with patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.setup_runtime(
                deps, {"fzf": self.app.RUNTIME_DATA / "tools/fzf/fzf"}, {},
                {"default": "private", "overrides": {}}, False)
        saved = self.deps().saved()
        self.assertEqual(saved["verified"]["fzf"], verified)
        self.assertIn("fzf", self.deps().release_refresh_names(saved["selected"]))

    def test_runtime_copy_does_not_mark_untouched_releases_modified(self):
        self.selection({"typst": "tools/typst/typst",
                        "pandoc": "tools/pandoc/pandoc"})
        typst = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst",
                          "typst", "0.15.1")
        pandoc = fake_tool(self.app.RUNTIME_DATA / "tools/pandoc/pandoc",
                           "pandoc", "3.14")
        deps = self.deps()
        current = {"typst": renorm_deps.signature(typst),
                   "pandoc": renorm_deps.signature(pandoc)}
        legacy = [[info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]
                  for info in (pandoc.lstat(), pandoc.stat())]
        (self.app.RUNTIME_DATA / "dependencies.json").write_text(json.dumps({
            "policy": {"default": "private", "overrides": {}},
            "selected": {"typst": "tools/typst/typst",
                         "pandoc": "tools/pandoc/pandoc"},
            "verified": {"typst": current["typst"], "pandoc": legacy},
            "releases": {"typst": deps.releases["typst"]["sha256"],
                         "pandoc": deps.releases["pandoc"]["sha256"]},
        }))
        deps = self.deps()
        with patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.setup_runtime(
                deps, {"typst": self.app.RUNTIME_DATA / "tools/typst/typst",
                       "pandoc": self.app.RUNTIME_DATA / "tools/pandoc/pandoc"}, {},
                {"default": "private", "overrides": {}}, False)
        saved = self.deps().saved()
        self.assertEqual(self.deps().release_refresh_names(saved["selected"]), set())
        self.assertEqual(self.deps().release_refresh_names(saved["selected"]), set())
        copied = self.app.RUNTIME_DATA / "tools/typst/typst"
        copied.write_text(copied.read_text() + "\n# changed\n")
        self.assertIn("typst", self.deps().release_refresh_names(saved["selected"]))

    def test_private_release_refresh_records_the_new_pin(self):
        self.save_config("document_preview")
        pin = self.deps().releases["typst"]["sha256"]
        self.selection({"typst": "tools/typst/typst"}, releases={})
        fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")

        def unpack(deps, name, target, archive=None):
            target.mkdir()
            path = target / name
            fake_tool(path)
            return path

        deps = self.deps()
        with patch.object(renorm_deps.Dependencies, "unpack", unpack), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.setup_runtime(
                deps, {"typst": self.app.RUNTIME_DATA / "tools/typst/typst"}, {},
                {"default": "private", "overrides": {"typst": "private"}}, False,
                mason_selection=[], refresh={"typst"})
        saved = self.deps().saved()
        self.assertEqual(saved["releases"], {"typst": pin})
        self.assertEqual(saved["selected"]["typst"], "tools/typst/typst")

    def test_legacy_pin_does_not_override_an_explicit_new_record(self):
        self.selection({"fzf": "tools/fzf/fzf"}, releases={"fzf": "0" * 64})
        fake_tool(self.app.RUNTIME_DATA / "tools/fzf/fzf", "fzf", "0.75.0")
        deps = self.deps()
        deps.records["private_files"] = {
            "fzf": {"archive_sha256": deps.releases["fzf"]["sha256"]}}
        deps.store()
        self.assertIn("fzf", deps.release_refresh_names({"fzf": "tools/fzf/fzf"}))

    def test_legacy_url_only_release_record_does_not_skip_refresh(self):
        self.selection({"typst": "tools/typst/typst"}, releases={})
        fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        deps = self.deps()
        deps.records["private_files"] = {
            "typst": {"url": deps.releases["typst"]["url"]}}
        deps.store()
        self.assertIn("typst", deps.release_refresh_names(
            {"typst": "tools/typst/typst"}))

    def test_selective_release_refresh_preserves_other_archive_pins(self):
        self.save_config("document_preview")
        pin_typst = self.deps().releases["typst"]["sha256"]
        old_pandoc = "0" * 64
        self.selection({"typst": "tools/typst/typst",
                        "pandoc": "tools/pandoc/pandoc"},
                       releases={"pandoc": old_pandoc})
        typst = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst", "typst", "0.15.1")
        pandoc = fake_tool(self.app.RUNTIME_DATA / "tools/pandoc/pandoc", "pandoc", "3.14")
        before = pandoc.read_bytes()

        def unpack(deps, name, target, archive=None):
            target.mkdir()
            path = target / name
            fake_tool(path, name, "0.15.1" if name == "typst" else "3.14")
            return path

        deps = self.deps()
        with patch.object(renorm_deps.Dependencies, "unpack", unpack), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.setup_runtime(
                deps, {"typst": self.app.RUNTIME_DATA / "tools/typst/typst",
                       "pandoc": self.app.RUNTIME_DATA / "tools/pandoc/pandoc"},
                {}, {"default": "private", "overrides": {}}, False,
                mason_selection=[], refresh={"typst"})
        saved = self.deps().saved()
        self.assertEqual(saved["releases"]["typst"], pin_typst)
        self.assertEqual(saved["releases"]["pandoc"], old_pandoc)
        self.assertEqual((self.app.RUNTIME_DATA / "tools/pandoc/pandoc").read_bytes(), before)
        self.assertIn("3.14", self.deps().check(
            "pandoc", self.app.RUNTIME_DATA / "tools/pandoc/pandoc")[0])
        refresh = self.deps().release_refresh_names(saved["selected"])
        self.assertIn("pandoc", refresh)
        self.assertNotIn("typst", refresh)

    def test_missing_release_pin_is_not_invented_for_untouched_tools(self):
        self.save_config("document_preview")
        self.selection({"typst": "tools/typst/typst"}, releases={})
        fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")

        def unpack(deps, name, target, archive=None):
            target.mkdir()
            path = target / name
            fake_tool(path)
            return path

        deps = self.deps()
        with patch.object(renorm_deps.Dependencies, "unpack", unpack), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.setup_runtime(
                deps, {"typst": self.app.RUNTIME_DATA / "tools/typst/typst"},
                {}, {"default": "private", "overrides": {}}, False,
                mason_selection=[])
        self.assertNotIn("typst", self.deps().saved().get("releases", {}))
        self.assertIn("typst", self.deps().release_refresh_names(
            self.deps().saved()["selected"]))

    def legacy_shared_bundle(self):
        deps = self.deps()

        def unpack(instance, name, target, archive=None):
            target.mkdir()
            path = target / name
            fake_tool(path)
            return path

        with patch.object(renorm_deps.Dependencies, "unpack", unpack):
            link = deps.publish("typst")
        target = deps.shared_destination("typst")
        legacy = deps.legacy_shared_destination("typst")
        legacy.parent.mkdir(parents=True, exist_ok=True)
        target.rename(legacy)
        link.unlink()
        link.symlink_to(legacy / "typst")
        files = [link, *renorm_deps.path_list(legacy)]
        deps.records["files"]["typst"] = {
            "directory": str(legacy), "sha256": deps.releases["typst"]["sha256"],
            "files": {str(path): renorm_deps.identity(path) for path in files}}
        deps.store()
        return deps, legacy, link

    def test_legacy_shared_release_relocation_is_verified_and_transactional(self):
        self.save_config()
        deps, legacy, link = self.legacy_shared_bundle()

        def unpack(instance, name, target, archive=None):
            target.mkdir()
            path = target / name
            fake_tool(path, version="typst 0.15.1")
            return path

        with patch.object(renorm_deps.Dependencies, "verify", lambda *args, **kwargs: None), \
                patch.object(renorm_deps.Dependencies, "unpack", unpack):
            plan = maintenance.plan_shared_relocation(self.app, ["typst"])
            self.assertEqual(plan["errors"], [])
            maintenance.apply_shared_relocation(self.app, plan)
        new = deps.shared_destination("typst")
        self.assertTrue(link.is_symlink())
        self.assertTrue(link.resolve().is_relative_to(new.resolve()))
        self.assertFalse(legacy.exists())
        self.assertEqual(self.deps().records["files"]["typst"]["directory"], str(new))

    def test_legacy_shared_relocation_failure_keeps_old_link(self):
        self.save_config()
        deps, legacy, link = self.legacy_shared_bundle()
        with patch.object(renorm_deps.Dependencies, "verify", lambda *args, **kwargs: None):
            plan = maintenance.plan_shared_relocation(self.app, ["typst"])
        self.assertEqual(plan["errors"], [])
        with patch.object(renorm_deps.Dependencies, "unpack", side_effect=RuntimeError("download failed")):
            with self.assertRaisesRegex(RuntimeError, "download failed"):
                maintenance.apply_shared_relocation(self.app, plan)
        self.assertTrue(link.resolve().is_relative_to(legacy.resolve()))
        self.assertTrue((legacy / "typst").is_file())
        self.assertFalse(deps.shared_destination("typst").exists())

    def test_legacy_shared_relocation_refuses_occupied_target(self):
        self.save_config()
        deps, legacy, link = self.legacy_shared_bundle()
        target = deps.shared_destination("typst")
        target.mkdir(parents=True)
        with patch.object(renorm_deps.Dependencies, "verify", lambda *args, **kwargs: None):
            plan = maintenance.plan_shared_relocation(self.app, ["typst"])
        self.assertTrue(any("destination already exists" in error for error in plan["errors"]))
        self.assertTrue((legacy / "typst").is_file())
        self.assertTrue(target.is_dir())

    def test_shared_release_refresh_requires_unchanged_ownership(self):
        deps = self.deps()

        def unpack(instance, name, target, archive=None):
            target.mkdir()
            path = target / name
            fake_tool(path, version="typst 0.16.0")
            return path

        with patch.object(renorm_deps.Dependencies, "unpack", unpack):
            link = deps.publish("typst")
        self.assertTrue(deps.bundle_unchanged("typst"))
        deps.releases["typst"] = dict(deps.releases["typst"], sha256="1" * 64)
        self.assertEqual(deps.shared_refresh_names({"typst"}, {"typst": str(link)}), {"typst"})
        with patch.object(renorm_deps.Dependencies, "unpack", unpack):
            deps.refresh_shared("typst")
        self.assertTrue(link.is_symlink())
        self.assertIn("0.16.0", subprocess.check_output([str(link)], text=True))
        self.assertEqual(deps.records["files"]["typst"]["sha256"], "1" * 64)
        self.assertTrue(deps.bundle_unchanged("typst"))
        fake_tool(link.resolve(), version="tampered")
        self.assertFalse(deps.bundle_unchanged("typst"))
        with self.assertRaisesRegex(RuntimeError, "changed outside RenormTerm"):
            deps.refresh_shared("typst")

    def test_install_prune_plan_is_explicit_and_keeps_manual_tools(self):
        self.save_config()
        catalog = Catalog(ROOT)
        config = catalog.default_config()
        deps = SimpleNamespace(
            catalog=catalog, names=set(catalog.core), mason=set(),
            packages={}, libraries={}, brew={}, releases={},
            saved=lambda: {"selected": {}},
            scan=lambda *args, **kwargs: ({name: Path("/usr/bin/true") for name in catalog.core}, set()),
            private_tools=lambda with_size=False: {"pandoc": {"directory": "/runtime/tools/pandoc",
                                                             "path": "/runtime/tools/pandoc/pandoc"}},
            mason_receipts=lambda with_size=False: {
                "ruff": {"name": "ruff", "source": "ruff", "version": "0.17.6"},
                "marksman": {"name": "marksman", "source": "marksman", "version": "1"}},
            mason_owned=lambda name, packages=None: name == "ruff",
            mason_unknown=lambda: [],
            encode=lambda path: str(path),
            policy_resolution=lambda config, name, capabilities=None: {
                "effective": "auto"},
        )
        options = SimpleNamespace(config_data=config, update=False, local=False, dry_run=True,
                                  mode=None, dep=[], preset=None, feature=[], language=[],
                                  component=[], archives=None, prune_unused_private=True)
        with patch.object(renorm_deps, "Dependencies", return_value=deps):
            self.app.dependency_plan(options)
        self.assertEqual(options.prune_private, ["pandoc"])
        self.assertEqual(options.prune_mason, ["ruff"])

        options = SimpleNamespace(config_data=config, update=False, local=False, dry_run=True,
                                  mode=None, dep=[], preset=None, feature=[], language=[],
                                  component=[], archives=None, prune_unused_private=False)
        with patch.object(renorm_deps, "Dependencies", return_value=deps):
            self.app.dependency_plan(options)
        self.assertFalse(getattr(options, "prune_private", []))
        self.assertFalse(getattr(options, "prune_mason", []))

    def test_operation_lock_is_exclusive_across_processes(self):
        probe = (
            "import fcntl, os, sys\n"
            "fd = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY)\n"
            "try:\n"
            "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "except BlockingIOError:\n"
            "    sys.exit(3)\n"
            "sys.exit(0)\n"
        )
        with maintenance.locked(self.app):
            result = subprocess.run([sys.executable, "-c", probe, str(self.app.STATE)],
                                    text=True, capture_output=True)
        self.assertEqual(result.returncode, 3, result.stderr)
        after = subprocess.run([sys.executable, "-c", probe, str(self.app.STATE)],
                               text=True, capture_output=True)
        self.assertEqual(after.returncode, 0, after.stderr)

    def test_running_workspace_blocks_migration_away_from_a_private_copy(self):
        self.save_config("document_preview")
        self.selection({"typst": "tools/typst/typst"})
        fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        fake_tool(self.app.ENTRY.parent / "typst")
        path = f"{self.app.ENTRY.parent}:/usr/bin:/bin"
        with patch.dict(os.environ, {"PATH": path}), \
                patch.object(renorm_deps.Dependencies, "verify", lambda *args, **kwargs: None):
            plan = maintenance.plan_migration(self.app, {"typst": "shared"})
        self.manager.socket.parent.mkdir(parents=True)
        with patch.object(self.manager, "zellij_sessions",
                          return_value={"renormterm-active": True}):
            with self.assertRaisesRegex(RuntimeError, "Close running RenormTerm work"):
                maintenance.apply_migration(self.app, plan)
        self.assertTrue((self.app.RUNTIME_DATA / "tools/typst/typst").is_file())

    def test_migration_dry_run_does_not_change_the_deployment(self):
        self.save_config("document_preview")
        self.selection({"typst": "tools/typst/typst"})
        fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        fake_tool(self.app.ENTRY.parent / "typst")
        before = sorted(str(path.relative_to(self.base)) for path in self.base.rglob("*"))
        path = f"{self.app.ENTRY.parent}:/usr/bin:/bin"
        with patch.dict(os.environ, {"PATH": path}), \
                patch.object(renorm_deps.Dependencies, "verify", lambda *args, **kwargs: None):
            plan = maintenance.plan_migration(self.app, {"typst": "shared"})
        after = sorted(str(path.relative_to(self.base)) for path in self.base.rglob("*"))
        self.assertEqual(before, after)
        self.assertEqual(plan["errors"], [])

    def test_update_applies_only_computed_refreshes(self):
        self.save_config()
        options = SimpleNamespace(dry_run=False, update=True, local=False, archives=None,
                                  pilot=True, mode=None, dep=[], preset=None, feature=[],
                                  language=[], component=[], prune_unused_private=False)
        with patch.object(maintenance, "plan_update", return_value={
                "missing_core": [], "blocked": [], "refresh_private": ["typst"],
                "refresh_shared": ["gh"], "missing_optional": ["pandoc"],
                "duplicates": []}), patch.object(self.app, "install") as install:
            maintenance.update(self.app, options)
        install.assert_called_once_with(options, refresh=["typst"], refresh_shared=["gh"])

    def test_update_only_filters_the_reviewed_refresh_scope(self):
        options = SimpleNamespace(dry_run=False, update=True, local=False, archives=None,
                                  pilot=True)
        with patch.object(maintenance, "plan_update", return_value={
                "missing_core": [], "blocked": [], "refresh_private": ["typst", "pandoc"],
                "refresh_shared": ["gh"], "missing_optional": [],
                "duplicates": []}), patch.object(self.app, "install") as install:
            maintenance.update(self.app, options, only=["pandoc", "gh"])
        install.assert_called_once_with(options, refresh=["pandoc"], refresh_shared=["gh"])

    # -- Phase 4.5.3 package lifecycle ------------------------------------

    def release_archive(self, name="typst", version="typst 0.15.1"):
        deps = self.deps()
        archive_dir = self.base / "lifecycle-archives"
        archive_dir.mkdir(exist_ok=True)
        source = archive_dir / name
        if name == "fzf":
            source.write_text("#!/bin/sh\n"
                              "case \"$1\" in\n"
                              "  --version) printf '%s\\n' '0.75.0' ;;\n"
                              "  *) printf '%s\\n' '--bash' ;;\n"
                              "esac\n")
            source.chmod(0o755)
        elif name == "typst":
            source.write_text("#!/bin/sh\n"
                              "case \"$1\" in\n"
                              "  compile)\n"
                              "    if [ \"$2\" = \"--help\" ]; then printf '%s\\n' '--root'; else\n"
                              "      out=\"$5\"; [ -n \"$out\" ] && printf '%%PDF-1.4\\n' > \"$out\"\n"
                              "    fi ;;\n"
                              "  --version) printf '%s\\n' 'typst 0.15.1' ;;\n"
                              "  *) printf '%s\\n' 'typst 0.15.1' ;;\n"
                              "esac\n")
            source.chmod(0o755)
        else:
            fake_tool(source, name, version)
        archive = archive_dir / f"{name}-test.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            bundle.add(source, arcname=name)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        release = dict(deps.releases[name])
        release.update(url=archive.as_uri(), sha256=digest, members=[name])
        deps.releases[name] = release
        # The installer constructs its own Dependencies instance, so inject the
        # test release into every later instance instead of only this one.
        original_init = renorm_deps.Dependencies.__init__

        def test_release_init(instance, app):
            original_init(instance, app)
            instance.releases[name] = dict(release)

        init_patch = patch.object(renorm_deps.Dependencies, "__init__", test_release_init)
        init_patch.start()
        self.addCleanup(init_patch.stop)
        # Installs with --archives read the local file directly.  Repairs have
        # no archive option, so allow the local file URL but reject real network
        # fallbacks immediately.
        urlopen = renorm_deps.urllib.request.urlopen

        def local_only(request, *args, **kwargs):
            url = request.full_url if hasattr(request, "full_url") else str(request)
            if url.startswith(("http://", "https://")):
                raise AssertionError(f"{name} release fixture attempted a real download")
            return urlopen(request, *args, **kwargs)

        offline = patch.object(renorm_deps.urllib.request, "urlopen", local_only)
        offline.start()
        self.addCleanup(offline.stop)
        return archive_dir, deps

    def owned_mason(self, name, version="0.10.0", executable=True):
        package, _receipt = self.receipt(name, version)
        if executable:
            path = package / name
            path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{name} {version}'\n")
            path.chmod(0o755)
        (self.app.RUNTIME_DATA / "mason/bin").mkdir(parents=True, exist_ok=True)
        link = self.app.RUNTIME_DATA / "mason/bin" / name
        if executable and not link.is_symlink():
            link.symlink_to(f"../packages/{name}/{name}")
        deps = self.deps()
        meta = deps.mason_receipts()[name]
        deps.records["mason"] = {name: {key: meta[key] for key in
                                        ("source", "version", "receipt_sha256")}}
        deps.store()
        (self.app.RUNTIME_DATA / "mason-selected.txt").write_text(name + "\n")
        return package

    def fake_fzf(self):
        path = self.app.RUNTIME_DATA / "tools/fzf/fzf"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n"
                        "case \"$1\" in\n"
                        "  --version) printf '%s\\n' '0.75.0' ;;\n"
                        "  *) printf '%s\\n' '--bash' ;;\n"
                        "esac\n")
        path.chmod(0o755)
        return path

    def test_real_installer_transaction_installs_and_uninstalls_retained_package(self):
        original_init = renorm_config.Catalog.__init__

        def core_fzf(instance, root):
            original_init(instance, root)
            instance.core = [name for name in instance.core if name == "fzf"]

        self.fake_fzf()
        self.selection({"fzf": "tools/fzf/fzf"}, releases={})
        config = self.catalog.default_config()
        config["retain"] = ["typst"]
        config["dependencies"]["overrides"]["typst"] = "private"
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        archives, _deps = self.release_archive("typst")
        options = maintenance._install_options(
            config, archives=archives, pilot=True)
        options.full_scan = False
        with patch.object(renorm_config.Catalog, "__init__", core_fzf), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.install(options)
        saved = self.deps().saved()
        self.assertEqual(saved["selected"]["typst"], "tools/typst/typst")
        self.assertIn("typst", saved["releases"])
        self.assertFalse(renorm_config.load(self.app, self.catalog)["features"]["document_preview"])
        record = maintenance.inventory(self.app)["by_name"]["typst"]
        self.assertTrue(record["retained"] and record["installed"])

        runtime_data = self.deps().saved()
        runtime_data["releases"].pop("typst")
        (self.app.RUNTIME_DATA / "dependencies.json").write_text(
            json.dumps(runtime_data, indent=2) + "\n")
        self.assertIn("typst", self.deps().release_refresh_names(
            self.deps().saved()["selected"]))
        refresh = maintenance._install_options(
            config, update=True, archives=archives, pilot=True)
        refresh.full_scan = False
        with patch.object(renorm_config.Catalog, "__init__", core_fzf), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.install(refresh, refresh=["typst"])
        self.assertIn("typst", self.deps().saved()["releases"])
        self.assertNotIn("typst", self.deps().release_refresh_names(
            self.deps().saved()["selected"]))

        config = renorm_config.load(self.app, self.catalog)
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("taplo")
        with patch.object(renorm_config.Catalog, "__init__", core_fzf), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            plan = maintenance.plan_package_uninstall(self.app, "taplo", config=config)
            self.assertFalse(plan["errors"])
            maintenance.apply_package_uninstall(self.app, plan)
        self.assertFalse(package.exists())
        loaded = renorm_config.load(self.app, self.catalog)
        self.assertEqual(loaded["languages"]["toml"],
                         {"lsp": False, "formatter": False})
        self.assertIn("typst", loaded["retain"])
        self.assertTrue((self.app.RUNTIME_DATA / "tools/typst/typst").is_file())

    def test_retained_package_installs_without_enabling_components(self):
        config = self.catalog.default_config()
        config["retain"] = ["typst"]
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        self.assertFalse(config["features"]["document_preview"])
        self.assertFalse(config["languages"]["typst"]["lsp"])
        self.assertIn("typst", self.catalog.required_tools(config, "linux"))
        self.assertIn("Retained package", self.catalog.tool_usage(config)["typst"])

        archives, deps = self.release_archive("typst")
        with patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.setup_runtime(
                deps, {}, {"typst": ("private", None)},
                {"default": "auto", "overrides": {}}, False, archives=archives)
        self.assertTrue((self.app.RUNTIME_DATA / "tools/typst/typst").is_file())
        saved = self.deps().saved()
        self.assertEqual(saved["selected"]["typst"], "tools/typst/typst")
        record = maintenance.inventory(self.app)["by_name"]["typst"]
        self.assertTrue(record["retained"])
        self.assertTrue(record["applied_required"])
        self.assertTrue(record["installed"])
        self.assertEqual(record["source"], "private")
        # No feature or component was enabled by the independent install.
        loaded = renorm_config.load(self.app, self.catalog)
        self.assertFalse(loaded["features"]["document_preview"])
        self.assertFalse(loaded["languages"]["typst"]["lsp"])

        clean = maintenance.plan_clean(self.app)
        self.assertFalse(any(item["path"].endswith("tools/typst")
                             for item in clean["items"]))
        config["retain"] = []
        renorm_config.save(self.app, config)
        clean = maintenance.plan_clean(self.app)
        self.assertTrue(any(item["path"].endswith("tools/typst")
                            for item in clean["items"]))
        # Releasing retention does not uninstall immediately.
        self.assertTrue((self.app.RUNTIME_DATA / "tools/typst/typst").is_file())

    def test_retention_protects_declared_runtime_dependencies(self):
        config = self.catalog.default_config()
        config["retain"] = ["pyright"]
        config["preset"] = "custom"
        required = self.catalog.required_tools(config, "linux")
        self.assertTrue({"pyright", "node", "npm"} <= required)
        self.assertIn("Retained package runtime (Pyright)", self.catalog.tool_usage(config)["node"])
        config["retain"] = []
        required = self.catalog.required_tools(config, "linux")
        self.assertNotIn("node", required)
        self.assertNotIn("npm", required)

    def test_named_mason_without_declared_executable_is_not_ready(self):
        runtime = self.runtime()
        package = runtime / "mason/packages/ruff"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/ruff@0.17.6"}}))
        helper = package / "helper.sh"
        helper.write_text("#!/bin/sh\nexit 0\n")
        helper.chmod(0o755)
        record = maintenance.inventory(self.app)["by_name"]["ruff"]
        self.assertTrue(record["damaged"])
        self.assertFalse(record["installed"])
        self.assertIn("declared Mason executable is missing", record["error"])
        self.assertNotIn("helper.sh", str(record["path"]))

        declared = package / "ruff"
        declared.write_text("#!/bin/sh\nprintf 'ruff 0.17.6\\n'\n")
        declared.chmod(0o755)
        record = maintenance.inventory(self.app)["by_name"]["ruff"]
        self.assertTrue(record["installed"])
        self.assertFalse(record["damaged"])

    def test_missing_release_pin_is_repaired_by_redeploy(self):
        self.save_config("document_preview")
        self.selection({"typst": "tools/typst/typst"}, releases={})
        fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")

        def unpack(deps, name, target, archive=None):
            target.mkdir()
            path = target / name
            fake_tool(path)
            return path

        deps = self.deps()
        self.assertIn("typst", deps.release_refresh_names(
            deps.saved().get("selected") or {"typst": "tools/typst/typst"}))
        with patch.object(renorm_deps.Dependencies, "unpack", unpack), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.setup_runtime(
                deps, {"typst": self.app.RUNTIME_DATA / "tools/typst/typst"}, {},
                {"default": "private", "overrides": {"typst": "private"}}, False,
                mason_selection=[], refresh={"typst"})
        saved = self.deps().saved()
        self.assertIn("typst", saved["releases"])
        self.assertNotIn("typst", self.deps().release_refresh_names(saved["selected"]))
        record = maintenance.inventory(self.app)["by_name"]["typst"]
        self.assertFalse(record["needs_update"], record.get("refresh_reason"))

    def test_package_uninstall_plan_disables_components_and_removes_mason(self):
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("taplo")

        plan = maintenance.plan_package_uninstall(self.app, "taplo", config=config)
        self.assertEqual(plan["action"], "remove")
        self.assertFalse(plan["blockers"])
        self.assertEqual(plan["config"]["languages"]["toml"],
                         {"lsp": False, "formatter": False})
        labels = {item["label"] for item in plan["affected"]["components"]}
        self.assertEqual(labels, {"TOML LSP", "TOML FORMATTER"})
        self.assertEqual([item["kind"] for item in plan["remove"]], ["mason"])
        self.assertFalse(plan["remove"][0]["manual"])

        def fake_plan(options, refresh=(), refresh_shared=()):
            options.mason_selection = []
            return self.deps(), {}, {}, {"default": "auto", "overrides": {}}

        with patch.object(self.app, "dependency_plan", fake_plan), \
                patch.object(maintenance, "_package_install_signature",
                             return_value=plan["install_signature"]), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            maintenance.apply_package_uninstall(self.app, plan)
        self.assertFalse(package.exists())
        self.assertFalse((self.app.RUNTIME_DATA / "mason/bin/taplo").exists())
        self.assertEqual(renorm_config.load(self.app, self.catalog)["languages"]["toml"],
                         {"lsp": False, "formatter": False})
        self.assertEqual(self.deps().records.get("mason"), {})
        self.assertEqual((self.app.RUNTIME_DATA / "mason-selected.txt").read_text(), "")
        self.assertFalse((self.app.STATE / "package-transaction.json").exists())

    def test_package_uninstall_rolls_back_files_and_configuration(self):
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("taplo")
        plan = maintenance.plan_package_uninstall(self.app, "taplo", config=config)

        def fake_plan(options, refresh=(), refresh_shared=()):
            options.mason_selection = []
            return self.deps(), {}, {}, {"default": "auto", "overrides": {}}

        def fail(*args, **kwargs):
            raise RuntimeError("runtime swap failed")

        with patch.object(self.app, "dependency_plan", fake_plan), \
                patch.object(self.app, "setup_runtime", fail):
            with self.assertRaises(RuntimeError):
                maintenance.apply_package_uninstall(self.app, plan)
        self.assertTrue(package.is_dir())
        self.assertTrue((self.app.RUNTIME_DATA / "mason/bin/taplo").is_symlink())
        self.assertEqual(renorm_config.load(self.app, self.catalog)["languages"]["toml"],
                         {"lsp": True, "formatter": True})
        self.assertFalse((self.app.STATE / "package-transaction.json").exists())

    def test_manual_mason_uninstall_requires_explicit_plan_and_disables_components(self):
        config = self.save_config()
        config["languages"]["markdown"] = {"lsp": True, "formatter": False, "linter": False}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package, _receipt = self.receipt("marksman", "2026-02-08")
        executable = package / "marksman"
        executable.write_text("#!/bin/sh\nprintf 'marksman 2026-02-08\\n'\n")
        executable.chmod(0o755)

        plan = maintenance.plan_package_uninstall(self.app, "marksman", config=config)
        self.assertEqual([item["kind"] for item in plan["remove"]], ["mason"])
        self.assertTrue(plan["remove"][0]["manual"])
        self.assertEqual(plan["config"]["languages"]["markdown"]["lsp"], False)
        self.assertEqual(plan["affected"]["components"][0]["label"], "Markdown LSP")

    def test_package_uninstall_reports_disabled_dependents_without_touching_them(self):
        config = self.save_config()
        config["languages"]["typst"] = {"lsp": False, "formatter": False, "compiler": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        fake_tool(self.runtime() / "tools/typst/typst")
        self.selection({"typst": "tools/typst/typst"})

        plan = maintenance.plan_package_uninstall(self.app, "typst", config=config)
        self.assertEqual(plan["errors"], [])
        features = {item["id"]: item for item in plan["affected"]["features"]}
        self.assertTrue(features["typst_static_preview"]["enabled_applied"] is False)
        self.assertTrue(features["typst_static_preview"]["enabled_staged"] is False)
        self.assertTrue(features["document_preview"]["enabled_applied"] is False)
        components = {(item["language"], item["role"]): item
                      for item in plan["affected"]["components"]}
        self.assertTrue(components[("typst", "compiler")]["enabled_applied"])
        self.assertTrue(components[("typst", "compiler")]["enabled_staged"])
        self.assertFalse(plan["config"]["languages"]["typst"]["compiler"])
        self.assertFalse(plan["config"]["features"]["typst_static_preview"])
        self.assertFalse(plan["config"]["features"]["document_preview"])
        self.assertIn(("typst", "compiler"), {
            (item["language"], item["role"]) for item in plan["changes"]["components"]})

    def test_taplo_uninstall_can_switch_to_existing_shared_provider(self):
        original_init = renorm_config.Catalog.__init__

        def core_fzf(instance, root):
            original_init(instance, root)
            instance.core = [name for name in instance.core if name == "fzf"]

        self.fake_fzf()
        self.selection({"fzf": "tools/fzf/fzf"}, releases={})
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("taplo")
        shared = self.app.ENTRY.parent / "taplo"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text("#!/bin/sh\nprintf 'taplo 0.10.0\\n'\n")
        shared.chmod(0o755)

        with patch.object(renorm_config.Catalog, "__init__", core_fzf):
            plan = maintenance.plan_package_uninstall(
                self.app, "taplo", config=config, switch="shared")
        self.assertFalse(plan["errors"])
        self.assertEqual(plan["action"], "switch")
        self.assertEqual(plan["config"]["dependencies"]["overrides"]["taplo"], "shared")
        self.assertEqual(plan["config"]["languages"]["toml"],
                         {"lsp": True, "formatter": True})
        self.assertEqual([(item["kind"], item["name"]) for item in plan["remove"]],
                         [("mason", "taplo")])
        providers, blockers = maintenance.package_provider_plan(self.app, plan["config"])
        self.assertFalse(blockers)
        self.assertEqual(providers.get("taplo"), "shared")
        self.assertTrue(shared.is_file())

        with patch.object(renorm_config.Catalog, "__init__", core_fzf), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            maintenance.apply_package_uninstall(self.app, plan)
        loaded = renorm_config.load(self.app, self.catalog)
        self.assertEqual(loaded["dependencies"]["overrides"]["taplo"], "shared")
        self.assertEqual(loaded["languages"]["toml"],
                         {"lsp": True, "formatter": True})
        self.assertFalse(package.exists())
        self.assertTrue(shared.is_file())
        saved = self.deps().saved()
        self.assertEqual(saved["selected"]["taplo"], str(shared))
        self.assertIn("taplo 0.10.0", subprocess.check_output(
            [saved["selected"]["taplo"]], text=True,
            env={**os.environ, "PATH": f"{self.app.ENTRY.parent}:/usr/bin:/bin"}))
        self.assertNotIn("taplo", self.deps().mason_selection() or [])
        self.assertNotIn("taplo", self.deps().records.get("mason") or {})

    def test_clangd_switch_rechecks_the_reviewed_binary_and_restores_the_owned_package(self):
        config = self.catalog.preset_config("minimal")
        config["languages"]["c"] = {"lsp": True, "formatter": True}
        renorm_config.save(self.app, config)
        package = self.owned_mason("clangd", "23.1.0")
        link = self.app.RUNTIME_DATA / "mason/bin/clangd"
        receipt = package / "mason-receipt.json"
        before = receipt.read_bytes()
        owner = self.deps().mason_record("clangd")
        external = self.base / "non path/clangd-22"

        def write_external(version):
            external.parent.mkdir(exist_ok=True)
            external.write_text(
                '#!/bin/sh\ncase "$1" in\n'
                f' --version) echo "Ubuntu clangd version {version}" ;;\n'
                ' --check=*) echo "All checks completed, 0 errors" ;;\n'
                ' *) exit 1 ;;\nesac\n')
            external.chmod(0o755)

        write_external("22.1.0")
        with patch.object(Catalog, "required_tools", return_value={"clangd"}), \
                patch.object(renorm_deps.Dependencies, "_clangd_paths", return_value=[external]):
            self.app.setup_runtime(self.deps(), {}, {}, config["dependencies"], True,
                                   mason_selection=["clangd"])
            wrapper = self.app.RUNTIME_DATA / "commands/clangd"
            self.assertIn("23.1.0", subprocess.check_output([wrapper, "--version"], text=True))
            backup = link.rename(link.with_name("clangd-fixture"))
            try:
                self.assertEqual(subprocess.run([wrapper, "--version"], capture_output=True).returncode, 127)
            finally:
                backup.rename(link)
            review = lambda: maintenance.plan_package_uninstall(self.app, "clangd", config=config, switch="shared")
            plan = review()
            self.assertEqual(plan["errors"], [])
            self.assertEqual(plan["blockers"], [])
            self.assertEqual([item["name"] for item in plan["remove"]], ["clangd"])
            self.assertEqual(plan["install_signature"]["clangd"][0], str(external))
            write_external("22.2.0")
            with self.assertRaisesRegex(RuntimeError, "changed after Review"):
                maintenance.apply_package_uninstall(self.app, plan)
            self.assertEqual(receipt.read_bytes(), before)
            self.assertTrue(link.is_file())
            self.assertEqual(self.deps().mason_record("clangd"), owner)

            plan = review()
            with patch.object(sys.stdin, "isatty", return_value=True), \
                    patch("builtins.input", side_effect=AssertionError("Apply already approved")), \
                    patch.object(self.app, "editor_check", side_effect=RuntimeError("fixture failure")), \
                    self.assertRaisesRegex(RuntimeError, "fixture failure"):
                maintenance.apply_package_uninstall(self.app, plan)
            self.assertEqual(receipt.read_bytes(), before)
            self.assertEqual(self.deps().mason_record("clangd"), owner)

            deps = self.deps()
            del deps.records["mason"]["clangd"]
            deps.store()
            self.assertEqual(review()["remove"], [])
            deps.records["mason"]["clangd"] = owner
            deps.store()
            maintenance.apply_package_uninstall(self.app, review())

            self.assertFalse(package.exists())
            self.assertIsNone(self.deps().mason_record("clangd"))
            self.assertEqual(self.deps().saved()["selected"]["clangd"], str(external))
            self.assertEqual(subprocess.check_output(
                [self.app.RUNTIME_DATA / "commands/clangd", "--version"], text=True).strip(),
                "Ubuntu clangd version 22.2.0")
            self.assertTrue(external.is_file())

            write_external("20.1.0")
            self.assertEqual(self.deps().mason_provider("clangd", "auto", stable=True)["provider"],
                             "unavailable")
            options = maintenance._install_options(renorm_config.load(self.app, self.catalog), dry_run=True)
            self.app.install(options)
            self.assertTrue(any("missing or incompatible" in blocker for blocker in options.plan_blockers))

    def test_private_release_switch_to_shared_keeps_new_provider_records(self):
        original_init = renorm_config.Catalog.__init__

        def core_fzf(instance, root):
            original_init(instance, root)
            instance.core = [name for name in instance.core if name == "fzf"]

        self.fake_fzf()
        self.selection({"fzf": "tools/fzf/fzf"}, releases={})
        config = self.catalog.default_config()
        config["retain"] = ["typst"]
        config["dependencies"]["overrides"]["typst"] = "private"
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        archives, _deps = self.release_archive("typst")
        options = maintenance._install_options(
            config, archives=archives, pilot=True)
        options.full_scan = False
        with patch.object(renorm_config.Catalog, "__init__", core_fzf), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.install(options)
        private = self.app.RUNTIME_DATA / "tools/typst/typst"
        self.assertTrue(private.is_file())
        shared = self.app.ENTRY.parent / "typst"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text("#!/bin/sh\n"
                          "case \"$1\" in\n"
                          "  compile)\n"
                          "    if [ \"$2\" = \"--help\" ]; then printf '%s\\n' '--root'; else\n"
                          "      out=\"$5\"; [ -n \"$out\" ] && printf '%%PDF-1.4\\n' > \"$out\"\n"
                          "    fi ;;\n"
                          "  --version) printf '%s\\n' 'typst 0.15.1' ;;\n"
                          "  *) printf '%s\\n' 'typst 0.15.1' ;;\n"
                          "esac\n")
        shared.chmod(0o755)

        path = f"{self.app.ENTRY.parent}:/usr/bin:/bin"
        with patch.dict(os.environ, {"PATH": path}), \
                patch.object(renorm_config.Catalog, "__init__", core_fzf):
            plan = maintenance.plan_package_uninstall(
                self.app, "typst", config=renorm_config.load(self.app, self.catalog),
                switch="shared")
        self.assertFalse(plan["errors"], plan["errors"])
        self.assertFalse(plan["blockers"], plan["blockers"] + [plan.get("plan_output", "")])
        self.assertEqual(plan["action"], "switch")
        self.assertEqual([(item["kind"], item["name"]) for item in plan["remove"]],
                         [("private", "typst")])
        with patch.dict(os.environ, {"PATH": path}), \
                patch.object(renorm_config.Catalog, "__init__", core_fzf), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            maintenance.apply_package_uninstall(self.app, plan)
        saved = self.deps().saved()
        self.assertEqual(saved["selected"]["typst"], str(shared))
        self.assertIn("typst 0.15.1", subprocess.check_output(
            [saved["selected"]["typst"], "--version"], text=True,
            env={**os.environ, "PATH": f"{self.app.ENTRY.parent}:/usr/bin:/bin"}))
        self.assertNotIn("typst", saved["releases"])
        self.assertFalse(private.exists())
        self.assertTrue(shared.is_file())
        loaded = renorm_config.load(self.app, self.catalog)
        self.assertEqual(loaded["dependencies"]["overrides"]["typst"], "shared")
        self.assertEqual(loaded["retain"], ["typst"])
        self.assertFalse(loaded["features"]["document_preview"])
        self.assertTrue(maintenance.inventory(self.app)["by_name"]["typst"]["policy_satisfied"])

    def test_optional_runtime_uninstall_cascades_to_real_dependents(self):
        config = self.save_config()
        config["languages"]["python"] = {"lsp": True, "formatter": False, "linter": False}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("pyright", "1.1.414")
        (package / "pyright").write_text("#!/bin/sh\nprintf 'pyright 1.1.414\\n'\n")
        (package / "pyright").chmod(0o755)
        external = fake_tool(self.app.ENTRY.parent / "node", "node", "v22.0.0")
        plan = maintenance.plan_package_uninstall(self.app, "node", config=config)
        self.assertTrue(plan["external"])
        self.assertEqual(plan["dependents"], ["pyright"])
        self.assertEqual(plan["remove"], [])
        self.assertEqual(plan["config"]["languages"]["python"]["lsp"], False)
        labels = {item["label"] for item in plan["affected"]["components"]}
        self.assertIn("Python LSP", labels)
        self.assertTrue(external.is_file())

    def test_owned_optional_runtime_uninstall_removes_transitive_packages(self):
        original = renorm_deps.Dependencies.__init__

        def with_node_release(instance, app):
            original(instance, app)
            instance.releases["node"] = {
                "name": "node", "url": "https://example.invalid/node.tar.gz",
                "sha256": "0" * 64, "members": ["node"]}

        config = self.save_config()
        config["languages"]["python"] = {"lsp": True, "formatter": False, "linter": False}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        node = fake_tool(self.app.RUNTIME_DATA / "tools/node/node", "node", "v22.0.0")
        self.selection({"node": "tools/node/node"})
        package = self.owned_mason("pyright", "1.1.414")
        (package / "pyright").write_text("#!/bin/sh\nprintf 'pyright 1.1.414\\n'\n")
        (package / "pyright").chmod(0o755)

        with patch.object(renorm_deps.Dependencies, "__init__", with_node_release):
            plan = maintenance.plan_package_uninstall(self.app, "node", config=config)
            self.assertFalse(plan["external"])
            self.assertEqual(plan["dependents"], ["pyright"])
            kinds = {(item["kind"], item["name"]) for item in plan["remove"]}
            self.assertEqual(kinds, {("private", "node"), ("mason", "pyright")})
            self.assertEqual(plan["config"]["languages"]["python"]["lsp"], False)
            self.assertFalse(plan["errors"])

            def fake_plan(options, refresh=(), refresh_shared=()):
                options.mason_selection = []
                return self.deps(), {}, {}, {"default": "auto", "overrides": {}}

            with patch.object(self.app, "dependency_plan", fake_plan), \
                    patch.object(maintenance, "_package_install_signature",
                                 return_value=plan["install_signature"]), \
                    patch.object(self.app, "install_lazy", lambda runtime: None), \
                    patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
                maintenance.apply_package_uninstall(self.app, plan)
        self.assertFalse(node.exists())
        self.assertFalse(package.exists())

    def package_uninstall_fixture(self):
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("taplo")
        plan = maintenance.plan_package_uninstall(self.app, "taplo", config=config)
        self.assertFalse(plan["errors"])
        base = maintenance._config_digest_value(renorm_config.snapshot(self.app))
        target_config = renorm_config.Catalog(self.app.ROOT).normalized(plan["config"])
        target = hashlib.sha256(
            (json.dumps(target_config, indent=2) + "\n").encode()).hexdigest()
        return config, package, plan, base, target

    def stage_taplo_removal(self, plan, base, target):
        removals = plan["remove"]
        return maintenance._stage_package_removals(
            self.app, removals, base=base, target=target,
            shared=[], private=[], mason=["taplo"])

    def test_partial_stage_failure_restores_what_was_moved(self):
        _config, package, plan, base, target = self.package_uninstall_fixture()
        real_rename = Path.rename
        moved = {"count": 0}

        def flaky(self, destination):
            destination = Path(destination)
            if destination.parent.name.startswith(maintenance.PACKAGE_TRANSACTION_PREFIX):
                moved["count"] += 1
                if moved["count"] == 2:
                    raise OSError("injected staging failure")
            return real_rename(self, destination)

        with patch.object(Path, "rename", flaky):
            with self.assertRaisesRegex(OSError, "injected staging failure"):
                self.stage_taplo_removal(plan, base, target)
        self.assertTrue(package.is_dir())
        self.assertTrue((self.app.RUNTIME_DATA / "mason/bin/taplo").is_symlink())
        self.assertFalse(maintenance._package_journal(self.app).exists())
        self.assertEqual(list(self.app.DATA.glob(maintenance.PACKAGE_TRANSACTION_PREFIX + "*")), [])

    def test_restore_rename_failure_keeps_backup_and_journal(self):
        _config, package, plan, base, target = self.package_uninstall_fixture()
        data = self.stage_taplo_removal(plan, base, target)
        journal = maintenance._package_journal(self.app)
        root = Path(data["root"])
        backup = Path(data["entries"][-1]["backup"])
        self.assertTrue(backup.exists() or backup.is_symlink())

        real_rename = Path.rename
        calls = {"count": 0}

        def flaky(self, destination):
            calls["count"] += 1
            if calls["count"] == 1:
                raise OSError("injected restore failure")
            return real_rename(self, destination)

        with patch.object(Path, "rename", flaky):
            with self.assertRaisesRegex(RuntimeError, "backups and the journal were preserved"):
                maintenance._restore_package_entries(self.app, data)
        self.assertTrue(journal.is_file())
        self.assertTrue(root.is_dir())
        self.assertTrue(backup.exists() or backup.is_symlink())
        self.assertFalse(package.exists())

        maintenance._recover_package_transaction(self.app)
        self.assertTrue(package.is_dir())
        self.assertFalse(journal.exists())

    def test_interrupted_before_and_after_install_commit(self):
        _config, package, plan, base, target = self.package_uninstall_fixture()
        self.stage_taplo_removal(plan, base, target)
        maintenance._recover_package_transaction(self.app)
        self.assertTrue(package.is_dir())
        self.assertFalse(maintenance._package_journal(self.app).exists())

        data = self.stage_taplo_removal(plan, base, target)
        data["state"] = "installing"
        maintenance._write_package_journal(self.app, data)
        maintenance._recover_package_transaction(self.app)
        self.assertTrue(package.is_dir())
        self.assertFalse(maintenance._package_journal(self.app).exists())

        data = self.stage_taplo_removal(plan, base, target)
        renorm_config.save(self.app, plan["config"])
        data["state"] = "installing"
        maintenance._write_package_journal(self.app, data)
        token = {"version": 1, "state": "installing", "base": base,
                 "target": target, "txid": data["txid"], "manifest": None}
        maintenance._write_package_token(self.app, token)
        with self.assertRaisesRegex(RuntimeError, "Cannot prove"):
            maintenance._recover_package_transaction(self.app)
        self.assertFalse(package.exists())
        self.assertTrue(maintenance._package_journal(self.app).exists())
        self.assertTrue(maintenance._package_token(self.app).exists())

        token["state"] = "committed"
        maintenance._write_package_token(self.app, token)
        maintenance._recover_package_transaction(self.app)
        self.assertFalse(package.exists())
        self.assertFalse(maintenance._package_journal(self.app).exists())
        self.assertFalse(maintenance._package_token(self.app).exists())

    def test_corrupt_or_unfinished_journal_blocks_other_maintenance(self):
        journal = maintenance._package_journal(self.app)
        journal.write_text("{not valid json")
        with self.assertRaisesRegex(RuntimeError, "unreadable"):
            with maintenance.locked(self.app):
                pass
        self.assertTrue(journal.is_file())
        self.assertEqual(journal.read_text(), "{not valid json")

    def test_installer_committed_then_interrupted_finalizes_from_evidence(self):
        _config, package, plan, base, target = self.package_uninstall_fixture()
        data = self.stage_taplo_removal(plan, base, target)
        data["state"] = "installing"
        maintenance._write_package_journal(self.app, data)

        def committed_then_interrupt(options):
            journal = maintenance._read_package_journal(self.app)
            maintenance._write_package_token(self.app, {
                "version": 1, "state": "committed", "base": base,
                "target": target, "txid": journal["txid"], "manifest": None})
            raise KeyboardInterrupt("injected interruption after commit")

        with patch.object(maintenance, "_package_install_signature",
                          return_value=plan.get("install_signature")), \
                patch.object(self.app, "install", committed_then_interrupt):
            with self.assertRaises(KeyboardInterrupt):
                maintenance.apply_package_uninstall(self.app, plan)
        self.assertFalse(package.exists())
        self.assertFalse(maintenance._package_journal(self.app).exists())
        self.assertFalse(maintenance._package_token(self.app).exists())
        self.assertFalse(Path(data["root"]).exists())

    def test_installer_rollback_failure_preserves_token_and_journal(self):
        original_init = renorm_config.Catalog.__init__

        def core_fzf(instance, root):
            original_init(instance, root)
            instance.core = [name for name in instance.core if name == "fzf"]

        self.fake_fzf()
        self.selection({"fzf": "tools/fzf/fzf"}, releases={})
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("taplo")
        with patch.object(renorm_config.Catalog, "__init__", core_fzf):
            plan = maintenance.plan_package_uninstall(self.app, "taplo", config=config)
        self.assertFalse(plan["errors"], plan["errors"])

        with patch.object(renorm_deps.Dependencies, "sync_mason_records",
                          side_effect=RuntimeError("injected commit failure")), \
                patch.object(renorm_config, "restore",
                             side_effect=RuntimeError("injected rollback failure")), \
                patch.object(renorm_config.Catalog, "__init__", core_fzf), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            with self.assertRaisesRegex(RuntimeError, "automatic recovery was blocked"):
                maintenance.apply_package_uninstall(self.app, plan)
        self.assertFalse(package.exists())
        journal = maintenance._package_journal(self.app)
        token = maintenance._package_token(self.app)
        self.assertTrue(journal.is_file())
        self.assertTrue(token.is_file())
        self.assertEqual(json.loads(token.read_text())["state"], "rollback-failed")
        self.assertEqual(json.loads(journal.read_text())["state"], "installing")
        self.assertTrue(Path(json.loads(journal.read_text())["root"]).is_dir())

    def test_install_token_from_another_transaction_blocks_recovery(self):
        _config, package, plan, base, target = self.package_uninstall_fixture()
        data = self.stage_taplo_removal(plan, base, target)
        data["state"] = "installing"
        maintenance._write_package_journal(self.app, data)
        maintenance._write_package_token(self.app, {
            "version": 1, "state": "committed", "base": base,
            "target": target, "txid": "0" * 32, "manifest": None})
        with self.assertRaisesRegex(RuntimeError, "does not belong"):
            maintenance._recover_package_transaction(self.app)
        self.assertFalse(package.exists())
        self.assertTrue(maintenance._package_journal(self.app).exists())
        self.assertTrue(maintenance._package_token(self.app).exists())
        self.assertTrue(Path(data["root"]).is_dir())

    def test_installed_journal_refuses_a_foreign_token_during_discard(self):
        _config, package, plan, base, target = self.package_uninstall_fixture()
        data = self.stage_taplo_removal(plan, base, target)
        data["state"] = "installed"
        maintenance._write_package_journal(self.app, data)
        maintenance._write_package_token(self.app, {
            "version": 1, "state": "committed", "base": base,
            "target": target, "txid": "0" * 32, "manifest": None})
        with self.assertRaisesRegex(RuntimeError, "does not belong"):
            maintenance._recover_package_transaction(self.app)
        self.assertFalse(package.exists())
        self.assertTrue(maintenance._package_journal(self.app).exists())
        self.assertTrue(maintenance._package_token(self.app).exists())
        self.assertTrue(Path(data["root"]).is_dir())

    def test_recovery_validates_identity_before_shared_cleanup(self):
        for state in ("installed", "cleanup"):
            with self.subTest(state=state):
                self.save_config()
                self.selection({})
                deps = self.deps()

                def unpack(instance, name, target, archive=None):
                    target.mkdir()
                    return fake_tool(target / name)

                with patch.object(renorm_deps.Dependencies, "unpack", unpack):
                    link = deps.publish("typst")
                base = maintenance._config_digest_value(renorm_config.snapshot(self.app))
                txid = ("a" if state == "installed" else "b") * 32
                root = self.app.DATA / f"{maintenance.PACKAGE_TRANSACTION_PREFIX}{txid}"
                root.mkdir(parents=True)
                data = {
                    "version": maintenance.PACKAGE_JOURNAL_VERSION, "state": state,
                    "txid": txid, "root": str(root), "base": base, "target": base,
                    "entries": [], "shared": ["typst"], "private": [], "mason": [],
                    "shared_refs": maintenance._shared_references(
                        self.app, renorm_deps.Dependencies(self.app), ["typst"]),
                    "shared_done": [],
                }
                maintenance._write_package_journal(self.app, data)
                maintenance._write_package_token(self.app, {
                    "version": 1, "state": "committed", "base": base,
                    "target": base, "txid": "c" * 32, "manifest": None})
                with patch.object(renorm_deps.Dependencies, "remove_shared_bundle",
                                  side_effect=AssertionError("cleanup ran before identity validation")):
                    with self.assertRaisesRegex(RuntimeError, "does not belong"):
                        maintenance._recover_package_transaction(self.app)
                self.assertTrue(link.is_symlink())
                self.assertIn("typst", self.deps().records.get("files", {}))
                self.assertEqual(json.loads(
                    maintenance._package_journal(self.app).read_text())["state"], state)
                self.assertTrue(maintenance._package_token(self.app).exists())
                self.assertTrue(root.is_dir())
                maintenance._remove_package_token(self.app)
                maintenance._package_journal(self.app).unlink()
                self.deps().remove_shared_bundle("typst")
                root.rmdir()

    def test_shared_cleanup_refuses_a_replaced_bundle(self):
        self.save_config()
        self.selection({})
        deps = self.deps()

        def unpack(instance, name, target, archive=None):
            target.mkdir()
            return fake_tool(target / name)

        with patch.object(renorm_deps.Dependencies, "unpack", unpack):
            link = deps.publish("typst")
        base = maintenance._config_digest_value(renorm_config.snapshot(self.app))
        root = self.app.DATA / f"{maintenance.PACKAGE_TRANSACTION_PREFIX}shared-changed"
        root.mkdir(parents=True)
        data = {
            "version": maintenance.PACKAGE_JOURNAL_VERSION,
            "state": "installed", "root": str(root), "base": base, "target": base,
            "entries": [], "shared": ["typst"], "private": [], "mason": [],
            "shared_refs": maintenance._shared_references(
                self.app, renorm_deps.Dependencies(self.app), ["typst"]),
            "shared_done": [],
        }
        maintenance._write_package_journal(self.app, data)
        deps.remove_shared_bundle("typst")
        with patch.object(renorm_deps.Dependencies, "unpack", unpack):
            replacement = deps.publish("typst")
        self.assertTrue(replacement.is_symlink())

        with self.assertRaisesRegex(RuntimeError, "no longer matches the reviewed bundle"):
            maintenance._recover_package_transaction(self.app)
        self.assertTrue(replacement.is_symlink())
        self.assertTrue(maintenance._package_journal(self.app).exists())
        self.assertIn("typst", self.deps().records.get("files", {}))

    def test_legacy_shared_cleanup_without_identity_is_preserved(self):
        self.save_config()
        self.selection({})
        deps = self.deps()

        def unpack(instance, name, target, archive=None):
            target.mkdir()
            return fake_tool(target / name)

        with patch.object(renorm_deps.Dependencies, "unpack", unpack):
            deps.publish("typst")
        base = maintenance._config_digest_value(renorm_config.snapshot(self.app))
        root = self.app.DATA / f"{maintenance.PACKAGE_TRANSACTION_PREFIX}legacy-shared"
        root.mkdir(parents=True)
        reference = maintenance._shared_references(
            self.app, renorm_deps.Dependencies(self.app), ["typst"])["typst"]
        reference.pop("identity")
        data = {
            "version": maintenance.PACKAGE_JOURNAL_VERSION,
            "state": "installed", "root": str(root), "base": base, "target": base,
            "entries": [], "shared": ["typst"], "private": [], "mason": [],
            "shared_refs": {"typst": reference}, "shared_done": [],
        }
        maintenance._write_package_journal(self.app, data)

        with self.assertRaisesRegex(RuntimeError, "no content identity"):
            maintenance._recover_package_transaction(self.app)
        self.assertIn("typst", self.deps().records.get("files", {}))
        self.assertTrue((self.app.ENTRY.parent / "typst").is_symlink())
        self.assertTrue(maintenance._package_journal(self.app).exists())

    def test_shared_cleanup_failure_is_retryable_and_not_rolled_back(self):
        self.save_config()
        self.selection({})
        deps = self.deps()

        def unpack(instance, name, target, archive=None):
            target.mkdir()
            return fake_tool(target / name)

        with patch.object(renorm_deps.Dependencies, "unpack", unpack):
            link = deps.publish("typst")
        base = maintenance._config_digest_value(renorm_config.snapshot(self.app))
        root = self.app.DATA / f"{maintenance.PACKAGE_TRANSACTION_PREFIX}shared-test"
        root.mkdir(parents=True)
        data = {
            "version": maintenance.PACKAGE_JOURNAL_VERSION,
            "state": "installed",
            "root": str(root), "base": base, "target": base,
            "entries": [], "shared": ["typst"], "private": [], "mason": [],
            "shared_refs": maintenance._shared_references(
                self.app, renorm_deps.Dependencies(self.app), ["typst"]),
            "shared_done": [],
        }
        maintenance._write_package_journal(self.app, data)
        with patch.object(renorm_deps.Dependencies, "remove_shared_bundle",
                          side_effect=RuntimeError("injected shared cleanup failure")):
            with self.assertRaisesRegex(RuntimeError, "partially completed"):
                maintenance._recover_package_transaction(self.app)
        saved = json.loads(maintenance._package_journal(self.app).read_text())
        self.assertEqual(saved["state"], "cleanup")
        self.assertTrue(root.is_dir())
        self.assertIn("injected shared cleanup failure", saved["errors"][0])
        self.assertTrue(link.is_symlink())

        maintenance._recover_package_transaction(self.app)
        self.assertFalse(maintenance._package_journal(self.app).exists())
        self.assertFalse(root.exists())
        self.assertFalse(link.is_symlink())
        self.assertNotIn("typst", self.deps().records.get("files", {}))

    def test_base_target_uninstall_uses_token_not_config_as_commit_evidence(self):
        config = self.save_config()
        package = self.owned_mason("taplo")
        plan = maintenance.plan_package_uninstall(self.app, "taplo", config=config)
        target_config = renorm_config.Catalog(self.app.ROOT).normalized(plan["config"])
        target = hashlib.sha256(
            (json.dumps(target_config, indent=2) + "\n").encode()).hexdigest()
        self.assertEqual(plan["base"], target)
        data = self.stage_taplo_removal(plan, plan["base"], target)
        data["state"] = "installing"
        maintenance._write_package_journal(self.app, data)
        maintenance._write_package_token(self.app, {
            "version": 1, "state": "installing", "base": plan["base"],
            "target": target, "txid": data["txid"], "manifest": None})
        with self.assertRaisesRegex(RuntimeError, "Cannot prove"):
            maintenance._recover_package_transaction(self.app)
        self.assertFalse(package.exists())
        self.assertTrue(maintenance._package_journal(self.app).exists())
        self.assertTrue(maintenance._package_token(self.app).exists())
        self.assertTrue(Path(data["root"]).is_dir())

        maintenance._remove_package_token(self.app)
        data["state"] = "staged"
        maintenance._write_package_journal(self.app, data)
        maintenance._recover_package_transaction(self.app)
        self.assertTrue(package.is_dir())
        self.assertFalse(maintenance._package_journal(self.app).exists())

    def test_shared_bundle_already_removed_does_not_block_committed_cleanup(self):
        self.save_config()
        self.selection({})
        deps = self.deps()

        def unpack(instance, name, target, archive=None):
            target.mkdir()
            return fake_tool(target / name)

        with patch.object(renorm_deps.Dependencies, "unpack", unpack):
            link = deps.publish("typst")
        base = maintenance._config_digest_value(renorm_config.snapshot(self.app))
        root = self.app.DATA / f"{maintenance.PACKAGE_TRANSACTION_PREFIX}shared-done"
        root.mkdir(parents=True)
        data = {
            "version": maintenance.PACKAGE_JOURNAL_VERSION,
            "state": "cleanup", "root": str(root), "base": base, "target": base,
            "entries": [], "shared": ["typst"], "private": [], "mason": [],
            "shared_refs": maintenance._shared_references(
                self.app, renorm_deps.Dependencies(self.app), ["typst"]),
            "shared_done": [],
        }
        maintenance._write_package_journal(self.app, data)
        deps.remove_shared_bundle("typst")
        self.assertFalse(link.is_symlink())
        maintenance._recover_package_transaction(self.app)
        self.assertFalse(maintenance._package_journal(self.app).exists())
        self.assertFalse(root.exists())

    def test_multiple_shared_bundles_retry_only_remaining_failure(self):
        self.save_config()
        self.selection({})
        deps = self.deps()

        def unpack(instance, name, target, archive=None):
            target.mkdir()
            return fake_tool(target / name)

        with patch.object(renorm_deps.Dependencies, "unpack", unpack):
            links = [deps.publish("typst"), deps.publish("pandoc")]
        base = maintenance._config_digest_value(renorm_config.snapshot(self.app))
        root = self.app.DATA / f"{maintenance.PACKAGE_TRANSACTION_PREFIX}shared-multi"
        root.mkdir(parents=True)
        names = ["pandoc", "typst"]
        data = {
            "version": maintenance.PACKAGE_JOURNAL_VERSION,
            "state": "installed", "root": str(root), "base": base, "target": base,
            "entries": [], "shared": names, "private": [], "mason": [],
            "shared_refs": maintenance._shared_references(
                self.app, renorm_deps.Dependencies(self.app), names),
            "shared_done": [],
        }
        maintenance._write_package_journal(self.app, data)
        real_remove = renorm_deps.Dependencies.remove_shared_bundle

        def flaky(instance, name):
            if name == "pandoc":
                raise RuntimeError("injected pandoc failure")
            return real_remove(instance, name)

        with patch.object(renorm_deps.Dependencies, "remove_shared_bundle", flaky):
            with self.assertRaisesRegex(RuntimeError, "partially completed"):
                maintenance._recover_package_transaction(self.app)
        saved = json.loads(maintenance._package_journal(self.app).read_text())
        self.assertEqual(saved["state"], "cleanup")
        self.assertEqual(saved["shared_done"], ["typst"])
        self.assertFalse(links[0].is_symlink())
        self.assertTrue(links[1].is_symlink())

        maintenance._recover_package_transaction(self.app)
        self.assertFalse(links[0].is_symlink())
        self.assertFalse(maintenance._package_journal(self.app).exists())
        self.assertNotIn("typst", self.deps().records.get("files", {}))
        self.assertNotIn("pandoc", self.deps().records.get("files", {}))

    def test_committed_journal_with_deleted_backups_is_repeatable(self):
        base = maintenance._config_digest_value(renorm_config.snapshot(self.app))
        root = self.app.DATA / f"{maintenance.PACKAGE_TRANSACTION_PREFIX}committed"
        original = self.app.RUNTIME_DATA / "mason/bin/taplo"
        data = {
            "version": maintenance.PACKAGE_JOURNAL_VERSION,
            "state": "committed", "root": str(root), "base": base, "target": base,
            "entries": [{"path": str(original), "backup": str(root / "0-taplo"),
                         "name": "taplo", "kind": "mason"}],
            "shared": [], "shared_done": [], "shared_refs": {},
            "private": [], "mason": ["taplo"],
        }
        maintenance._write_package_journal(self.app, data)
        maintenance._recover_package_transaction(self.app)
        self.assertFalse(maintenance._package_journal(self.app).exists())
        self.assertFalse(root.exists())

    def test_package_uninstall_rolls_back_real_installer_boundary_failures(self):
        original_init = renorm_config.Catalog.__init__

        def core_fzf(instance, root):
            original_init(instance, root)
            instance.core = [name for name in instance.core if name == "fzf"]

        self.fake_fzf()
        self.selection({"fzf": "tools/fzf/fzf"}, releases={})
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("taplo")
        with patch.object(renorm_config.Catalog, "__init__", core_fzf):
            plan = maintenance.plan_package_uninstall(self.app, "taplo", config=config)
        self.assertFalse(plan["errors"], plan["errors"])

        failures = [
            patch.object(renorm_config, "save",
                         side_effect=OSError("injected config commit failure")),
            patch.object(renorm_deps.Dependencies, "sync_mason_records",
                         side_effect=RuntimeError("injected ownership failure")),
        ]
        for failure in failures:
            with failure, \
                    patch.object(renorm_config.Catalog, "__init__", core_fzf), \
                    patch.object(self.app, "install_lazy", lambda runtime: None), \
                    patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
                with self.assertRaises((OSError, RuntimeError)):
                    maintenance.apply_package_uninstall(self.app, plan)
            self.assertTrue(package.is_dir())
            self.assertTrue((self.app.RUNTIME_DATA / "mason/bin/taplo").is_symlink())
            self.assertEqual(renorm_config.load(self.app, self.catalog)["languages"]["toml"],
                             {"lsp": True, "formatter": True})
            self.assertFalse(maintenance._package_journal(self.app).exists())
            self.assertFalse(maintenance._package_token(self.app).exists())

    def test_installer_commit_before_journal_update_is_recovered(self):
        original_init = renorm_config.Catalog.__init__

        def core_fzf(instance, root):
            original_init(instance, root)
            instance.core = [name for name in instance.core if name == "fzf"]

        self.fake_fzf()
        self.selection({"fzf": "tools/fzf/fzf"}, releases={})
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("taplo")
        with patch.object(renorm_config.Catalog, "__init__", core_fzf):
            plan = maintenance.plan_package_uninstall(self.app, "taplo", config=config)
        real_write = maintenance._write_package_journal

        def interrupted(app, data):
            if data.get("state") == "installed":
                raise OSError("injected interruption before journal update")
            return real_write(app, data)

        with patch.object(renorm_config.Catalog, "__init__", core_fzf), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None), \
                patch.object(maintenance, "_write_package_journal", interrupted):
            with self.assertRaisesRegex(OSError, "injected interruption"):
                maintenance.apply_package_uninstall(self.app, plan)
        self.assertFalse(package.exists())
        self.assertTrue(maintenance._package_journal(self.app).exists())
        self.assertTrue(maintenance._package_token(self.app).exists())

        maintenance._recover_package_transaction(self.app)
        self.assertFalse(package.exists())
        self.assertFalse(maintenance._package_journal(self.app).exists())
        self.assertFalse(maintenance._package_token(self.app).exists())
        self.assertEqual(renorm_config.load(self.app, self.catalog)["languages"]["toml"],
                         {"lsp": False, "formatter": False})

    def test_package_uninstall_restores_stage_when_install_plan_changes(self):
        original_init = renorm_config.Catalog.__init__

        def core_fzf(instance, root):
            original_init(instance, root)
            instance.core = [name for name in instance.core if name == "fzf"]

        self.fake_fzf()
        self.selection({"fzf": "tools/fzf/fzf"}, releases={})
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("taplo")
        shared = self.app.ENTRY.parent / "taplo"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text("#!/bin/sh\nprintf 'taplo 0.10.0\\n'\n")
        shared.chmod(0o755)
        with patch.object(renorm_config.Catalog, "__init__", core_fzf):
            plan = maintenance.plan_package_uninstall(
                self.app, "taplo", config=config, switch="shared")
        self.assertFalse(plan["errors"])
        shared.unlink()
        with patch.object(renorm_config.Catalog, "__init__", core_fzf), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            with self.assertRaisesRegex(RuntimeError, "plan changed|could not be revalidated"):
                maintenance.apply_package_uninstall(self.app, plan)
        self.assertTrue(package.is_dir())
        self.assertFalse(maintenance._package_journal(self.app).exists())
        self.assertEqual(renorm_config.load(self.app, self.catalog)["languages"]["toml"],
                         {"lsp": True, "formatter": True})

    def test_package_uninstall_rejects_config_changed_after_review(self):
        config, package, plan, _base, _target = self.package_uninstall_fixture()
        changed = renorm_config.load(self.app, self.catalog)
        changed["retain"] = ["typst"]
        renorm_config.save(self.app, changed)
        with self.assertRaisesRegex(RuntimeError, "Configuration changed"):
            maintenance.apply_package_uninstall(self.app, plan)
        self.assertTrue(package.is_dir())
        self.assertFalse(maintenance._package_journal(self.app).exists())

    def test_package_removal_rejects_symlinked_parents_and_outside_journal_paths(self):
        runtime = self.runtime()
        (runtime / "tools/typst").mkdir(parents=True)
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "typst").write_text("#!/bin/sh\n")
        (runtime / "commands").symlink_to(outside)
        with self.assertRaisesRegex(RuntimeError, "symlink|escapes the runtime"):
            maintenance._validate_package_removals(
                self.app, [{"name": "typst", "kind": "private"}])

        root = self.app.DATA / f"{maintenance.PACKAGE_TRANSACTION_PREFIX}outside-test"
        root.mkdir()
        backup = root / "0-typst"
        backup.write_text("#!/bin/sh\n")
        data = {
            "version": maintenance.PACKAGE_JOURNAL_VERSION,
            "state": "staged", "root": str(root),
            "base": None, "target": None,
            "entries": [{"path": str(outside / "typst"), "backup": str(backup),
                         "name": "typst", "kind": "private"}],
            "shared": [], "private": ["typst"], "mason": [],
        }
        maintenance._write_package_journal(self.app, data)
        with self.assertRaisesRegex(RuntimeError, "escapes the runtime|Unsafe package path"):
            maintenance._recover_package_transaction(self.app)
        self.assertTrue(maintenance._package_journal(self.app).is_file())
        self.assertTrue(root.is_dir())

    def test_unused_installed_release_can_be_repaired_without_enabling_it(self):
        original_init = renorm_config.Catalog.__init__

        def core_fzf(instance, root):
            original_init(instance, root)
            instance.core = [name for name in instance.core if name == "fzf"]

        self.fake_fzf()
        self.selection({"fzf": "tools/fzf/fzf"}, releases={})
        config = self.catalog.default_config()
        config["retain"] = ["typst"]
        config["dependencies"]["overrides"]["typst"] = "private"
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        archives, _deps = self.release_archive("typst")
        options = maintenance._install_options(
            config, archives=archives, pilot=True)
        options.full_scan = False
        with patch.object(renorm_config.Catalog, "__init__", core_fzf), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.install(options)

        released = renorm_config.load(self.app, self.catalog)
        released["retain"] = []
        renorm_config.save(self.app, released)
        saved = self.deps().saved()
        saved["releases"].pop("typst")
        (self.app.RUNTIME_DATA / "dependencies.json").write_text(
            json.dumps(saved, indent=2) + "\n")
        private = self.app.RUNTIME_DATA / "tools/typst/typst"
        private.write_text("#!/bin/sh\nexit 1\n")
        record = maintenance.inventory(self.app)["by_name"]["typst"]
        self.assertTrue(record["damaged"], record)

        with patch.object(renorm_config.Catalog, "__init__", core_fzf):
            plan = maintenance.plan_package_repair(
                self.app, ["typst"], config=released)
        self.assertFalse(plan["errors"], plan["errors"])
        self.assertFalse(plan["blockers"], plan["blockers"])
        self.assertEqual(plan["items"][0]["action"], "private-redeploy")
        with patch.object(renorm_config.Catalog, "__init__", core_fzf), \
                patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            maintenance.apply_package_repair(self.app, plan)
        loaded = renorm_config.load(self.app, self.catalog)
        self.assertEqual(loaded["retain"], [])
        self.assertFalse(loaded["features"]["document_preview"])
        saved = self.deps().saved()
        self.assertEqual(saved["selected"]["typst"], "tools/typst/typst")
        self.assertIn("typst", saved["releases"])
        self.assertNotIn("typst", self.deps().release_refresh_names(saved["selected"]))

    def test_package_repair_plan_distinguishes_redeploy_and_mason_repair(self):
        self.save_config()
        self.selection({"fzf": "tools/fzf/fzf"}, releases={})
        path = self.app.RUNTIME_DATA / "tools/fzf/fzf"
        path.parent.mkdir(parents=True)
        path.write_text("#!/bin/sh\n"
                        "case \"$1\" in\n"
                        "  --version) printf '%s\\n' '0.75.0' ;;\n"
                        "  *) printf '%s\\n' '--bash' ;;\n"
                        "esac\n")
        path.chmod(0o755)
        original_init = renorm_config.Catalog.__init__

        def core_fzf(instance, root):
            original_init(instance, root)
            instance.core = [name for name in instance.core if name == "fzf"]

        with patch.object(renorm_config.Catalog, "__init__", core_fzf):
            plan = maintenance.plan_package_repair(self.app, ["fzf"])
        self.assertFalse(plan["errors"])
        self.assertEqual(plan["items"][0]["action"], "private-redeploy")
        self.assertEqual(plan["refresh_private"], ["fzf"])
        package = self.owned_mason("ruff", "0.17.6")
        (package / "ruff").unlink()
        with patch.object(renorm_config.Catalog, "__init__", core_fzf):
            plan = maintenance.plan_package_repair(self.app, ["ruff"])
        self.assertFalse(plan["errors"])
        self.assertEqual(plan["items"][0]["action"], "mason-reinstall")


if __name__ == "__main__":
    unittest.main()
