#!/usr/bin/env python3
"""Update, migration, clean and uninstall plans and transactions."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import threading
import time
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
import renorm_deployment
import renorm_deps
import renorm_maintenance as maintenance
import renorm_managed
import renorm_platform
import renorm_validation
from renorm_config import Catalog

import fixture_host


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
      out="$5"; [ -n "$out" ] || out="$4"
      [ -n "$out" ] && printf '%%PDF-1.4\\n' > "$out"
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
        )
        self.real_editor_check = self.app.editor_check
        fixture_host.isolate(self, self.base / "home/.local/bin")
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.stdout = patch("sys.stdout", new=io.StringIO())
        self.stdout.start()
        self.addCleanup(self.stdout.stop)
        self.app.STATE.mkdir(parents=True)
        self.catalog = Catalog(ROOT)

    def save_config(self, feature=None):
        config = self.catalog.default_config()
        for identifier in config["features"]:
            config["features"][identifier] = False
        for language in config["languages"].values():
            for role in language:
                language[role] = False
        if feature:
            config["features"][feature] = True
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        return config

    def runtime(self):
        self.app.RUNTIME_DATA.mkdir(parents=True, exist_ok=True)
        if not renorm_config.config_path(self.app).exists():
            renorm_config.save(self.app, self.catalog.default_config())
        return self.app.RUNTIME_DATA

    def selection(self, selected, policy=None, releases=None, verified=None):
        runtime = self.runtime()
        (runtime / "dependencies.json").write_text(json.dumps({
            "schema": 3,
            "selected": selected, "verified": verified or {},
            "releases": releases or {},
        }))
        return runtime

    def deps(self):
        return renorm_deps.Dependencies(self.app)

    def isolated_bin(self):
        """Hide host tools from resolver probes but keep required utilities."""
        binaries = self.base / "bin"
        binaries.mkdir(exist_ok=True)
        if not (binaries / "cp").is_symlink():
            (binaries / "cp").symlink_to(shutil.which("cp"))
        return binaries

    def dependency_options(self, config, mode=None, dep=(), dry_run=True):
        return SimpleNamespace(config_data=config, update=False, local=False, dry_run=dry_run,
                               mode=None, dependency_mode=mode, dep=list(dep), preset=None,
                               feature=[], language=[], component=[], archives=None,
                               prune_unused_private=False)

    def receipt(self, name, version="0.17.7"):
        package = self.app.RUNTIME_DATA / "mason/packages" / name
        package.mkdir(parents=True)
        receipt = package / "mason-receipt.json"
        receipt.write_text(json.dumps({"source": {"id": f"pkg:github/example/{name}@{version}"}}))
        return package, receipt

    def lua_package(self, runtime, launcher_root=None):
        package = runtime / "mason/packages/lua-language-server"
        libexec = package / "libexec/bin/lua-language-server"
        libexec.parent.mkdir(parents=True)
        libexec.write_text("#!/bin/sh\nprintf '%s\\n' '3.19.4'\n")
        libexec.chmod(0o755)
        launcher = package / "lua-language-server"
        root = runtime if launcher_root is None else launcher_root
        launcher.write_text(
            '#!/usr/bin/env bash\nexec "'
            f'{root}/mason/packages/lua-language-server/libexec/bin/lua-language-server" "$@"\n')
        launcher.chmod(0o755)
        (package / "original-marker").write_text("preserved")
        return package, launcher

    def owned_lua(self, runtime, launcher_root=None):
        self.receipt("lua-language-server", "3.19.4")
        package, launcher = self.lua_package(runtime, launcher_root)
        link = runtime / "mason/bin/lua-language-server"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to("../packages/lua-language-server/lua-language-server")
        deps = self.deps()
        meta = deps.mason_receipts()["lua-language-server"]
        deps.records["mason"] = {"lua-language-server": {
            key: meta[key] for key in ("source", "version", "receipt_sha256")}}
        deps.store()
        (runtime / "mason-selected.txt").write_text("lua-language-server\n")
        return package, launcher

    def test_existing_unchanged_mason_package_is_not_claimed_as_managed(self):
        self.runtime()
        self.receipt("ruff")
        deps = self.deps()
        before = deps.mason_receipts()
        deps.sync_mason_records(["ruff"], before=before)
        self.assertFalse(deps.mason_record("ruff"))
        deps.sync_mason_records(["ruff"], before={})
        self.assertTrue(deps.mason_record("ruff"))

    def test_status_reports_coexistence_and_termpdf_version_without_false_availability(self):
        report = {
            "configuration": {"path": "/tmp/config.json", "preset": "custom",
                              "source": "default", "features": [], "components": []},
            "python": {},
            "tools": [
                {"name": "termpdf", "installed": True, "version": "unavailable",
                 "source": "Official Release", "backend": "Private",
                 "ownership": "renormterm", "path": "/tmp/termpdf", "policy": "private",
                 "used_by": []},
                {"name": "missing-tool", "installed": False, "version": "unavailable",
                 "used_by": []},
            ],
            "duplicates": [{"name": "tmux", "candidates": [
                {"source": "private", "path": "/tmp/private/tmux", "backend": "Official Release"},
                {"source": "shared", "path": "/tmp/shared/tmux", "backend": "Official Release"},
            ]}],
            "unused_private": [],
            "mason": {"managed_unused": [], "manual": [], "required": []},
            "shared": [], "missing": [], "missing_mason": [],
        }
        maintenance.print_status(report)
        output = sys.stdout.getvalue()
        self.assertIn("termpdf: version unavailable |", output)
        self.assertNotIn("termpdf: unavailable", output)
        self.assertIn("missing-tool: not installed", output)
        self.assertIn("Dependency coexistence: tmux has multiple copies", output)
        self.assertNotIn("--migrate", output)

    def test_doctor_reports_core_validation_errors_and_coexistence(self):
        error = "nvim: simulated core validation failure"
        report = {
            "duplicates": [{"name": "tmux", "candidates": [
                {"source": "private", "path": "/tmp/private/tmux", "backend": "Official Release"},
                {"source": "shared", "path": "/tmp/shared/tmux", "backend": "Official Release"},
            ]}],
            "unused_private": [],
            "mason": {"managed_unused": [], "manual": []},
        }
        with patch.object(self.app.renorm_validation, "validate_startup",
                          side_effect=RuntimeError(error)), \
                patch.object(self.app.host, "diagnose_processes", return_value=set(), create=True), \
                patch.object(maintenance, "_status_with_duplicates", return_value=report):
            code = self.app.doctor()
        output = sys.stdout.getvalue()
        self.assertIn("Dependency validation: error", output)
        self.assertIn("Dependency validation error: " + error, output)
        self.assertIn("Dependency coexistence: tmux has multiple copies", output)
        self.assertNotIn("--migrate", output)
        self.assertNotEqual(code, 0)

    def required_context(self, *names):
        original = maintenance.Context.__init__

        def init(instance, *args, **kwargs):
            original(instance, *args, **kwargs)
            instance.required = set(names)
            instance.required_names = {name for name in names
                                       if name in instance.deps.names}
            instance.required_mason = {name for name in names
                                       if name in instance.deps.mason}

        return patch.object(maintenance.Context, "__init__", init)

    def doctor_clangd(self, policy):
        runtime = self.runtime()
        for name in ("lazy", "site", "mason"):
            (runtime / name).mkdir(exist_ok=True)
        config = self.save_config()
        config["dependencies"]["overrides"]["clangd"] = policy
        renorm_config.save(self.app, config)
        if policy == "private":
            self.owned_mason("clangd", "23.1.0")
            selection = "mason/bin/clangd"
            target = runtime / "mason/bin/clangd"
        else:
            target = fake_tool(self.app.ENTRY.parent / "clangd", "clangd",
                               "Ubuntu clangd version 22.2.0")
            selection = str(target)
        self.selection({"clangd": selection})
        (runtime / "mason-selected.txt").write_text("clangd\n")
        wrapper = runtime / "commands/clangd"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(renorm_deps.command_script("clangd", selection))
        wrapper.chmod(0o755)
        seen = []
        report = {"duplicates": [], "unused_private": [],
                  "mason": {"managed_unused": [], "manual": []}}

        def probe(_deps, name, path, *, recheck=False):
            seen.append((name, Path(path)))
            return {"ok": True, "version": "clangd version 23.1.0",
                    "error": "", "cached": False}

        with self.required_context("clangd"), \
                patch.object(self.app.renorm_validation, "validate_startup",
                             return_value={"status": "ok", "core_errors": [],
                                           "unavailable": [], "tools": {}}), \
                patch.object(self.app.host, "diagnose_processes",
                             return_value=set(), create=True), \
                patch.object(maintenance, "_status_with_duplicates",
                             return_value=report), \
                patch.object(renorm_validation, "probe_candidate", side_effect=probe):
            code = self.app.doctor()
        return code, seen, target

    def test_doctor_resolves_private_clangd_outside_the_runtime_directory(self):
        code, seen, target = self.doctor_clangd("private")
        self.assertEqual(code, 0)
        self.assertTrue(seen)
        self.assertEqual({(name, path) for name, path in seen},
                         {("clangd", target)})
        self.assertIn(f"clangd: {target} | clangd version 23.1.0", sys.stdout.getvalue())
        self.assertNotIn("selected executable or command wrapper is unavailable",
                         sys.stdout.getvalue())

    def test_doctor_keeps_absolute_shared_clangd_targets(self):
        code, seen, target = self.doctor_clangd("shared")
        self.assertEqual(code, 0)
        self.assertTrue(seen)
        self.assertEqual({(name, path) for name, path in seen},
                         {("clangd", target)})
        self.assertIn(f"clangd: {target} | clangd version 23.1.0", sys.stdout.getvalue())
        self.assertNotIn("selected executable or command wrapper is unavailable",
                         sys.stdout.getvalue())

    def test_private_clangd_selection_is_consistent_across_inventory_and_status(self):
        runtime = self.runtime()
        config = self.save_config()
        config["languages"]["c"] = {"lsp": True, "formatter": False}
        config["dependencies"]["overrides"]["clangd"] = "private"
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        self.owned_mason("clangd", "23.1.0")
        self.selection({"clangd": "mason/bin/clangd"})
        (runtime / "mason-selected.txt").write_text("clangd\n")
        wrapper = runtime / "commands/clangd"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(renorm_deps.command_script("clangd", "mason/bin/clangd"))
        wrapper.chmod(0o755)
        self.deps().candidate_evidence("clangd", runtime / "mason/bin/clangd",
                                       probe=True)

        record = maintenance.inventory(self.app)["by_name"]["clangd"]
        self.assertTrue(record["installed"])
        self.assertEqual(record["source"], "private")
        self.assertEqual(record["provider"], "private")
        self.assertEqual(record["provider_status"], "compatible")

        inserted, mason = maintenance.Context(self.app).installed()
        self.assertIn("clangd", inserted)
        self.assertTrue(mason["clangd"]["private"])

        report = maintenance.status(self.app)
        detail = next(item for item in report["mason"]["required_detail"]
                      if item["name"] == "clangd")
        self.assertTrue(detail["installed"])
        self.assertEqual(detail["source"], "private")
        self.assertNotIn("clangd", report["missing_mason"])

    def test_selected_external_clangd_is_consistent_across_inventory_and_status(self):
        runtime = self.runtime()
        config = self.save_config()
        config["languages"]["c"] = {"lsp": True, "formatter": False}
        config["dependencies"]["overrides"]["clangd"] = "shared"
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        external = self.app.ENTRY.parent / "clangd"
        external.parent.mkdir(parents=True, exist_ok=True)
        external.write_text("#!/bin/sh\nprintf 'Ubuntu clangd version 22.2.0\\n'\n")
        external.chmod(0o755)
        self.selection({"clangd": str(external)})
        (runtime / "mason-selected.txt").write_text("clangd\n")
        wrapper = runtime / "commands/clangd"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(renorm_deps.command_script("clangd", str(external)))
        wrapper.chmod(0o755)
        deps = self.deps()
        with patch.object(deps, "external_mason_probe",
                          return_value=("clangd version 22.2.0", True)):
            deps.candidate_evidence("clangd", external, probe=True)

        record = maintenance.inventory(self.app)["by_name"]["clangd"]
        self.assertTrue(record["installed"])
        self.assertFalse(record["activation_pending"])
        self.assertEqual(record["provider"], "shared")
        self.assertEqual(record["binding"]["provider"], "shared")
        with patch.object(renorm_deps.Dependencies, "external_mason_probe",
                          return_value=("clangd version 22.2.0", True)):
            inserted, mason = maintenance.Context(self.app).installed()
        self.assertEqual(record["provider"], "shared")
        self.assertIn("clangd", inserted)
        self.assertEqual(Path(mason["clangd"]["private"] or ""), Path(""))

        wrapper.write_text(renorm_deps.command_script("clangd", "/usr/bin/false"))
        record = maintenance.inventory(self.app)["by_name"]["clangd"]
        self.assertEqual(record["provider_status"], "compatible")
        self.assertTrue(record["activation_pending"], record)
        inserted, _mason = maintenance.Context(self.app).installed()
        self.assertIn("clangd", inserted)

    def test_doctor_does_not_fail_for_an_on_feature_with_missing_dependencies(self):
        runtime = self.runtime()
        (runtime / "lazy").mkdir(exist_ok=True)
        (runtime / "site").mkdir(exist_ok=True)
        config = self.save_config("pdf_preview")
        renorm_config.save(self.app, config)
        report = {"duplicates": [], "unused_private": [],
                  "mason": {"managed_unused": [], "manual": []}}
        with self.required_context(), \
                patch.object(self.app.renorm_validation, "validate_startup",
                             return_value={"status": "ok", "core_errors": [],
                                           "unavailable": ["feature.pdf_preview"],
                                           "tools": {}}), \
                patch.object(self.app.host, "diagnose_processes",
                             return_value=set(), create=True), \
                patch.object(maintenance, "_status_with_duplicates",
                             return_value=report):
            code = self.app.doctor()
        self.assertEqual(code, 0)
        self.assertIn("Unavailable features/components: feature.pdf_preview",
                      sys.stdout.getvalue())

    def test_doctor_handles_present_runtime_lock(self):
        runtime = self.runtime()
        (runtime / "lazy").mkdir(exist_ok=True)
        (runtime / "site").mkdir(exist_ok=True)
        (runtime / ".locks").write_text(self.app.lock_hash())
        config = self.save_config()
        renorm_config.save(self.app, config)
        report = {"duplicates": [], "unused_private": [],
                  "mason": {"managed_unused": [], "manual": []}}
        with self.required_context(), \
                patch.object(self.app.renorm_validation, "validate_startup",
                             return_value={"status": "ok", "core_errors": [],
                                           "unavailable": [], "tools": {}}), \
                patch.object(self.app.host, "diagnose_processes",
                             return_value=set(), create=True), \
                patch.object(maintenance, "_status_with_duplicates",
                             return_value=report):
            code = self.app.doctor()
        self.assertEqual(code, 0)
        self.assertIn("Runtime lock: matches application", sys.stdout.getvalue())

    def test_validation_failure_alone_marks_doctor_failed(self):
        self.assertTrue(self.app.validation_failed(
            {"status": "error", "core_errors": ["nvim: missing"]}))
        self.assertFalse(self.app.validation_failed(
            {"status": "ok", "core_errors": [],
             "unavailable": ["feature.typst_preview"]}))
        self.assertFalse(self.app.validation_failed(None))

    def test_status_reports_duplicates_and_protects_manual_mason(self):
        config = self.save_config("document_preview")
        config["features"]["persistent_terminals"] = True
        renorm_config.save(self.app, config)
        private = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        shared = fake_tool(self.app.ENTRY.parent / "typst")
        deps = self.deps()
        self.selection({"typst": "tools/typst/typst"},
                       releases={"typst": deps.releases["typst"]["sha256"]},
                       verified={"typst": renorm_deps.signature(private)})
        package, _ = self.receipt("ruff")
        manual, _ = self.receipt("marksman", "2026-02-08")
        deps = self.deps()
        meta = deps.mason_receipts()["ruff"]
        deps.records["mason"] = {"ruff": {key: meta[key] for key in
                                          ("source", "version", "receipt_sha256")}}
        deps.store()

        with patch.object(renorm_deps.Dependencies, "public_path",
                          return_value=[self.app.ENTRY.parent]):
            deps = self.deps()
            for path in (private, shared):
                deps.candidate_evidence("typst", path, recheck=True)
            report = maintenance.status(self.app)
        self.assertIsInstance(report["shared"], list)
        self.assertEqual([item["name"] for item in report["duplicates"]], ["typst"])
        sources = {item["source"] for item in report["duplicates"][0]["candidates"]}
        self.assertEqual(sources, {"private", "shared"})
        typst = next(item for item in report["tools"] if item["name"] == "typst")
        self.assertEqual(typst["backend"], "Official Release")
        self.assertEqual(typst["policy"], "private")
        self.assertEqual(report["mason"]["managed_unused"][0]["backend"], "Mason")
        self.assertEqual(report["mason"]["managed_unused"][0]["source"], "private")
        self.assertEqual([item["name"] for item in report["mason"]["managed_unused"]], ["ruff"])
        self.assertEqual([item["name"] for item in report["mason"]["manual"]], ["marksman"])
        self.assertEqual(report["python"]["configuration"]["mode"], "auto")
        self.assertTrue(private.is_file() and shared.is_file())
        self.assertTrue(package.is_dir() and manual.is_dir())

    def test_status_retains_all_duplicates_regardless_of_compatibility(self):
        self.save_config("document_preview")
        private = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        shared = fake_tool(self.app.ENTRY.parent / "typst")
        deps = self.deps()
        self.selection({"typst": "tools/typst/typst"},
                       releases={"typst": deps.releases["typst"]["sha256"]},
                       verified={"typst": renorm_deps.signature(private)})
        public = [self.app.ENTRY.parent]
        with patch.object(renorm_deps.Dependencies, "public_path", return_value=public):
            deps = self.deps()
            deps.candidate_evidence("typst", private, recheck=True)
            one = maintenance.status(self.app)
            inventory = maintenance.inventory(self.app)
            self.assertEqual([item["name"] for item in one["duplicates"]], ["typst"])
            self.assertEqual([item["name"] for item in inventory["duplicates"]], ["typst"])

            deps = self.deps()
            deps.candidate_evidence("typst", shared, recheck=True)
            both = maintenance.status(self.app)
            self.assertEqual([item["name"] for item in both["duplicates"]], ["typst"])

            shared.write_text("#!/bin/sh\nexit 1\n")
            shared.chmod(0o755)
            deps = self.deps()
            deps.candidate_evidence("typst", shared, recheck=True)
            incompatible = maintenance.status(self.app)
            remaining = maintenance.inventory(self.app)
        self.assertEqual([item["name"] for item in incompatible["duplicates"]], ["typst"])
        self.assertEqual([item["name"] for item in remaining["duplicates"]], ["typst"])

    def test_overview_includes_shared_and_system_installations(self):
        shared_dir = self.base / "shared"
        system_dir = self.base / "system"
        shared = fake_tool(shared_dir / "typst")
        system = fake_tool(system_dir / "typst")
        original = renorm_deps.Dependencies.source

        def source(instance, name, path, origin):
            return "system" if Path(path).parent == system_dir else original(
                instance, name, path, origin)

        with patch.object(renorm_deps.Dependencies, "public_path",
                          return_value=[shared_dir, system_dir]), \
                patch.object(renorm_deps.Dependencies, "source", source):
            deps = self.deps()
            for path in (shared, system):
                deps.candidate_evidence("typst", path, recheck=True)
            report = maintenance.status(self.app)
            inventory = maintenance.inventory(self.app)
        self.assertEqual([item["name"] for item in report["duplicates"]], ["typst"])
        self.assertEqual({item["source"] for item in report["duplicates"][0]["candidates"]},
                         {"shared", "system"})
        self.assertEqual([item["name"] for item in inventory["duplicates"]], ["typst"])

    def test_duplicate_aliases_do_not_create_false_overview_warnings(self):
        target = fake_tool(self.base / "installations/typst")
        first = self.base / "first"
        second = self.base / "second"
        first.mkdir()
        second.mkdir()
        (first / "typst").symlink_to(target)
        (second / "typst").symlink_to(target)
        with patch.object(renorm_deps.Dependencies, "public_path",
                          return_value=[first, second]):
            deps = self.deps()
            deps.candidate_evidence("typst", first / "typst", recheck=True)
            report = maintenance.status(self.app)
            inventory = maintenance.inventory(self.app)
        self.assertEqual(report["duplicates"], [])
        self.assertEqual(inventory["duplicates"], [])

    def test_display_inventory_reuses_observations_and_reads_changes_next_time(self):
        config = self.save_config("document_preview")
        private = fake_tool(self.runtime() / "tools/typst/typst")
        deps = self.deps()
        self.selection({"typst": "tools/typst/typst"},
                       releases={"typst": deps.releases["typst"]["sha256"]},
                       verified={"typst": renorm_deps.signature(private)})
        _, receipt = self.receipt("ruff")
        deps = self.deps()
        deps.sync_mason_records(["ruff"], before={})
        destination = self.app.HOME / ".local/opt/typst"
        destination.mkdir(parents=True)
        entry = destination / "typst"
        fake_tool(entry)
        shared = self.app.ENTRY.parent / "typst"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.symlink_to(entry)
        files = [shared, *renorm_deps.path_list(destination)]
        deps.records.setdefault("files", {})["typst"] = {
            "directory": str(destination),
            "sha256": deps.releases["typst"]["sha256"],
            "files": {str(path): renorm_deps.identity(path) for path in files},
        }
        deps.store()

        with patch.object(renorm_deps.Dependencies, "public_path",
                          return_value=[self.app.ENTRY.parent]), \
                patch.object(renorm_deps.Dependencies, "apt_available",
                             return_value=False), \
                patch.object(renorm_deps, "probe", wraps=renorm_deps.probe) as probe, \
                patch.object(renorm_deps, "path_size", wraps=renorm_deps.path_size) as size:
            observed = maintenance.inventory(self.app, config, config, observe=True)
            self.assertFalse(probe.call_args_list)
            self.assertEqual(observed["by_name"]["typst"]["provider_status"],
                             "not-checked")
            self.deps().candidate_evidence("typst", private, probe=True)
            self.deps().candidate_evidence("typst", private, probe=True)
            commands = [call.args[0] for call in probe.call_args_list]
            self.assertEqual(commands.count([private, "--version"]), 1)
            self.assertEqual(commands.count([private, "compile", "--help"]), 1)
            self.assertNotIn([shared, "--version"], commands)
            self.assertEqual([call.args[0] for call in size.call_args_list].count(private.parent), 1)
            self.assertEqual(
                maintenance.inventory(self.app, config, config),
                maintenance.inventory(self.app, config, config))
            self.assertEqual(observed["by_name"]["ruff"]["ownership"], "renormterm")

            receipt.write_text(json.dumps({"source": {"id": "pkg:github/example/ruff@9.0"}}))
            fake_tool(shared.resolve(), version="typst 0.16.0")
            private.unlink()
            self.selection({"typst": str(shared)})
            with patch.object(renorm_deps.Dependencies, "verify"):
                self.assertTrue(self.deps().candidate_evidence("typst", shared)["ok"])
                updated = maintenance.inventory(
                    self.app, config, config, observe=True)["by_name"]
            self.assertTrue(any(item["version"] == "typst 0.16.0"
                                for item in updated["typst"]["candidates"]
                                if item["source"] == "shared"))
            self.assertEqual(updated["typst"]["binding"]["provider"], "shared")
            self.assertEqual(updated["typst"]["provider_status"], "incompatible")
            self.assertEqual(updated["typst"]["ownership"], "renormterm")
            self.assertTrue(updated["typst"]["damaged"])
            self.assertEqual(updated["ruff"]["ownership"], "user")
            self.assertEqual(updated["ruff"]["version"], "9.0")

            self.selection({"typst": "tools/typst/typst"})
            broken = maintenance.inventory(self.app, config, config, observe=True)["by_name"]
            self.assertTrue(broken["typst"]["damaged"])
            fake_tool(private, version="typst 0.17.0")
            self.selection({"typst": "tools/typst/typst"},
                           releases={"typst": deps.releases["typst"]["sha256"]},
                           verified={"typst": renorm_deps.signature(private)})
            with patch.object(renorm_deps.Dependencies, "verify"):
                deps = self.deps()
                deps.ensure_command("typst", private)
                deps.candidate_evidence("typst", private, probe=True)
                fixed = maintenance.inventory(
                    self.app, config, config, observe=True)["by_name"]
            self.assertFalse(fixed["typst"]["damaged"], fixed["typst"])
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
        deps.candidate_evidence("ruff", package / "ruff", probe=True)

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
        self.assertTrue(typst["needs_update"])
        self.assertIn(typst["status_label"], ("Not checked", "Compatible"))

        taplo = report["by_name"]["taplo"]
        self.assertEqual(taplo["category"], "language-tools")
        self.assertIn("TOML LSP", taplo["used_by"])
        self.assertIn("TOML FORMATTER", taplo["used_by"])
        self.assertIn("node", report["by_name"])
        self.assertIn("pyright", report["by_name"]["node"]["dependents"])

        self.assertFalse(report["by_name"]["termpdf"]["missing"])
        self.assertFalse(report["by_name"]["tinymist"]["missing"])
        self.assertFalse(report["by_name"]["ruff"]["unused"])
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
        self.assertFalse(texlab["missing"])
        self.assertIn("LaTeX LSP", texlab["used_by"])
        termpdf = report["by_name"]["termpdf"]
        self.assertTrue(termpdf["applied_required"])
        self.assertFalse(termpdf["staged_required"])

    def test_status_and_inventory_use_the_authoritative_resolution(self):
        config = self.save_config()
        config["languages"]["python"]["lsp"] = True
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        deps = renorm_deps.Dependencies(self.app)
        decision = deps.resolve("node", config)
        self.assertEqual(decision["provider"], "shared")
        config["dependencies"]["overrides"]["nvim"] = "shared"
        renorm_config.save(self.app, config)
        decision = deps.resolve("nvim", config)
        self.assertEqual(decision["provider"], "shared")
        report = maintenance.status(self.app)
        nvim = next(item for item in report["tools"] if item["name"] == "nvim")
        self.assertEqual(nvim["policy"], decision["provider"])
        inventory = maintenance.inventory(self.app)
        self.assertEqual(inventory["by_name"]["nvim"]["policy"]["configured"],
                         decision["provider"])

    def test_system_shared_tool_satisfies_shared_policy(self):
        self.save_config()
        shared = fake_tool(self.app.ENTRY.parent / "git", version="git version 2.53.0")
        self.selection({"git": str(shared)})
        wrapper = self.app.RUNTIME_DATA / "commands/git"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(renorm_deps.command_script("git", str(shared)))
        wrapper.chmod(0o755)
        self.deps().candidate_evidence("git", shared, probe=True)
        record = maintenance.inventory(self.app)["by_name"]["git"]
        self.assertEqual(record["source"], "system")
        self.assertTrue(record["installed"])
        self.assertEqual(record["binding"]["provider"], "shared")
        self.assertFalse(record["activation_pending"])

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

    def test_staged_status_does_not_require_the_applied_wrapper(self):
        config = self.save_config()
        config["languages"]["typst"]["compiler"] = True
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        runtime = self.runtime()
        private = fake_tool(runtime / "tools/typst/typst")
        deps = self.deps()
        self.selection({"typst": "tools/typst/typst"},
                       releases={"typst": deps.releases["typst"]["sha256"]},
                       verified={"typst": renorm_deps.signature(private)})
        commands = runtime / "commands"
        commands.mkdir(parents=True)
        (commands / "typst").write_text(renorm_deps.command_script("typst", str(private)))
        fake_tool(self.app.ENTRY.parent / "typst")
        staged = json.loads(json.dumps(config))
        staged["dependencies"]["overrides"]["typst"] = "shared"
        with patch.object(renorm_deps.Dependencies, "public_path",
                          return_value=[self.app.ENTRY.parent]):
            report = maintenance.status(self.app, staged)
            applied = renorm_validation.evaluate(
                self.app, staged, platform="linux", names={"typst"})
        typst = report["validation"]["tools"]["typst"]
        self.assertTrue(typst["ok"], typst)
        self.assertEqual(report["validation"]["targets"]["typst"],
                         str(self.app.ENTRY.parent / "typst"))
        self.assertFalse(applied["tools"]["typst"]["ok"])
        self.assertIn("activation", applied["tools"]["typst"]["error"])

    def test_feature_only_staged_status_requires_the_applied_binding(self):
        config = self.save_config()
        config["languages"]["typst"]["compiler"] = True
        renorm_config.save(self.app, config)
        runtime = self.runtime()
        private = fake_tool(runtime / "tools/typst/typst")
        deps = self.deps()
        self.selection({"typst": "tools/typst/typst"},
                       releases={"typst": deps.releases["typst"]["sha256"]},
                       verified={"typst": renorm_deps.signature(private)})
        fake_tool(self.app.ENTRY.parent / "typst")
        staged = json.loads(json.dumps(config))
        staged["features"]["typst_static_preview"] = True
        with patch.object(renorm_deps.Dependencies, "public_path",
                          return_value=[self.app.ENTRY.parent]):
            report = maintenance.status(self.app, staged)
        typst = report["validation"]["tools"]["typst"]
        self.assertFalse(typst["ok"], typst)
        self.assertEqual(typst["status"], "activation")
        self.assertIn("activation", typst["error"])

    def test_uninstalled_provider_does_not_show_another_binding_version(self):
        config = self.save_config()
        config["dependencies"]["overrides"]["typst"] = "shared"
        renorm_config.save(self.app, config)
        private = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst",
                            "typst", "typst 0.15.1")
        self.selection({"typst": "tools/typst/typst"},
                       releases={"typst": self.deps().releases["typst"]["sha256"]},
                       verified={"typst": renorm_deps.signature(private)})
        with patch.dict(os.environ, {"PATH": str(self.base / "empty-bin")}):
            record = maintenance.inventory(self.app)["by_name"]["typst"]
        self.assertEqual(record["provider_status"], "uninstalled")
        self.assertEqual(record["binding"]["provider"], "private")
        self.assertIsNone(record["version"])
        self.assertIsNone(record["source"])

    def test_inventory_actual_provider_is_independent_of_staged_policy(self):
        config = self.save_config()
        config["languages"]["python"]["lsp"] = True
        config["dependencies"] = {"overrides": {"pyright": "private"}}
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
        self.selection({"pyright": "mason/bin/pyright-langserver"})
        shared = fake_tool(self.app.ENTRY.parent / "pyright-langserver",
                           version="pyright 9.9.9")
        deps = self.deps()
        deps.sync_mason_records(["pyright"], before={})
        staged = json.loads(json.dumps(config))
        staged["dependencies"]["overrides"]["pyright"] = "shared"

        deps.candidate_evidence("pyright", runtime / "mason/bin/pyright-langserver",
                                probe=True)
        with patch.dict(os.environ, {"PATH": str(self.app.ENTRY.parent)}):
            deps.candidate_evidence("pyright", shared, probe=True)
        report = maintenance.inventory(self.app, staged, config)
        record = report["by_name"]["pyright"]
        self.assertEqual(record["provider"], "shared")
        self.assertEqual(record["version"], "pyright 9.9.9")
        self.assertTrue(record["installed"])
        self.assertEqual(record["binding"]["provider"], "private")
        self.assertTrue(record["activation_pending"])
        self.assertTrue(record["mismatch"])
        self.assertEqual(record["status"], "activation")
        self.assertEqual(record["status_label"], "Activation pending")
        candidates = {item["source"]: item for item in record["candidates"]}
        self.assertIn("1.1.414", candidates["private"]["version"])
        self.assertEqual(candidates["private"]["ownership"], "renormterm")
        self.assertTrue(candidates["private"]["active"])
        self.assertEqual(candidates["shared"]["version"], "pyright 9.9.9")
        self.assertEqual(candidates["shared"]["ownership"], "unknown")
        self.assertFalse(candidates["shared"]["active"])
        self.assertTrue(shared.is_file())
        self.assertEqual(record["provider"], "shared")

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
            "source": {"id": "pkg:github/example/ruff@0.17.7"}}))
        mystery = runtime / "mason/packages/mystery"
        mystery.mkdir(parents=True)
        executable = mystery / "mystery"
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)

        report = maintenance.inventory(self.app)
        self.assertEqual(report["by_name"]["pandoc"]["status"], "incompatible")
        self.assertEqual(report["by_name"]["termpdf"]["status"], "incompatible")
        self.assertEqual(report["by_name"]["typst"]["status"], "incompatible")
        self.assertEqual(report["by_name"]["ruff"]["status"], "incompatible")
        self.assertTrue(report["by_name"]["pandoc"]["needs_attention"])
        mystery_record = report["by_name"]["mystery"]
        self.assertFalse(mystery_record["installed"])
        self.assertTrue(mystery_record["unverified"])
        self.assertFalse(mystery_record["damaged"])
        self.assertEqual(mystery_record["ownership"], "unknown")
        self.assertEqual(mystery_record["status_label"], "Not checked")

    def test_incompatible_external_provider_is_not_aggregate_damage(self):
        config = self.save_config()
        config["languages"]["c"]["lsp"] = True
        renorm_config.save(self.app, config)
        shared = self.app.ENTRY.parent / "clangd"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text("#!/bin/sh\nprintf '%s\\n' 'clangd version 20.0.0'\n")
        shared.chmod(0o755)
        self.deps().candidate_evidence("clangd", shared, probe=True)
        record = maintenance.inventory(self.app)["by_name"]["clangd"]
        self.assertFalse(record["installed"])
        self.assertFalse(record["damaged"])
        self.assertNotEqual(record["status"], "damaged")
        self.assertTrue(any(not item["ready"] and "incompatible" in item["error"].lower()
                            for item in record["candidates"]))

    def test_inventory_keeps_observed_tools_after_staged_component_removal(self):
        config = self.save_config("pdf_preview")
        config["features"]["document_preview"] = True
        config["languages"]["python"]["lsp"] = True
        config["dependencies"] = {"overrides": {"typst": "shared"}}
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
        self.selection({"typst": str(shared), "termpdf": "tools/termpdf/termpdf"},
                       releases={"termpdf": self.deps().releases["termpdf"]["sha256"]},
                       verified={"termpdf": renorm_deps.signature(private)})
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
        self.deps().sync_mason_records(["pyright"], before={})
        staged = json.loads(json.dumps(config))
        staged["features"] = {name: False for name in staged["features"]}
        staged["languages"]["python"] = {"lsp": False, "formatter": False, "linter": False}
        staged["preset"] = "custom"

        with patch.dict(os.environ, {"PATH": f"{self.app.ENTRY.parent}:/usr/bin:/bin"}), \
                patch.object(renorm_deps.Dependencies, "verify"):
            deps = self.deps()
            deps.candidate_evidence("typst", shared, probe=True)
            deps.candidate_evidence("termpdf", private, probe=True)
            deps.candidate_evidence("pyright", deps.mason_presence("pyright")["private"],
                                    probe=True)
            report = maintenance.inventory(self.app, staged, config)
        for name in ("typst", "termpdf", "pyright"):
            record = report["by_name"][name]
            self.assertFalse(record["staged_required"])
            self.assertTrue(record["installed"], name)
            self.assertEqual(record["provider_status"], "compatible", name)
            self.assertFalse(record["missing"], name)
            self.assertFalse(record["unused"], name)
            self.assertEqual(record["provider"],
                             "shared" if name == "typst" else "private", name)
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
        socket_root = Path("/var/tmp") / ("rt-zs-" + uuid.uuid4().hex[:8])
        root = socket_root / "contract_version_1"
        root.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, socket_root)
        self.app.zellij_env = lambda make=True: {"ZELLIJ_SOCKET_DIR": str(socket_root)}
        listeners = []
        for name in (current, other, unresolved):
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(str(root / name))
            listener.listen(8)
            listeners.append(listener)
        self.addCleanup(lambda: [listener.close() for listener in listeners])
        self.manager.store.mkdir(parents=True)
        current_path = self.app.HOME / "Data/project"
        other_path = self.base / "other-project"
        current_path.mkdir(parents=True)
        other_path.mkdir(parents=True)
        (self.manager.store / "index.json").write_text(json.dumps({
            "version": 3,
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


    def test_compatible_inactive_provider_is_activation_pending(self):
        config = self.save_config()
        config["languages"]["latex"] = {"lsp": False, "formatter": False, "linter": True}
        renorm_config.save(self.app, config)
        path = fake_tool(self.app.ENTRY.parent / "chktex", "chktex", "chktex 1.7.8")
        with patch.dict(os.environ, {"PATH": f"{self.app.ENTRY.parent}:/usr/bin:/bin"}):
            self.deps().candidate_evidence("chktex", path, probe=True)
            record = maintenance.inventory(self.app)["by_name"]["chktex"]
        self.assertTrue(record["installed"], record)
        self.assertTrue(record["activation_pending"], record)
        self.assertFalse(record["mismatch"], record)
        self.assertEqual(record["status"], "activation")
        self.assertEqual(record["status_label"], "Activation pending")
        candidates = {item["source"]: item for item in record["candidates"]}
        self.assertTrue(candidates["shared"]["ready"])
        self.assertFalse(candidates["shared"]["active"])

    def test_installation_toolchain_is_not_reported_unused(self):
        config = self.save_config()
        binary = fake_tool(self.app.RUNTIME_DATA / "tools/tree-sitter/tree-sitter",
                           "tree-sitter", "tree-sitter 0.27.3")
        deps = self.deps()
        self.selection({"tree-sitter": "tools/tree-sitter/tree-sitter"},
                       releases={"tree-sitter": deps.releases["tree-sitter"]["sha256"]},
                       verified={"tree-sitter": renorm_deps.signature(binary)})
        with patch.object(renorm_deps.Dependencies, "check",
                          return_value=("tree-sitter 0.27.3", "")), \
                patch.object(renorm_deps.Dependencies, "verify"):
            self.deps().candidate_evidence("tree-sitter", binary, probe=True)
            report = maintenance.inventory(self.app)
            record = report["by_name"]["tree-sitter"]
            self.assertTrue(record["installed"], record)
            self.assertFalse(record["unused"])
            self.assertEqual(record["provider_status"], "compatible")
            self.assertTrue(record["activation_pending"])
            self.assertIn("Installation toolchain", record["used_by"])
            status = maintenance.status(self.app)
            self.assertNotIn("tree-sitter",
                             {item["name"] for item in status["unused_private"]})
            plan = maintenance.plan_clean(self.app)
            self.assertNotIn("tree-sitter", {item.get("name") for item in plan["items"]})
            private, _managed, _manual = maintenance.prune_plan(
                self.deps(), set(), set(), config)
            self.assertNotIn("tree-sitter", private)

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

    def test_prune_plan_uses_configured_provider_not_only_name(self):
        config = self.save_config("document_preview")
        config["dependencies"]["overrides"]["typst"] = "shared"
        shared = fake_tool(self.app.ENTRY.parent / "typst")
        self.selection({"typst": str(shared)})
        private_tool = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        deps = self.deps()
        required = {"typst"}
        private, managed, manual_names = maintenance.prune_plan(
            deps, required, set(), config)
        self.assertIn("typst", private)
        required_private = {"typst"}
        config["dependencies"]["overrides"]["typst"] = "private"
        self.selection({"typst": "tools/typst/typst"},
                       releases={"typst": deps.releases["typst"]["sha256"]},
                       verified={"typst": renorm_deps.signature(private_tool)})
        private, _managed, _manual = maintenance.prune_plan(
            deps, required_private, set(), config)
        self.assertNotIn("typst", private)

        self.owned_mason("ruff", version="0.17.7")
        fake_tool(self.app.ENTRY.parent / "ruff", "ruff", "ruff 0.17.7")
        deps = self.deps()
        config["dependencies"]["overrides"]["ruff"] = "shared"
        _private, managed, _manual = maintenance.prune_plan(
            deps, {"ruff"}, {"ruff"}, config)
        self.assertIn("ruff", managed)
        config["dependencies"]["overrides"]["ruff"] = "private"
        _private, managed, _manual = maintenance.prune_plan(
            deps, {"ruff"}, {"ruff"}, config)
        self.assertNotIn("ruff", managed)

    def test_prune_keeps_the_active_private_fallback(self):
        config = self.catalog.default_config()
        config["dependencies"]["overrides"]["nvim"] = "shared"
        runtime = self.runtime()
        private = fake_tool(runtime / "tools/nvim" / self.deps().release_entry("nvim"),
                            "nvim", "NVIM v0.13.0")
        deps = self.deps()
        self.selection({"nvim": str(private.relative_to(runtime))},
                       releases={"nvim": deps.releases["nvim"]["sha256"]},
                       verified={"nvim": renorm_deps.signature(private)})
        unused, _managed, _manual = maintenance.prune_plan(
            self.deps(), {"nvim"}, set(), config)
        self.assertNotIn("nvim", unused)

        # A Private fallback selected by the reviewed transaction is effective
        # even before it has been applied to runtime metadata.
        unused, _managed, _manual = maintenance.prune_plan(
            self.deps(), {"nvim"}, set(), config,
            selected={"nvim": str(private.relative_to(runtime))})
        self.assertNotIn("nvim", unused)

        self.selection({"nvim": str(self.app.ENTRY.parent / "nvim")})
        unused, _managed, _manual = maintenance.prune_plan(
            self.deps(), {"nvim"}, set(), config)
        self.assertIn("nvim", unused)





    def managed_application_version(self, label, *, active=False):
        content = f"#!/usr/bin/env python3\n# {label}\n".encode()
        metadata = {
            "schema": 1, "version": "0.2.1",
            "revision": hashlib.sha256(label.encode()).hexdigest(),
            "provenance": "official", "dirty": False,
            "files": {"bin/renorm": {"sha256": hashlib.sha256(content).hexdigest(),
                                     "mode": 0o755}},
        }
        metadata["artifact_id"] = hashlib.sha256(
            renorm_deployment.canonical(metadata)).hexdigest()
        identity = metadata["artifact_id"]
        versions = renorm_managed.store(self.app) / "versions"
        root = versions / identity
        root.mkdir(parents=True)
        for directory in (versions.parent, versions, root):
            directory.chmod(0o700)
        binary = root / "bin/renorm"
        binary.parent.mkdir(mode=0o700)
        binary.write_bytes(content)
        binary.chmod(0o755)
        (root / renorm_deployment.ARTIFACT).write_text(
            renorm_deployment.canonical(metadata).decode())
        (root / renorm_deployment.OWNER).write_text(json.dumps({
            "owner": "renormterm", "artifact_id": identity}))
        if active:
            self.app.MANIFEST.write_text(json.dumps({
                "root": str(root), "artifact_id": identity,
                "application_owner": "renormterm"}))
        return root

    def test_clean_dry_run_reports_blocked_and_removable_applications(self):
        self.save_config()
        self.selection({})
        active = self.managed_application_version("active", active=True)
        removable = self.managed_application_version("removable")
        blocked = self.managed_application_version("blocked")
        unknown = blocked / "user-notes.txt"
        unknown.write_text("keep user notes\n")
        (self.app.CACHE / "nvim").mkdir(parents=True)
        plan = maintenance.plan_clean(self.app)
        removable_item = next(item for item in plan["items"]
                              if item["path"] == str(removable))
        blocked_item = next(item for item in plan["items"]
                            if item["path"] == str(blocked))
        self.assertIsNone(removable_item["blocked"])
        self.assertEqual(removable_item["description"],
                         "Inactive owned application artifact")
        self.assertIn(str(removable), plan["default_selection"])
        self.assertIn("Unrecognized files", blocked_item["blocked"])
        self.assertIn("user-notes.txt", blocked_item["blocked"])
        self.assertEqual(blocked_item["description"], blocked_item["blocked"])
        self.assertNotIn(str(blocked), plan["default_selection"])
        self.assertIsNone(plan["blocked"])
        with redirect_stdout(io.StringIO()) as output:
            preview = maintenance.clean(self.app, True)
        text = output.getvalue()
        self.assertIn(str(removable), text)
        self.assertIn(str(blocked), text)
        self.assertIn("Unrecognized files", text)
        self.assertNotIn("Live components block private and Mason removal", text)
        self.assertEqual(
            {item["path"] for item in preview["items"]
             if item["category"] == "application"},
            {str(removable), str(blocked)})
        self.assertIn(str(removable), preview["selection"])
        self.assertNotIn(str(blocked), preview["selection"])
        self.assertNotIn(str(blocked), preview["default_selection"])
        with redirect_stdout(io.StringIO()):
            executed = maintenance.clean(self.app, False)
        self.assertFalse(removable.exists())
        self.assertTrue(active.is_dir())
        self.assertTrue(blocked.is_dir())
        self.assertEqual(unknown.read_text(), "keep user notes\n")
        self.assertNotIn(str(blocked), executed["selection"])
        self.assertFalse((self.app.STATE / "clean-journal.json").exists())
        self.assertEqual(list((renorm_managed.store(self.app) / "versions").glob(
            ".renorm-clean-*")), [])

    def test_clean_reports_only_blocked_application_without_deleting(self):
        self.save_config()
        self.selection({})
        self.managed_application_version("active-only", active=True)
        blocked = self.managed_application_version("blocked-only")
        unknown = blocked / "only-unknown.txt"
        unknown.write_text("private note\n")
        plan = maintenance.plan_clean(self.app)
        self.assertEqual(plan["default_selection"], [])
        self.assertIsNone(plan["blocked"])
        with redirect_stdout(io.StringIO()) as output:
            preview = maintenance.clean(self.app, True)
        text = output.getvalue()
        self.assertIn(str(blocked), text)
        self.assertIn("Unrecognized files", text)
        self.assertIn("Total removable: 0 bytes", text)
        self.assertNotIn("Live components block private and Mason removal", text)
        self.assertEqual(preview["default_selection"], [])
        self.assertEqual(preview["selection"], [])
        self.assertEqual(
            [item["path"] for item in preview["items"]
             if item["category"] == "application"],
            [str(blocked)])
        with redirect_stdout(io.StringIO()):
            maintenance.clean(self.app, False)
        self.assertTrue(blocked.is_dir())
        self.assertEqual(unknown.read_text(), "private note\n")
        self.assertFalse((self.app.STATE / "clean-journal.json").exists())

    def test_clean_preserves_runtime_block_separate_from_blocked_application(self):
        self.save_config()
        self.selection({})
        fake_tool(self.app.RUNTIME_DATA / "tools/pandoc/pandoc")
        self.managed_application_version("active-runtime", active=True)
        blocked = self.managed_application_version("blocked-runtime")
        (blocked / "user-notes.txt").write_text("keep runtime notes\n")
        with self.running_workspace("renormterm-active"):
            plan = maintenance.plan_clean(self.app)
            blocked_item = next(item for item in plan["items"]
                                if item["path"] == str(blocked))
            package_item = next(item for item in plan["items"]
                                if item.get("name") == "pandoc")
            self.assertIn("Unrecognized files", blocked_item["blocked"])
            self.assertTrue(plan["blocked"])
            self.assertNotIn("Unrecognized files", plan["blocked"])
            self.assertNotEqual(blocked_item["blocked"], plan["blocked"])
            self.assertEqual(package_item["blocked"], plan["blocked"])
            with redirect_stdout(io.StringIO()) as output:
                preview = maintenance.clean(self.app, True)
            text = output.getvalue()
            self.assertIn(str(blocked), text)
            self.assertIn("Unrecognized files", text)
            self.assertIn("Live components block private and Mason removal: "
                          + plan["blocked"], text)
            self.assertNotIn("Live components block private and Mason removal: "
                             + blocked_item["blocked"], text)
            self.assertIn(str(blocked),
                          {item["path"] for item in preview["items"]})
            self.assertNotIn(str(blocked), preview["selection"])
            self.assertTrue(blocked.is_dir())
            self.assertEqual((blocked / "user-notes.txt").read_text(),
                             "keep runtime notes\n")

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
        plan = maintenance.plan_clean(self.app)
        after = sorted(str(path.relative_to(self.base)) for path in self.base.rglob("*"))
        self.assertEqual(before, after)
        names = {item["name"] for item in plan["items"]}
        self.assertTrue({"pandoc", "typst", "ruff"} <= names)
        selected = [item["path"] for item in plan["items"]
                    if item.get("name") in {"pandoc", "typst", "ruff"}]
        maintenance.apply_clean(self.app, maintenance.select_clean(plan, selected))
        self.assertFalse((self.app.RUNTIME_DATA / "tools/pandoc").exists())
        self.assertFalse((self.app.RUNTIME_DATA / "tools/typst").exists())
        self.assertFalse(package.exists())
        self.assertTrue(manual.is_dir())
        self.assertNotIn("ruff", self.deps().records.get("mason", {}))
        self.assertFalse((self.app.STATE / "clean-journal.json").exists())

    def test_shared_policy_clean_removes_private_copy_and_keeps_wrapper(self):
        config = self.save_config("document_preview")
        config["dependencies"]["overrides"]["typst"] = "shared"
        renorm_config.save(self.app, config)
        config = self.save_config()
        config["dependencies"]["overrides"]["typst"] = "shared"
        renorm_config.save(self.app, config)
        private = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst",
                            "typst", "typst 0.15.1")
        shared = fake_tool(self.app.ENTRY.parent / "typst", "typst", "typst 0.15.1")
        deps = self.deps()
        self.selection({"typst": str(shared)},
                       releases={"typst": deps.releases["typst"]["sha256"]},
                       verified={"typst": renorm_deps.signature(private)})
        wrapper = self.app.RUNTIME_DATA / "commands/typst"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(renorm_deps.command_script("typst", str(shared)))
        wrapper.chmod(0o755)
        before = wrapper.read_bytes()
        with patch.dict(os.environ, {"PATH": f"{self.app.ENTRY.parent}:/usr/bin:/bin"}):
            plan = maintenance.plan_clean(self.app)
            self.assertIn("typst", {item["name"] for item in plan["items"]})
            maintenance.apply_clean(self.app, plan)
        self.assertFalse(private.exists())
        self.assertTrue(shared.exists())
        self.assertEqual(wrapper.read_bytes(), before)

    def test_clean_dry_run_previews_the_same_default_and_explicit_selection(self):
        self.save_config()
        self.selection({})
        fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        (self.app.CACHE / "nvim").mkdir(parents=True, exist_ok=True)
        preview = maintenance.clean(self.app, True)
        self.assertTrue(preview["items"])
        self.assertTrue(all(item["group"] == "disposable" for item in preview["items"]))
        with patch.object(maintenance, "apply_clean",
                          side_effect=lambda _app, plan: plan) as apply:
            executed = maintenance.clean(self.app, False)
        self.assertEqual([item["path"] for item in preview["items"]],
                         [item["path"] for item in executed["items"]])
        self.assertNotIn("typst", [item.get("name") for item in executed["items"]])

        plan = maintenance.plan_clean(self.app)
        typst = next(item for item in plan["items"] if item.get("name") == "typst")
        preview = maintenance.clean(self.app, True, select=[typst["path"]])
        self.assertEqual([item["path"] for item in preview["items"]], [typst["path"]])
        with patch.object(maintenance, "apply_clean",
                          side_effect=lambda _app, plan: plan):
            executed = maintenance.clean(self.app, False, select=[typst["path"]])
        self.assertEqual([item["path"] for item in executed["items"]], [typst["path"]])

    def test_clean_defaults_only_disposable_and_marks_inactive_fallback(self):
        config = self.save_config()
        config["dependencies"]["overrides"]["typst"] = "shared"
        renorm_config.save(self.app, config)
        private = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst",
                            "typst", "typst 0.15.1")
        fake_tool(self.app.ENTRY.parent / "typst", "typst", "typst 0.15.1")
        deps = self.deps()
        self.selection({"typst": str(self.app.ENTRY.parent / "typst")},
                       releases={"typst": deps.releases["typst"]["sha256"]},
                       verified={"typst": renorm_deps.signature(private)})
        (self.app.CACHE / "nvim").mkdir(parents=True, exist_ok=True)
        plan = maintenance.plan_clean(self.app)
        typst = next(item for item in plan["items"] if item.get("name") == "typst")
        self.assertEqual(typst["group"], "inactive")
        self.assertFalse(typst["default"])
        self.assertNotIn(typst["path"], plan["default_selection"])
        self.assertEqual(typst["source"], "private")
        self.assertTrue(any(item["group"] == "disposable"
                            and item["path"] in plan["default_selection"]
                            for item in plan["items"]))
        self.assertTrue(all(not item["default"] for item in plan["items"]
                            if item["kind"] == "package"))
        maintenance.apply_clean(
            self.app, maintenance.select_clean(plan, [typst["path"]]))
        self.assertFalse(private.exists())

    def test_clean_lists_unused_private_and_excludes_in_use(self):
        config = self.save_config()
        private = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        deps = self.deps()
        self.selection({"typst": "tools/typst/typst"},
                       releases={"typst": deps.releases["typst"]["sha256"]},
                       verified={"typst": renorm_deps.signature(private)})
        plan = maintenance.plan_clean(self.app)
        typst = next(item for item in plan["items"] if item.get("name") == "typst")
        self.assertEqual(typst["group"], "unused")
        self.assertFalse(typst["default"])

        config["features"]["document_preview"] = True
        renorm_config.save(self.app, config)
        plan = maintenance.plan_clean(self.app)
        self.assertNotIn("typst", [item.get("name") for item in plan["items"]])
        self.assertTrue(private.exists())

    def test_clean_usage_includes_package_runtime_dependencies(self):
        usage = self.catalog.runtime_closure({"pyright"})
        self.assertTrue({"node", "npm"} <= usage)

    def test_clean_removes_selected_package_through_package_transaction(self):
        self.save_config()
        fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        self.selection({"typst": "tools/typst/typst"})
        plan = maintenance.plan_clean(self.app)
        item = next(item for item in plan["items"] if item.get("name") == "typst")
        with patch.object(maintenance, "apply_package_uninstall",
                          wraps=maintenance.apply_package_uninstall) as apply:
            maintenance.apply_clean(
                self.app, maintenance.select_clean(plan, [item["path"]]))
        apply.assert_called_once()
        self.assertFalse((self.app.RUNTIME_DATA / "tools/typst").exists())
        self.assertFalse((self.app.STATE / "clean-journal.json").exists())

    @contextmanager
    def running_workspace(self, name="renormterm-active"):
        socket_root = Path("/var/tmp") / ("rt-zs-" + uuid.uuid4().hex[:8])
        root = socket_root / "contract_version_1"
        root.mkdir(parents=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(root / name))
        listener.listen(32)
        original = self.app.zellij_env
        self.app.zellij_env = lambda make=True: {"ZELLIJ_SOCKET_DIR": str(socket_root)}
        try:
            yield
        finally:
            listener.close()
            self.app.zellij_env = original
            shutil.rmtree(socket_root)

    def test_running_workspace_blocks_private_cleanup(self):
        self.save_config()
        self.selection({})
        fake_tool(self.app.RUNTIME_DATA / "tools/pandoc/pandoc")
        with self.running_workspace():
            plan = maintenance.plan_clean(self.app)
            maintenance.apply_clean(self.app, plan)
        private = [item for item in plan["items"] if item.get("kind") == "package"]
        self.assertTrue(private)
        self.assertTrue(all(item["blocked"] for item in private))
        self.assertTrue((self.app.RUNTIME_DATA / "tools/pandoc").exists())

    def mason_clean_fixture(self, name="ruff"):
        pins = {}
        for filename in ("mason.txt", "mason-optional.txt"):
            for line in (ROOT / "deps" / filename).read_text().splitlines():
                if "@" in line:
                    key, version = line.rsplit("@", 1)
                    pins[key] = version
        package = self.owned_mason(name, version=pins.get(name, "0.10.0"))
        mason = package.parent.parent
        staging = mason / "staging" / name
        staging.mkdir(parents=True)
        (staging / "download").write_text("pending")
        return mason / "bin" / name, staging, package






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
        plan = maintenance.plan_clean(self.app)
        item = next(item for item in plan["items"] if item.get("name") == "ruff")
        maintenance.apply_clean(self.app, maintenance.select_clean(plan, [item["path"]]))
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

    def test_mason_clean_preserves_required_and_active_packages(self):
        config = self.catalog.default_config()
        config["preset"] = "custom"
        for values in config["languages"].values():
            for role in values:
                values[role] = False
        config["languages"]["python"]["lsp"] = True
        renorm_config.save(self.app, config)
        for name in ("pyright", "marksman", "ruff"):
            self.mason_clean_fixture(name)
        masondir = self.app.RUNTIME_DATA / "mason"
        langserver = masondir / "packages/pyright/pyright-langserver"
        langserver.write_text("#!/bin/sh\nprintf '%s\\n' 'pyright 1.1.414'\n")
        langserver.chmod(0o755)
        (masondir / "bin/pyright-langserver").symlink_to("../packages/pyright/pyright-langserver")
        self.deps().sync_mason_records(["pyright", "marksman", "ruff"])
        self.selection({"pyright": "mason/bin/pyright"})
        (self.app.RUNTIME_DATA / "mason-selected.txt").write_text(
            "pyright\nmarksman\nruff\n")
        plan = maintenance.plan_clean(self.app)
        self.assertIn("marksman", [item["name"] for item in plan["items"]])
        self.assertIn("ruff", [item["name"] for item in plan["items"]])
        self.assertNotIn("pyright", [item["name"] for item in plan["items"]])
        explicit = maintenance.plan_mason_removal(self.app, ["pyright"])
        self.assertTrue(any("selected for execution" in error
                            for error in explicit["errors"]))
        self.manager.socket.parent.mkdir(parents=True)
        with self.running_workspace():
            maintenance.apply_clean(self.app, plan)
        for name in ("pyright", "marksman", "ruff"):
            self.assertTrue(self.deps().mason_owned(name))
            self.assertTrue((self.app.RUNTIME_DATA / "mason/bin" / name).is_symlink())
            self.assertTrue((self.app.RUNTIME_DATA / "mason/staging" / name).is_dir())
        self.assertFalse(maintenance._clean_journal(self.app).exists())

    def test_named_mason_removal_rejects_manual_and_removes_managed_packages(self):
        self.save_config()
        self.selection({})
        manual, _ = self.receipt("marksman", "2026-02-08")
        managed, _ = self.receipt("ruff")
        deps = self.deps()
        meta = deps.mason_receipts()["ruff"]
        deps.records["mason"] = {"ruff": {key: meta[key] for key in
                                          ("source", "version", "receipt_sha256")}}
        deps.store()
        plan = maintenance.plan_mason_removal(self.app, ["ruff"], owned_only=True)
        self.assertEqual(plan["errors"], [])
        maintenance.apply_mason_removal(self.app, plan)
        self.assertTrue(manual.exists())
        self.assertFalse(managed.exists())
        self.assertNotIn("ruff", self.deps().records.get("mason", {}))

    def test_clean_mason_uses_the_package_transaction(self):
        self.save_config()
        self.selection({})
        package = self.owned_mason("ruff")
        idle = {"sessions": [], "terminals": [], "previews": [],
                "workspaces": [], "unknown": False}
        with patch.object(maintenance, "activity", return_value=idle), \
                patch.object(maintenance, "apply_package_uninstall",
                             wraps=maintenance.apply_package_uninstall) as apply:
            result = maintenance.clean_mason(self.app, ["ruff"], False, confirmed=True)
        self.assertEqual(result["errors"], [])
        apply.assert_called_once()
        self.assertFalse(package.exists())
        self.assertFalse((self.app.RUNTIME_DATA / "mason-selected.txt").read_text().strip())

    def test_named_mason_removal_blocks_running_work(self):
        config = self.catalog.default_config()
        config["preset"] = "custom"
        for values in config["languages"].values():
            for role in values:
                values[role] = False
        config["languages"]["python"]["lsp"] = True
        renorm_config.save(self.app, config)
        self.selection({})
        self.receipt("ruff", "0.17.7")
        plan = maintenance.plan_mason_removal(self.app, ["ruff"])
        self.assertEqual(plan["errors"], [])
        self.receipt("marksman", "2026-02-08")
        deps = self.deps()
        deps.sync_mason_records(["marksman"])
        plan = maintenance.plan_mason_removal(self.app, ["marksman"])
        self.assertEqual(plan["errors"], [])
        self.manager.socket.parent.mkdir(parents=True)
        with self.running_workspace():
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
        config = self.app.CONFIG / "settings.json"
        config.write_text("{}")
        data, cache, state = self.app.DATA, self.app.CACHE, self.app.STATE
        socket = Path(self.app.zellij_env(False)["ZELLIJ_SOCKET_DIR"])
        for directory in (data, cache, state / "nvim", state / "managed", socket):
            directory.mkdir(parents=True)
        (state / "dependencies.json").write_text("{}")
        originals = [data, cache, socket]
        originals.extend(Path(item["path"])
                         for item in maintenance._uninstall_state_items(self.app))
        originals.extend(Path(item["path"])
                         for item in maintenance._uninstall_config_items(
                             self.app, [], keep_config=False))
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

    def test_default_uninstall_removes_managed_data_and_preserves_external(self):
        self.save_config()
        self.selection({"nvim": "/usr/bin/nvim"})
        runtime = self.app.RUNTIME_DATA
        (runtime / "marker").write_text("runtime")
        (self.app.CACHE / "preview").mkdir(parents=True)
        (self.app.CACHE / "preview/file").write_text("cache")
        (self.app.STATE / "nvim").mkdir()
        (self.app.STATE / "nvim/log").write_text("log")
        (self.app.STATE / "managed").mkdir()
        (self.app.STATE / "managed/index.json").write_text(json.dumps({
            "version": 3, "workspaces": {}, "terminals": {}}))
        (self.app.STATE / "dependencies.json").write_text("{}")
        config_file = renorm_config.config_path(self.app)
        settings = self.app.CONFIG / "settings.json"
        local = self.app.CONFIG / "local.lua"
        settings.write_text('{"version": 1}\n')
        local.write_text("-- user customization\n")
        link = self.app.CONFIG / "nvim"
        target = self.base / "checkout/nvim"
        target.mkdir(parents=True)
        link.symlink_to(target)
        self.app.paths = lambda: {self.app.ENTRY: self.base / "checkout/bin/renorm",
                                  link: target}
        self.app.ENTRY.parent.mkdir(parents=True, exist_ok=True)
        self.app.ENTRY.symlink_to(self.base / "checkout/bin/renorm")
        bashrc = self.app.HOME / ".bashrc"
        bashrc.parent.mkdir(parents=True, exist_ok=True)
        bashrc.write_bytes(b"export KEEP_ME=1\n" + self.app.LEGACY_BASH_HOOK)
        self.app.MANIFEST.write_text(json.dumps({
            "root": str(ROOT),
            "links": {str(self.app.ENTRY): str(self.base / "checkout/bin/renorm"),
                      str(link): str(target)},
            "bash_hook": {"path": str(bashrc.resolve())},
        }))
        project = self.base / "project/file.txt"
        project.parent.mkdir(parents=True)
        project.write_text("project")
        shared = self.base / "shared/tool"
        shared.parent.mkdir(parents=True)
        shared.write_text("shared")
        unknown = self.app.CONFIG / "custom.txt"
        unknown.write_text("custom")

        plan = maintenance.uninstall(self.app, True)
        self.assertIn("config", {item["category"] for item in plan["items"]})
        maintenance.apply_uninstall(self.app, plan)
        self.assertFalse(runtime.exists())
        self.assertFalse(self.app.CACHE.exists())
        self.assertFalse((self.app.STATE / "managed").exists())
        self.assertFalse((self.app.STATE / "dependencies.json").exists())
        self.assertFalse(config_file.exists())
        self.assertFalse(settings.exists())
        self.assertFalse(local.exists())
        self.assertFalse(self.app.MANIFEST.exists())
        self.assertFalse(link.is_symlink())
        self.assertFalse(self.app.ENTRY.is_symlink())
        self.assertEqual(bashrc.read_bytes(), b"export KEEP_ME=1\n")
        self.assertEqual(project.read_text(), "project")
        self.assertEqual(shared.read_text(), "shared")
        self.assertEqual(unknown.read_text(), "custom")

    def test_keep_config_uninstall_preserves_user_configuration(self):
        self.save_config()
        self.selection({})
        runtime = self.app.RUNTIME_DATA
        (runtime / "marker").write_text("runtime")
        settings = self.app.CONFIG / "settings.json"
        local = self.app.CONFIG / "local.lua"
        lock = self.app.CONFIG / "settings.lock"
        legacy = self.app.CONFIG / "menu-theme"
        unknown = self.app.CONFIG / "custom.txt"
        settings.write_text('{"version": 1, "menu_theme": "light"}\n')
        local.write_text("-- user customization\n")
        lock.write_text("")
        legacy.write_text("light\n")
        unknown.write_text("custom\n")
        link = self.app.CONFIG / "nvim"
        target = self.base / "checkout/nvim"
        target.mkdir(parents=True)
        link.symlink_to(target)
        self.app.paths = lambda: {link: target}
        self.app.MANIFEST.write_text(json.dumps({
            "root": str(ROOT), "links": {str(link): str(target)}}))
        plan = maintenance.plan_uninstall(self.app, keep_config=True)
        self.assertTrue(plan["keep_config"])
        maintenance.apply_uninstall(self.app, plan)
        self.assertEqual(settings.read_text(), '{"version": 1, "menu_theme": "light"}\n')
        self.assertEqual(local.read_text(), "-- user customization\n")
        self.assertEqual(legacy.read_text(), "light\n")
        self.assertEqual(unknown.read_text(), "custom\n")
        self.assertTrue(renorm_config.config_path(self.app).is_file())
        self.assertFalse(lock.exists())
        self.assertFalse(link.is_symlink())
        self.assertFalse(runtime.exists())
        self.assertFalse(self.app.MANIFEST.exists())
        self.assertFalse(self.app.STATE.exists())

    def test_uninstall_removes_only_recognized_private_filetype_configuration(self):
        self.save_config()
        self.selection({})
        ftplugin = self.app.CONFIG / "after/ftplugin"
        ftplugin.mkdir(parents=True)
        recognized = [ftplugin / "python.lua", ftplugin / "alpha_beta-2.lua"]
        for path in recognized:
            path.write_text("vim.opt_local.tabstop = 4\n")
        unknown = ftplugin / "notes.txt"
        unknown.write_text("user notes\n")
        invalid_name = ftplugin / "bad.name.lua"
        invalid_name.write_text("vim.opt_local.tabstop = 2\n")
        nested = ftplugin / "nested" / "extra.lua"
        nested.parent.mkdir()
        nested.write_text("nested\n")
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "keep.lua").write_text("outside\n")
        linked = ftplugin / "linked.lua"
        linked.symlink_to(outside / "keep.lua")

        keep = maintenance.plan_uninstall(self.app, keep_config=True)
        self.assertFalse(any(Path(item["path"]).is_relative_to(self.app.CONFIG / "after")
                             for item in keep["items"]))
        maintenance.apply_uninstall(self.app, keep)
        self.assertTrue(all(path.is_file() for path in recognized))

        plan = maintenance.plan_uninstall(self.app, keep_config=False)
        config_paths = {Path(item["path"]) for item in plan["items"] if item["category"] == "config"}
        self.assertTrue(set(recognized) <= config_paths)
        self.assertTrue(config_paths.isdisjoint({unknown, invalid_name, nested, linked}))
        maintenance.apply_uninstall(self.app, plan)
        self.assertTrue(all(not path.exists() for path in recognized))
        self.assertEqual(unknown.read_text(), "user notes\n")
        self.assertEqual(invalid_name.read_text(), "vim.opt_local.tabstop = 2\n")
        self.assertEqual(nested.read_text(), "nested\n")
        self.assertEqual((outside / "keep.lua").read_text(), "outside\n")
        self.assertEqual(linked.readlink(), outside / "keep.lua")
        self.assertTrue(ftplugin.is_dir())

    def test_private_filetype_uninstall_prunes_only_owned_empty_directories(self):
        self.save_config()
        self.selection({})
        ftplugin = self.app.CONFIG / "after/ftplugin"
        ftplugin.mkdir(parents=True)
        (ftplugin / "python.lua").write_text("vim.opt_local.expandtab = true\n")
        plan = maintenance.plan_uninstall(self.app, keep_config=False)
        self.assertIn(ftplugin / "python.lua",
                      {Path(item["path"]) for item in plan["items"] if item["category"] == "config"})
        maintenance.apply_uninstall(self.app, plan)
        self.assertFalse((self.app.CONFIG / "after").exists())
        self.assertFalse(self.app.CONFIG.exists())

    def test_keep_config_preserves_empty_private_filetype_directories(self):
        self.save_config()
        ftplugin = self.app.CONFIG / "after/ftplugin"
        ftplugin.mkdir(parents=True)
        plan = maintenance.plan_uninstall(self.app, keep_config=True)
        maintenance.apply_uninstall(self.app, plan)
        self.assertTrue(ftplugin.is_dir())
        self.assertTrue((self.app.CONFIG / "after").is_dir())

    def test_uninstall_does_not_follow_private_filetype_directory_symlinks(self):
        outside = self.base / "outside-ftplugin"
        outside.mkdir()
        protected = outside / "python.lua"
        protected.write_text("outside\n")
        for directory in ("after", "ftplugin"):
            with self.subTest(directory=directory):
                if self.app.CONFIG.exists():
                    shutil.rmtree(self.app.CONFIG)
                self.save_config()
                if directory == "after":
                    (self.app.CONFIG / "after").symlink_to(outside, target_is_directory=True)
                else:
                    (self.app.CONFIG / "after").mkdir()
                    (self.app.CONFIG / "after/ftplugin").symlink_to(outside, target_is_directory=True)
                plan = maintenance.plan_uninstall(self.app, keep_config=False)
                config_paths = {Path(item["path"]) for item in plan["items"] if item["category"] == "config"}
                self.assertNotIn(protected, config_paths)
                maintenance.apply_uninstall(self.app, plan)
                self.assertEqual(protected.read_text(), "outside\n")
                self.assertTrue((self.app.CONFIG / "after").exists())
        self.assertEqual(sorted(path.name for path in outside.iterdir()), ["python.lua"])

    def test_uninstall_rejects_filetype_parents_replaced_by_symlink_after_plan(self):
        for directory in ("after", "ftplugin"):
            with self.subTest(directory=directory):
                if self.app.CONFIG.exists():
                    shutil.rmtree(self.app.CONFIG)
                if self.app.STATE.exists():
                    shutil.rmtree(self.app.STATE)
                self.app.STATE.mkdir(parents=True)
                self.save_config()
                ftplugin = self.app.CONFIG / "after/ftplugin"
                ftplugin.mkdir(parents=True)
                planned = ftplugin / "python.lua"
                planned.write_text("planned private setting\n")
                outside = self.base / f"outside-after-plan-{directory}"
                outside.mkdir()
                external = outside / "python.lua"
                external.write_text("external file must stay untouched\n")
                external.chmod(0o640)
                before = external.stat()
                plan = maintenance.plan_uninstall(self.app, keep_config=False)
                item = next(item for item in plan["items"] if item["path"] == str(planned))
                self.assertIn("identity", item)
                if directory == "after":
                    shutil.rmtree(self.app.CONFIG / "after")
                    (self.app.CONFIG / "after").symlink_to(outside, target_is_directory=True)
                else:
                    shutil.rmtree(ftplugin)
                    ftplugin.symlink_to(outside, target_is_directory=True)
                with self.assertRaises(RuntimeError):
                    maintenance.apply_uninstall(self.app, plan)
                after = external.stat()
                self.assertEqual(external.read_text(), "external file must stay untouched\n")
                self.assertEqual((stat.S_IMODE(after.st_mode), after.st_ino, after.st_mtime_ns),
                                 (stat.S_IMODE(before.st_mode), before.st_ino, before.st_mtime_ns))
                self.assertEqual(sorted(path.name for path in outside.iterdir()), ["python.lua"])
                self.assertTrue(maintenance._clean_journal(self.app).exists())

    def test_uninstall_rejects_filetype_file_replaced_after_plan(self):
        self.save_config()
        ftplugin = self.app.CONFIG / "after/ftplugin"
        ftplugin.mkdir(parents=True)
        planned = ftplugin / "python.lua"
        planned.write_text("planned private setting\n")
        outside = self.base / "outside-file-after-plan"
        outside.mkdir()
        external = outside / "python.lua"
        external.write_text("external replacement\n")
        before = external.stat()
        plan = maintenance.plan_uninstall(self.app, keep_config=False)
        planned.unlink()
        planned.symlink_to(external)
        with self.assertRaisesRegex(RuntimeError, "Private filetype file changed before removal"):
            maintenance.apply_uninstall(self.app, plan)
        after = external.stat()
        self.assertEqual(external.read_text(), "external replacement\n")
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertTrue(planned.is_symlink())
        self.assertEqual(planned.readlink(), external)

    def test_uninstall_rejects_overlapping_roots_before_removal(self):
        app = self.app
        self.save_config()
        custom = app.CONFIG / "custom.txt"
        custom.write_text("keep")
        alias = self.base / "alias"
        alias.symlink_to(app.CONFIG.parent)
        for changes in ({"DATA": app.CONFIG}, {"CACHE": alias / app.CONFIG.name},
                        {"DATA": app.CONFIG / "nested/renormterm"},
                        {"CONFIG": app.DATA / "nested/renormterm"},
                        {"CACHE": app.STATE}, {"CONFIG": app.STATE},
                        {"DATA": app.STATE.parent.parent},
                        {"zellij_env": lambda make: {"ZELLIJ_SOCKET_DIR": str(app.CONFIG)}}):
            with self.subTest(changes=changes), patch.multiple(app, **changes):
                for keep in (True, False):
                    with self.assertRaisesRegex(RuntimeError, "overlap"):
                        maintenance.plan_uninstall(app, keep_config=keep)
        self.assertEqual(custom.read_text(), "keep")
        self.assertTrue(renorm_config.config_path(app).is_file())

    def test_uninstall_dry_run_reports_shell_hook_removal_status(self):
        self.save_config()
        bashrc = self.app.HOME / ".bashrc"
        bashrc.parent.mkdir(parents=True, exist_ok=True)
        bashrc.write_bytes(b"export USER=1\n" + self.app.BASH_HOOK)
        zshrc = self.app.HOME / ".zshrc"
        modified_zsh = (b"# manual\n" + self.app.ZSH_HOOK).replace(
            b"__RENORM_SHELL_HOOK_LOADED", b"__USER_EDITED")
        zshrc.write_bytes(modified_zsh)
        profile = self.app.HOME / ".profile"
        external = self.base / "external/.bashrc"
        external.parent.mkdir(parents=True)
        external.write_bytes(self.app.BASH_HOOK)
        linked = self.app.HOME / ".bash_login"
        linked_target = self.base / "external/.bash-login"
        linked_target.write_bytes(self.app.BASH_HOOK)
        linked.symlink_to(linked_target)
        records = [
            {"path": str(bashrc.resolve()), "shell": "bash",
             "separator": False, "created": False},
            {"path": str(zshrc.resolve()), "shell": "zsh",
             "separator": False, "created": False},
            {"path": str(profile.resolve()), "shell": "bash",
             "separator": False, "created": False},
            {"path": str(external.resolve()), "shell": "bash",
             "separator": False, "created": False},
            {"path": str(linked), "shell": "bash",
             "separator": False, "created": False},
        ]
        self.app.MANIFEST.write_text(json.dumps({
            "root": str(ROOT), "links": {}, "shell_hooks": records}))
        plan = maintenance.uninstall(self.app, True)
        output = sys.stdout.getvalue()
        self.assertIn(f"Remove recorded Bash hook: {bashrc.resolve()}", output)
        self.assertIn(
            f"Keep recorded Zsh hook: {zshrc.resolve()} "
            "(hook was modified or duplicated)", output)
        self.assertIn(
            f"Keep recorded Bash hook: {profile.resolve()} (startup file is missing)",
            output)
        self.assertIn(
            f"Keep recorded Bash hook: {external.resolve()} "
            "(unsafe or unrecognized startup path)", output)
        self.assertIn(
            f"Keep recorded Bash hook: {linked} "
            "(startup file was replaced with a symlink)", output)
        actions = {item["path"]: item for item in plan["shell_hook_actions"]}
        self.assertEqual(actions[str(bashrc.resolve())]["action"], "remove")
        for path in (str(zshrc.resolve()), str(profile.resolve()),
                     str(external.resolve()), str(linked)):
            self.assertEqual(actions[path]["action"], "keep")
        self.assertEqual(bashrc.read_bytes(), b"export USER=1\n" + self.app.BASH_HOOK)
        maintenance.apply_uninstall(self.app, plan)
        self.assertEqual(bashrc.read_bytes(), b"export USER=1\n")
        self.assertEqual(zshrc.read_bytes(), modified_zsh)
        self.assertEqual(external.read_bytes(), self.app.BASH_HOOK)
        self.assertTrue(linked.is_symlink())
        self.assertEqual(linked_target.read_bytes(), self.app.BASH_HOOK)

    def test_uninstall_skips_non_regular_known_config_entries(self):
        self.save_config()
        config_path = renorm_config.config_path(self.app)
        config_path.unlink()
        config_path.mkdir()
        (config_path / "keep").write_text("config directory\n")
        settings = self.app.CONFIG / "settings.json"
        settings.mkdir()
        (settings / "keep").write_text("settings directory\n")
        lock = self.app.CONFIG / "settings.lock"
        lock.mkdir()
        (lock / "keep").write_text("lock directory\n")
        external = self.base / "external.lua"
        external.write_text("user lua\n")
        local = self.app.CONFIG / "local.lua"
        local.symlink_to(external)
        self.app.MANIFEST.write_text(json.dumps({"root": str(ROOT), "links": {}}))
        plan = maintenance.uninstall(self.app, True)
        self.assertEqual([item for item in plan["items"]
                          if item["category"] == "config"], [])
        maintenance.apply_uninstall(self.app, plan)
        self.assertEqual((config_path / "keep").read_text(), "config directory\n")
        self.assertEqual((settings / "keep").read_text(), "settings directory\n")
        self.assertEqual((lock / "keep").read_text(), "lock directory\n")
        self.assertTrue(local.is_symlink())
        self.assertEqual(external.read_text(), "user lua\n")

    def test_uninstall_blocks_manual_mason_until_removed_elsewhere(self):
        self.save_config()
        self.selection({})
        self.receipt("marksman", "2026-02-08")
        self.app.MANIFEST.write_text(json.dumps({"root": str(ROOT), "links": {}}))
        plan = maintenance.plan_uninstall(self.app)
        self.assertTrue(any("Manual Mason" in message or "Manual or unverified Mason" in message
                            for message in plan["blockers"]))
        with self.assertRaisesRegex(RuntimeError, "Mason"):
            maintenance.apply_uninstall(self.app, plan)
        self.assertTrue(self.app.RUNTIME_DATA.is_dir())
        package = self.app.RUNTIME_DATA / "mason/packages/marksman"
        shutil.rmtree(package)
        retry = maintenance.plan_uninstall(self.app)
        self.assertFalse(retry["blockers"])
        maintenance.apply_uninstall(self.app, retry)
        self.assertFalse(self.app.RUNTIME_DATA.exists())

    def test_unregistered_uninstall_removes_managed_leftovers(self):
        self.save_config()
        self.app.RUNTIME_DATA.mkdir(parents=True)
        (self.app.RUNTIME_DATA / "marker").write_text("runtime")
        self.app.CACHE.mkdir(parents=True)
        (self.app.CACHE / "marker").write_text("cache")
        plan = maintenance.plan_uninstall(self.app)
        self.assertFalse(plan["registered"])
        self.assertTrue(any(item["category"] == "runtime" for item in plan["items"]))
        maintenance.apply_uninstall(self.app, plan)
        self.assertFalse(self.app.CACHE.exists())
        self.assertFalse(self.app.RUNTIME_DATA.exists())
        self.assertFalse(renorm_config.config_path(self.app).exists())

    def test_uninstall_requires_confirmation_without_yes(self):
        self.save_config()
        self.app.MANIFEST.write_text(json.dumps({"root": str(ROOT), "links": {}}))
        with patch.object(os, "isatty", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "Use --yes"):
                maintenance.uninstall(self.app, False, yes=False)
        with patch("builtins.input", return_value="n"):
            with patch.object(os, "isatty", return_value=True):
                with self.assertRaisesRegex(RuntimeError, "cancelled"):
                    maintenance.uninstall(self.app, False, yes=False)
        result = maintenance.uninstall(self.app, False, yes=True)
        self.assertEqual(result["kind"], "uninstall")

    def test_application_upgrade_uses_configured_shared_preference(self):
        config = self.catalog.default_config()
        config["dependencies"]["overrides"]["nvim"] = "shared"
        runtime = self.runtime()
        private = fake_tool(runtime / "tools/nvim" / self.deps().release_entry("nvim"),
                            "nvim", "NVIM v0.13.0")
        shared = fake_tool(self.base / "shared/nvim", "nvim", "NVIM v0.13.0")
        self.selection({"nvim": str(private.relative_to(runtime))},
                       releases={"nvim": self.deps().releases["nvim"]["sha256"]},
                       verified={"nvim": renorm_deps.signature(private)})
        options = self.dependency_options(config)
        options.application_upgrade = True
        options.repair = ["nvim"]
        with patch.object(renorm_config, "load", return_value=None), \
                patch.object(renorm_config, "from_options", return_value=config), \
                patch.dict(os.environ, {"PATH": f"{shared.parent}:/usr/bin:/bin"}), \
                redirect_stdout(io.StringIO()):
            _deps, selected, actions, _policy = self.app.dependency_plan(options)
        self.assertEqual(selected["nvim"], shared)
        self.assertNotIn("nvim", actions)

    def test_application_upgrade_refreshes_an_old_private_nvim_pin(self):
        config = self.catalog.default_config()
        path = self.app.RUNTIME_DATA / "tools/nvim" / self.deps().release_entry("nvim")
        path.parent.mkdir(parents=True)
        path.write_text("#!/bin/sh\nprintf '%s\n' 'NVIM v0.12.6'\n")
        path.chmod(0o755)
        self.selection({"nvim": str(path.relative_to(self.app.RUNTIME_DATA))},
                       releases={"nvim": "0" * 64},
                       verified={"nvim": renorm_deps.signature(path)})
        options = self.dependency_options(config)
        options.application_upgrade = True
        options.repair = ["nvim"]
        with patch.object(renorm_config, "load", return_value=None), \
                redirect_stdout(io.StringIO()):
            _deps, selected, actions, policy = self.app.dependency_plan(options)
        self.assertIn("nvim", actions)
        self.assertEqual(actions["nvim"][0], "private")

    def test_private_to_shared_without_pruning_keeps_the_private_copy(self):
        runtime = self.runtime()
        private = fake_tool(runtime / "tools/nvim" / self.deps().release_entry("nvim"), "nvim", "NVIM v0.13.0")
        shared = fake_tool(self.base / "shared/nvim", "nvim", "NVIM v0.13.0")
        self.selection({"nvim": str(private.relative_to(runtime))},
                       releases={"nvim": "0" * 64},
                       verified={"nvim": renorm_deps.signature(private)})
        policy = {"default": "private", "overrides": {"nvim": "shared"}}
        self.app.setup_runtime(self.deps(), {"nvim": shared}, {}, True)
        self.assertTrue(private.is_file())
        self.assertTrue(renorm_deps.command_matches(runtime, "nvim", shared))
        data = json.loads((runtime / "dependencies.json").read_text())
        self.assertEqual(data["selected"]["nvim"], str(shared))
        self.assertEqual(data["releases"]["nvim"], "0" * 64)
        self.assertEqual(data["verified"]["nvim"], renorm_deps.signature(private))

    def test_simultaneous_shared_switches_and_unused_pruning(self):
        runtime = self.runtime()
        private_nvim = fake_tool(runtime / "tools/nvim" / self.deps().release_entry("nvim"),
                                 "nvim", "NVIM v0.13.0")
        private_pandoc = fake_tool(runtime / "tools/pandoc/pandoc", "pandoc", "pandoc 3.14")
        unused = fake_tool(runtime / "tools/old/old", "old", "old 1")
        shared_nvim = fake_tool(self.base / "shared/nvim", "nvim", "NVIM v0.13.0")
        shared_pandoc = fake_tool(self.base / "shared/pandoc", "pandoc", "pandoc 3.14")
        self.selection({"nvim": str(private_nvim.relative_to(runtime)),
                        "pandoc": str(private_pandoc.relative_to(runtime))},
                       releases={"nvim": "0" * 64, "pandoc": "1" * 64},
                       verified={"nvim": renorm_deps.signature(private_nvim),
                                 "pandoc": renorm_deps.signature(private_pandoc)})
        policy = {"default": "private", "overrides": {"nvim": "shared", "pandoc": "shared"}}
        self.app.setup_runtime(self.deps(), {"nvim": shared_nvim, "pandoc": shared_pandoc},
                               {}, True, drop={"nvim", "pandoc", "old"})
        self.assertFalse((runtime / "tools/nvim").exists())
        self.assertFalse((runtime / "tools/pandoc").exists())
        self.assertFalse((runtime / "tools/old").exists())
        self.assertTrue(renorm_deps.command_matches(runtime, "nvim", shared_nvim))
        self.assertTrue(renorm_deps.command_matches(runtime, "pandoc", shared_pandoc))
        self.assertFalse((runtime / "commands/old").exists())
        data = json.loads((runtime / "dependencies.json").read_text())
        self.assertEqual(data["selected"]["nvim"], str(shared_nvim))
        self.assertEqual(data["selected"]["pandoc"], str(shared_pandoc))
        self.assertNotIn("nvim", data.get("releases") or {})
        self.assertNotIn("pandoc", data.get("releases") or {})

    def test_shared_to_private_installs_and_switches_the_wrapper(self):
        runtime = self.runtime()
        shared = fake_tool(self.base / "shared/nvim", "nvim", "NVIM v0.13.0")
        self.selection({"nvim": str(shared)}, policy={"default": "shared", "overrides": {"nvim": "shared"}},
                       verified={"nvim": renorm_deps.signature(shared)})
        deps = self.deps()
        policy = {"default": "shared", "overrides": {"nvim": "private"}}

        def unpack(_deps, name, target, archive=None):
            return fake_tool(target / deps.release_entry(name), name, "NVIM v0.13.0")

        with patch.object(renorm_deps.Dependencies, "unpack", unpack):
            self.app.setup_runtime(deps, {"nvim": shared}, {"nvim": ("private", None)},
                                   True)
        private = runtime / "tools/nvim" / self.deps().release_entry("nvim")
        self.assertTrue(private.is_file())
        self.assertTrue(renorm_deps.command_matches(runtime, "nvim", private))
        data = json.loads((runtime / "dependencies.json").read_text())
        self.assertEqual(data["selected"]["nvim"],
                         str(private.relative_to(runtime)))
        self.assertEqual((data.get("releases") or {}).get("nvim"),
                         deps.releases["nvim"]["sha256"])

    def test_shared_to_private_reuses_retained_copy_without_unpacking(self):
        runtime = self.runtime()
        shared = fake_tool(self.base / "shared/nvim", "nvim", "NVIM v0.13.0")
        private = fake_tool(runtime / "tools/nvim" / self.deps().release_entry("nvim"),
                            "nvim", "NVIM v0.13.0")
        self.selection({"nvim": str(shared)},
                       policy={"default": "shared", "overrides": {"nvim": "shared"}})
        self.deps().ensure_command("nvim", shared)
        pin = self.deps().releases["nvim"]["sha256"]
        saved = json.loads((runtime / "dependencies.json").read_text())
        saved["releases"] = {"nvim": pin}
        saved["verified"] = {"nvim": renorm_deps.signature(private)}
        (runtime / "dependencies.json").write_text(json.dumps(saved))
        deps = self.deps()
        with patch.object(renorm_deps.Dependencies, "unpack",
                          side_effect=AssertionError("unexpected private download")):
            self.app.setup_runtime(deps, {"nvim": private}, {}, True)
        self.assertTrue(renorm_deps.command_matches(runtime, "nvim", private))
        data = json.loads((runtime / "dependencies.json").read_text())
        self.assertEqual(data["selected"]["nvim"], str(private.relative_to(runtime)))
        self.assertEqual((data.get("releases") or {}).get("nvim"), pin)
        self.assertTrue(private.is_file())

    def test_failed_provider_switch_preserves_the_previous_runtime(self):
        runtime = self.runtime()
        private = fake_tool(runtime / "tools/nvim" / self.deps().release_entry("nvim"),
                            "nvim", "NVIM v0.13.0")
        self.selection({"nvim": str(private.relative_to(runtime))},
                       releases={"nvim": "0" * 64},
                       verified={"nvim": renorm_deps.signature(private)})
        renorm_deps.write_selection(runtime, {"nvim": str(private.relative_to(runtime))},
                                    {"default": "private", "overrides": {}})
        before = (runtime / "dependencies.json").read_text()
        before_wrapper = (runtime / "commands/nvim").read_text()
        invalid = self.base / "invalid/nvim"
        invalid.parent.mkdir()
        invalid.write_text("not executable\n")
        with self.assertRaisesRegex(RuntimeError, "staged execution target is unavailable"):
            self.app.setup_runtime(self.deps(), {"nvim": invalid},
                                   {}, True)
        self.assertEqual((runtime / "dependencies.json").read_text(), before)
        self.assertEqual((runtime / "commands/nvim").read_text(), before_wrapper)

    def test_invalid_private_mason_receipt_is_not_selected_before_commit(self):
        runtime = self.runtime()
        package = self.packaged_mason("ruff", "ruff", "0.17.7")
        receipt = package / "mason-receipt.json"
        receipt.write_text(json.dumps({
            "source": {"id": "pkg:github/example/ruff@0.1.0"}}))
        deps = self.deps()
        deps.records.pop("mason", None)
        deps.store()
        deps = self.deps()
        decision = deps.resolve("ruff", policy="private")
        self.assertIsNone(decision["target"])
        self.assertEqual(decision["status"], "incompatible")
        self.assertIn("receipt version", decision["error"])

        receipt.write_text(json.dumps({"source": {
            "id": "pkg:github/example/ruff@0.17.7"}}))
        decision = self.deps().resolve("ruff", policy="private")
        self.assertIsNone(decision["target"])
        self.assertIn("ownership record", decision["error"])

        self.selection({"ruff": "mason/bin/ruff"})
        with patch.object(renorm_validation, "command_tools", return_value={"ruff"}):
            status = self.app.startup_validation("workspace")
        self.assertFalse(status["tools"]["ruff"]["ok"])
        self.assertIn("ownership record", status["tools"]["ruff"]["error"])
        self.assertEqual(self.deps().saved()["selected"]["ruff"], "mason/bin/ruff")

    def test_private_mason_companion_wrapper_survives_staging(self):
        runtime = self.runtime()
        package = runtime / "mason/packages/pyright"
        fake_tool(package / "pyright-langserver", "pyright", "pyright 1.1.414")
        fake_tool(package / "pyright", "pyright", "pyright 1.1.414")
        (runtime / "mason/bin").mkdir(parents=True)
        (runtime / "mason/bin/pyright-langserver").symlink_to(
            "../packages/pyright/pyright-langserver")
        (runtime / "mason/bin/pyright").symlink_to(
            "../packages/pyright/pyright")
        (runtime / "mason-selected.txt").write_text("pyright\n")
        self.selection({"pyright": "mason/bin/pyright-langserver"},
                       releases={}, verified={})
        policy = {"overrides": {"pyright": "private"}}
        self.app.setup_runtime(
            self.deps(), {"pyright": runtime / "mason/bin/pyright-langserver"},
            {}, True, mason_selection=["pyright"])
        self.assertTrue(renorm_deps.command_matches(
            runtime, "pyright", "mason/bin/pyright"))
        self.assertNotIn(".candidate-", (runtime / "commands/pyright").read_text())
        data = json.loads((runtime / "dependencies.json").read_text())
        self.assertNotIn("pyright", data["verified"])
        self.assertNotIn("pyright", data["releases"])

    def test_private_mason_version_alias_matches_make_runtime_noop(self):
        runtime = self.runtime()
        package = runtime / "mason/packages/pyright"
        fake_tool(package / "pyright-langserver", "pyright", "pyright 1.1.414")
        fake_tool(package / "pyright", "pyright", "pyright 1.1.414")
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/pyright@1.1.414"}}))
        bin_dir = runtime / "mason/bin"
        bin_dir.mkdir(parents=True)
        for name in ("pyright", "pyright-langserver"):
            (bin_dir / name).symlink_to(f"../packages/pyright/{name}")
        deps = self.deps()
        deps.sync_mason_records(["pyright"], before={}, packages=deps.mason_receipts())
        selected = {"pyright": "mason/bin/pyright-langserver"}
        renorm_deps.write_selection(
            runtime, selected,
            {"schema": 3, "selected": selected, "verified": {}, "releases": {}},
            aliases=renorm_deps.mason_wrapper_aliases(deps, selected, runtime))
        (runtime / "mason-selected.txt").write_text("pyright\n")
        (runtime / ".locks").write_text(self.app.lock_hash(["pyright"]))
        inode = runtime.stat().st_ino
        checked = []
        with patch.object(self.app, "editor_check",
                          lambda path, **kwargs: checked.append(path)):
            result = self.app.setup_runtime(
                deps, {"pyright": runtime / "mason/bin/pyright-langserver"},
                {}, False, mason_selection=["pyright"], prepare=True)
        self.assertIsNone(result)
        self.assertFalse(list(self.app.DATA.glob(".candidate-*")))
        self.assertEqual(runtime.stat().st_ino, inode)
        self.assertEqual(checked, [runtime])
        self.assertTrue(renorm_deps.command_matches(
            runtime, "pyright", "mason/bin/pyright"))
        self.assertTrue(renorm_deps.command_matches(
            runtime, "pyright-langserver", "mason/bin/pyright-langserver"))

    def test_lua_launcher_relocates_after_staging_promotion(self):
        candidate = self.base / ".candidate-test"
        staging = candidate / "runtime"
        _package, _launcher = self.lua_package(staging)
        promoted = self.base / "promoted"
        candidate.rename(promoted)
        runtime = promoted / "runtime"
        launcher = runtime / "mason/packages/lua-language-server/lua-language-server"
        self.assertNotEqual(subprocess.run(
            [launcher, "--version"], capture_output=True).returncode, 0)
        self.assertTrue(renorm_platform.needs_lua_launcher_repair(runtime))
        renorm_platform.repair_lua_launcher(runtime)
        self.assertFalse(renorm_platform.needs_lua_launcher_repair(runtime))
        self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)
        self.assertNotIn(".candidate-", launcher.read_text())
        launcher.chmod(0o644)
        self.assertTrue(renorm_platform.needs_lua_launcher_repair(runtime))
        renorm_platform.repair_lua_launcher(runtime)
        self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)
        self.assertEqual(subprocess.check_output(
            [launcher, "--version"], text=True).strip(), "3.19.4")

    def test_sync_editor_check_repairs_linux_lua_launcher(self):
        runtime = self.runtime()
        _package, launcher = self.owned_lua(
            runtime, self.base / ".candidate-old/runtime")
        calls = []
        with patch.object(self.app, "editor_check", self.real_editor_check), \
                patch.object(self.app, "verify_lua_cache_path", lambda _runtime: None), \
                patch.object(self.app, "nvim_env", lambda _runtime: {}), \
                patch.object(self.app, "run",
                             side_effect=lambda *args, **kwargs: calls.append(args)):
            self.real_editor_check(runtime, sync=True)
        self.assertNotIn(".candidate-", launcher.read_text())
        self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)
        self.assertIn((runtime / "mason/bin/lua-language-server", "--version"),
                      calls)

    def test_pinned_lua_package_relocates_after_staging_promotion(self):
        source = (Path(os.environ.get("RENORM_DATA")
                       or Path.home() / ".local/share/renormterm/runtime")
                  / "mason/packages/lua-language-server")
        if not (source / "libexec/bin/lua-language-server").is_file():
            self.skipTest("the pinned LuaLS package is not installed")
        expected = next(line.rsplit("@", 1)[1]
                        for line in (ROOT / "deps/mason.txt").read_text().splitlines()
                        if line.startswith("lua-language-server@"))
        candidate = self.base / ".candidate-pinned"
        runtime = candidate / "runtime"
        package = runtime / "mason/packages/lua-language-server"
        shutil.copytree(source, package)
        launcher = package / "lua-language-server"
        launcher.write_text(
            '#!/usr/bin/env bash\nexec "'
            f'{runtime}/mason/packages/lua-language-server/libexec/bin/lua-language-server" "$@"\n')
        launcher.chmod(0o755)
        candidate.rename(self.base / "pinned-promoted")
        runtime = self.base / "pinned-promoted/runtime"
        launcher = runtime / "mason/packages/lua-language-server/lua-language-server"
        renorm_platform.repair_lua_launcher(runtime)
        self.assertEqual(subprocess.check_output(
            [launcher, "--version"], text=True).strip(), expected)

    def test_existing_pinned_lua_package_is_repaired_without_reinstall(self):
        source = (Path(os.environ.get("RENORM_DATA")
                       or Path.home() / ".local/share/renormterm/runtime")
                  / "mason/packages/lua-language-server")
        if not (source / "libexec/bin/lua-language-server").is_file():
            self.skipTest("the pinned LuaLS package is not installed")
        expected = next(line.rsplit("@", 1)[1]
                        for line in (ROOT / "deps/mason.txt").read_text().splitlines()
                        if line.startswith("lua-language-server@"))
        runtime = self.runtime()
        package = runtime / "mason/packages/lua-language-server"
        shutil.copytree(source, package)
        launcher = package / "lua-language-server"
        launcher.write_text(
            '#!/usr/bin/env bash\nexec "'
            f'{self.base}/.candidate-old/runtime/mason/packages/lua-language-server'
            '/libexec/bin/lua-language-server" "$@"\n')
        launcher.chmod(0o755)
        receipt = package / "mason-receipt.json"
        before = receipt.read_bytes()
        link = runtime / "mason/bin/lua-language-server"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to("../packages/lua-language-server/lua-language-server")
        deps = self.deps()
        meta = deps.mason_receipts()["lua-language-server"]
        deps.records["mason"] = {"lua-language-server": {
            key: meta[key] for key in ("source", "version", "receipt_sha256")}}
        deps.store()
        (runtime / "mason-selected.txt").write_text("lua-language-server\n")
        self.selection({"lua-language-server": "mason/bin/lua-language-server"})
        (runtime / ".locks").write_text(self.app.lock_hash(["lua-language-server"]))
        with patch.object(renorm_deps.Dependencies, "unpack",
                          side_effect=AssertionError("downloaded a release")):
            self.app.setup_runtime(
                self.deps(), {"lua-language-server": runtime / "mason/bin/lua-language-server"},
                {}, True,
                mason_selection=["lua-language-server"])
        self.assertEqual(receipt.read_bytes(), before)
        self.assertNotIn(".candidate-", launcher.read_text())
        self.assertEqual(subprocess.check_output(
            [launcher, "--version"], text=True).strip(), expected)

    def test_existing_lua_launcher_is_repaired_without_reinstalling_package(self):
        runtime = self.runtime()
        package, launcher = self.owned_lua(runtime, self.base / ".candidate-old/runtime")
        receipt = package / "mason-receipt.json"
        before = receipt.read_bytes()
        self.selection({"lua-language-server": "mason/bin/lua-language-server"})
        (runtime / ".locks").write_text(self.app.lock_hash(["lua-language-server"]))
        self.app.setup_runtime(
            self.deps(), {"lua-language-server": runtime / "mason/bin/lua-language-server"},
            {}, True,
            mason_selection=["lua-language-server"])
        self.assertEqual(receipt.read_bytes(), before)
        self.assertTrue((package / "original-marker").is_file())
        self.assertNotIn(".candidate-", launcher.read_text())
        self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)
        self.assertEqual(subprocess.check_output(
            [launcher, "--version"], text=True).strip(), "3.19.4")

    def test_prepared_upgrade_repairs_lua_launcher_before_promotion(self):
        runtime = self.runtime()
        _package, launcher = self.owned_lua(runtime, self.base / ".candidate-old/runtime")
        before = launcher.read_text()
        self.selection({"lua-language-server": "mason/bin/lua-language-server"})
        (runtime / ".locks").write_text(self.app.lock_hash(["lua-language-server"]))
        temp = self.app.setup_runtime(
            self.deps(), {"lua-language-server": runtime / "mason/bin/lua-language-server"},
            {}, True,
            mason_selection=["lua-language-server"], prepare=True)
        try:
            staged = (Path(temp) / "runtime/mason/packages/lua-language-server"
                      / "lua-language-server")
            self.assertNotIn(".candidate-", staged.read_text())
            self.assertEqual(staged.stat().st_mode & 0o777, 0o755)
            self.assertEqual(launcher.read_text(), before)
        finally:
            shutil.rmtree(temp)

    def test_lua_launcher_repair_is_scoped_and_platform_independent(self):
        runtime = self.runtime()
        self.owned_lua(runtime, self.base / ".candidate-old/runtime")
        with patch.object(self.app.host, "DARWIN", True), \
                patch.object(self.app.host, "LINUX", False):
            self.assertTrue(self.app.runtime_repairs(None)["lua_launcher"])
        with patch.object(self.app.host, "DARWIN", False), \
                patch.object(self.app.host, "LINUX", True):
            self.assertTrue(self.app.runtime_repairs(None)["lua_launcher"])
        self.assertTrue(self.app.runtime_repairs(
            {"lua-language-server"})["lua_launcher"])
        self.assertFalse(self.app.runtime_repairs({"nvim"})["lua_launcher"])
        self.assertFalse(self.app.runtime_repairs(
            None, removed_mason={"lua-language-server"})["lua_launcher"])

    def test_new_private_mason_install_writes_companion_alias_after_staging(self):
        runtime = self.runtime()
        self.selection({})
        policy = {"overrides": {"ruff": "private"}}

        def install(stage, **_kwargs):
            package = stage / "mason/packages/ruff"
            package.mkdir(parents=True)
            (package / "mason-receipt.json").write_text(json.dumps({
                "source": {"id": "pkg:github/example/ruff@0.17.7"}}))
            for name in ("ruff", "ruff-version"):
                path = stage / "mason/bin" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                fake_tool(path, "ruff", "ruff 0.17.7")

        with patch.object(self.app, "editor_check", side_effect=install):
            self.app.setup_runtime(
                self.deps(), {"ruff": runtime / "mason/bin/ruff"},
                {"ruff": ("mason", None)}, False,
                mason_selection=["ruff"])
        self.assertTrue(renorm_deps.command_matches(runtime, "ruff", "mason/bin/ruff"))
        data = json.loads((runtime / "dependencies.json").read_text())
        self.assertEqual(data["selected"]["ruff"], "mason/bin/ruff")
        self.assertNotIn("ruff", data["verified"])

    def test_mason_shared_switch_prunes_the_private_package(self):
        runtime = self.runtime()
        package, _receipt = self.receipt("ruff")
        shared = fake_tool(self.base / "shared/ruff", "ruff", "ruff 0.17.7")
        deps = self.deps()
        deps.sync_mason_records(["ruff"], before={})
        policy = {"default": "private", "overrides": {"ruff": "shared"}}
        self.app.setup_runtime(deps, {"ruff": shared}, {}, True,
                               prune_mason={"ruff"})
        self.assertFalse(package.exists())
        self.assertTrue(renorm_deps.command_matches(runtime, "ruff", shared))
        data = json.loads((runtime / "dependencies.json").read_text())
        self.assertEqual(data["selected"]["ruff"], str(shared))

    def test_binding_removal_requires_inactive_work(self):
        import renorm_deployment
        shared = fake_tool(self.app.ENTRY.parent / "nvim", "nvim", "NVIM v0.13.0")
        self.selection({"nvim": str(shared)})
        deps = self.deps()
        options = SimpleNamespace(
            config_data={}, update=False, local=True, dry_run=False, mode=None,
            dep=[], dependency_mode=None, preset=None, feature=[], language=[],
            component=[], archives=None, prune_unused_private=False,
            manager_apply=False)
        with patch.object(self.app, "manifest", return_value={}), \
                patch.object(renorm_deployment, "inspect", return_value={
                    "root": str(ROOT), "owner": "checkout", "artifact": None,
                    "registered": False}), \
                patch.object(renorm_deployment, "check_install"), \
                patch.object(renorm_deployment, "revision_info", return_value={
                    "revision": "test", "version": "test", "summary": "test",
                    "dirty": False, "provenance": "checkout"}), \
                patch.object(maintenance, "activity", return_value={
                    "sessions": ["renormterm-active"], "terminals": [],
                    "previews": [], "workspaces": [], "unknown": False}), \
                patch.object(self.app, "dependency_plan",
                             return_value=(deps, {}, {}, {"overrides": {}})):
            with self.assertRaisesRegex(RuntimeError, "Close running"):
                self.app.install(options)

    def test_cli_feature_only_install_does_not_plan_or_touch_bindings(self):
        import renorm_deployment
        self.save_config()
        runtime = self.runtime()
        (runtime / "dependencies.json").write_text(json.dumps({
            "schema": 3, "selected": {"nvim": "tools/nvim/nvim"},
            "verified": {}, "releases": {}}))
        wrapper = runtime / "commands/nvim"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(renorm_deps.command_script("nvim", "/stale/nvim"))
        wrapper.chmod(0o755)
        original = wrapper.read_text()
        hook = self.base / "home/.bashrc"
        hook.parent.mkdir(parents=True)
        hook.write_text("# existing hook\n")
        hook_metadata = {"path": str(hook), "created": True}
        options = SimpleNamespace(
            config_data=None, update=False, local=False, dry_run=False, mode=None,
            dep=[], dependency_mode=None, preset=None,
            feature=[("document_preview", True)], language=[], component=[],
            archives=None, prune_unused_private=False, manager_apply=False,
            pilot=True)
        with patch.object(self.app, "manifest", return_value={
                    "application_owner": "checkout", "links": {},
                    "bash_hook": hook_metadata, "python": sys.executable}), \
                patch.object(renorm_deployment, "inspect", return_value={
                    "root": str(ROOT), "owner": "checkout", "artifact": None,
                    "artifact_id": None, "registered": False}), \
                patch.object(renorm_deployment, "check_install"), \
                patch.object(renorm_deployment, "revision_info", return_value={
                    "revision": "test", "version": "test", "summary": "test",
                    "dirty": False, "provenance": "checkout"}), \
                patch.object(maintenance, "activity",
                             side_effect=AssertionError("dependencies were replanned")), \
                patch.object(self.app, "editor_check"):
            maintenance.install(self.app, options)
        self.assertTrue(renorm_config.load(
            self.app, self.catalog)["features"]["document_preview"])
        self.assertEqual(wrapper.read_text(), original)
        self.assertEqual(json.loads(self.app.MANIFEST.read_text())["shell_hooks"], [
            {"path": str(hook), "shell": "bash", "separator": False, "created": True}])
        self.assertNotIn("bash_hook", json.loads(self.app.MANIFEST.read_text()))
        self.assertEqual(hook.read_text(), "# existing hook\n")

    def test_configuration_install_prunes_without_dropping_shared_selection(self):
        import renorm_deployment
        class StopInstall(Exception):
            pass

        shared = Path("/opt/homebrew/bin/nvim")
        captured = {}
        deps = SimpleNamespace(saved=lambda: {"selected": {}},
                               mason_receipts=lambda: {},
                               encode=lambda path: str(path))
        options = SimpleNamespace(
            config_data=None, update=False, local=True, dry_run=False, mode=None,
            dep=[("nvim", "shared")], dependency_mode="advanced", preset=None,
            feature=[], language=[], component=[], archives=None,
            prune_unused_private=True, prune_private=["nvim"],
            manager_apply=False)

        def fake_setup(_deps, selected, _actions, _policy, *args, **kwargs):
            captured["selected"] = dict(selected)
            captured["drop"] = set(kwargs.get("drop") or ())
            raise StopInstall

        with patch.object(self.app, "manifest", return_value={}),                 patch.object(renorm_deployment, "inspect", return_value={
                    "root": str(ROOT), "owner": "checkout", "artifact": None,
                    "registered": False}),                 patch.object(renorm_deployment, "check_install"),                 patch.object(renorm_deployment, "revision_info", return_value={
                    "revision": "test", "version": "test", "summary": "test",
                    "dirty": False, "provenance": "checkout"}),                 patch.object(maintenance, "activity", return_value={
                    "sessions": [], "terminals": [], "previews": [],
                    "workspaces": [], "unknown": False}),                 patch.object(self.app, "dependency_plan",
                             return_value=(deps, {"nvim": shared}, {}, {
                                 "default": "private",
                                 "overrides": {"nvim": "shared"}})),                 patch.object(self.app, "setup_runtime", side_effect=fake_setup):
            with self.assertRaises(StopInstall):
                self.app.install(options)
        self.assertEqual(captured["selected"]["nvim"], shared)
        self.assertEqual(captured["drop"], {"nvim"})

    def _provider_fixture(self, preference="shared", shared_ok=True):
        config = self.catalog.default_config()
        config["dependencies"]["overrides"]["nvim"] = preference
        renorm_config.save(self.app, config)
        runtime = self.runtime()
        private = fake_tool(runtime / "tools/nvim" / self.deps().release_entry("nvim"),
                            "nvim", "NVIM v0.13.0")
        shared = self.app.ENTRY.parent / "nvim"
        shared.parent.mkdir(parents=True, exist_ok=True)
        if shared_ok:
            fake_tool(shared, "nvim", "NVIM v0.13.0")
        else:
            shared.write_text(
                "#!/bin/sh\ncase \"$*\" in *--headless*) exit 1;; "
                "--version) printf 'NVIM v0.13.0\\n';; *) exit 0;; esac\n")
            shared.chmod(0o755)
        self.selection({"nvim": str(shared)},
                       releases={"nvim": renorm_deps.Dependencies(self.app).releases["nvim"]["sha256"]},
                       verified={"nvim": renorm_deps.signature(private)})
        return config, private, shared

    def test_tool_command_requires_configured_provider_and_binding(self):
        config = self.save_config()
        config["dependencies"]["overrides"]["nvim"] = "shared"
        renorm_config.save(self.app, config)
        shared = fake_tool(self.app.ENTRY.parent / "nvim", "nvim", "NVIM v0.13.0")
        private = fake_tool(self.runtime() / "tools/nvim" / self.deps().release_entry("nvim"),
                            "nvim", "NVIM v0.13.0")
        self.selection({"nvim": str(shared)},
                       releases={"nvim": self.deps().releases["nvim"]["sha256"]},
                       verified={"nvim": renorm_deps.signature(private)})
        wrapper = self.app.RUNTIME_DATA / "commands/nvim"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(renorm_deps.command_script("nvim", str(shared)))
        wrapper.chmod(0o755)
        with patch.dict(os.environ, {"PATH": f"{self.app.ENTRY.parent}:/usr/bin:/bin"}), \
                patch.object(renorm_deps.Dependencies, "verify"):
            deps = self.deps()
            deps.candidate_evidence("nvim", shared, probe=True)
            deps.candidate_evidence("nvim", private, probe=True)
            self.assertEqual(self.app.tool_command("nvim"), str(wrapper))
            wrapper.write_text(renorm_deps.command_script("nvim", str(private)))
            wrapper.chmod(0o755)
            with self.assertRaisesRegex(RuntimeError, "activation"):
                self.app.tool_command("nvim")

    def test_tool_command_reuses_cached_evidence_and_probes_changed_environment(self):
        _config, _private, shared = self._provider_fixture()
        wrapper = self.app.RUNTIME_DATA / "commands/nvim"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(renorm_deps.command_script("nvim", str(shared)))
        wrapper.chmod(0o755)
        installed = {"PATH": f"{self.app.ENTRY.parent}:/usr/bin:/bin"}
        changed = {"PATH": f"{self.base / 'empty'}:" + installed["PATH"]}
        with patch.dict(os.environ, installed), \
                patch.object(renorm_deps.Dependencies, "verify"):
            self.deps().candidate_evidence("nvim", shared, probe=True)
            with patch.object(renorm_deps.Dependencies, "check",
                              side_effect=AssertionError("cached evidence was reprobed")):
                self.assertEqual(self.app.tool_command("nvim"), str(wrapper))
        calls = []
        real_check = renorm_deps.Dependencies.check

        def counting(deps, name, path, env=None):
            calls.append(name)
            return real_check(deps, name, path, env)

        with patch.dict(os.environ, changed), \
                patch.object(renorm_deps.Dependencies, "verify"), \
                patch.object(renorm_deps.Dependencies, "check", counting):
            self.assertEqual(self.app.tool_command("nvim"), str(wrapper))
        self.assertEqual(calls, ["nvim"])

    def test_tool_command_rejects_unavailable_or_incompatible_shared_without_fallback(self):
        for label, shared_ok, remove in (("missing", True, True),
                                         ("incompatible", False, False)):
            with self.subTest(label=label):
                _config, private, shared = self._provider_fixture(shared_ok=shared_ok)
                candidates = [shared.parent]
                if remove:
                    shared.unlink()
                    candidates = [self.base / "empty"]
                wrapper = self.app.RUNTIME_DATA / "commands/nvim"
                wrapper.parent.mkdir(parents=True, exist_ok=True)
                wrapper.write_text(renorm_deps.command_script("nvim", str(private)))
                wrapper.chmod(0o755)
                receipt = self.app.RUNTIME_DATA / "dependencies.json"
                before = receipt.read_text()
                with patch.object(renorm_deps.Dependencies, "public_path",
                                  return_value=candidates):
                    with self.assertRaisesRegex(RuntimeError, "Shared nvim") as raised:
                        self.app.tool_command("nvim")
                self.assertIn("not installed" if remove else "incompatible",
                              str(raised.exception))
                self.assertEqual(receipt.read_text(), before)
                self.assertEqual(wrapper.read_text(),
                                 renorm_deps.command_script("nvim", str(private)))
                self.assertTrue(private.is_file())
                self.assertEqual(self.deps().saved()["selected"]["nvim"], str(shared))

    def test_name_workspace_pane_is_best_effort(self):
        calls = []
        with patch.dict(os.environ, {"ZELLIJ_PANE_ID": "1"}, clear=False):
            with patch.object(self.app, "tool_command",
                              side_effect=RuntimeError("zellij unavailable")):
                self.app.name_workspace_pane()
            with patch.object(self.app, "tool_command", return_value="/opt/zellij"), \
                    patch.object(self.app.sp, "run",
                                 side_effect=lambda *args, **kwargs: calls.append((args, kwargs))):
                self.app.name_workspace_pane()
        self.assertEqual(calls[0][0][0][:2], ["/opt/zellij", "action"])
        self.assertEqual(calls[0][0][0][2:], [
            "rename-pane", "--pane-id", "terminal_1", "Workspace"])

    def test_binding_changes_include_removal_and_wrapper_repair(self):
        shared = fake_tool(self.app.ENTRY.parent / "nvim", "nvim", "NVIM v0.13.0")
        private = fake_tool(self.runtime() / "tools/nvim" / self.deps().release_entry("nvim"),
                            "nvim", "NVIM v0.13.0")
        self.selection({"nvim": str(shared)})
        deps = self.deps()
        self.assertEqual(self.app.binding_changes(deps, {"nvim": shared}), {"nvim"})
        self.assertEqual(self.app.binding_changes(deps, {"nvim": private}), {"nvim"})
        self.assertEqual(self.app.binding_changes(deps, {}), {"nvim"})
        wrapper = self.app.RUNTIME_DATA / "commands/nvim"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(renorm_deps.command_script("nvim", str(shared)))
        wrapper.chmod(0o755)
        self.assertEqual(self.app.binding_changes(deps, {"nvim": shared}), set())
        wrapper.write_text(renorm_deps.command_script("nvim", str(private)))
        wrapper.chmod(0o755)
        self.assertEqual(self.app.binding_changes(deps, {"nvim": shared}), {"nvim"})

    def test_activation_plan_writes_only_the_binding(self):
        config = self.save_config()
        config["dependencies"]["overrides"]["nvim"] = "shared"
        renorm_config.save(self.app, config)
        shared = fake_tool(self.app.ENTRY.parent / "nvim", "nvim", "NVIM v0.13.0")
        private = fake_tool(self.runtime() / "tools/nvim" / self.deps().release_entry("nvim"),
                            "nvim", "NVIM v0.13.0")
        self.selection({"nvim": str(private)},
                       releases={"nvim": self.deps().releases["nvim"]["sha256"]},
                       verified={"nvim": renorm_deps.signature(private)})
        wrapper = self.app.RUNTIME_DATA / "commands/nvim"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(renorm_deps.command_script("nvim", str(private)))
        wrapper.chmod(0o755)
        with patch.dict(os.environ, {"PATH": f"{self.app.ENTRY.parent}:/usr/bin:/bin"}), \
                patch.object(renorm_deps.Dependencies, "verify"):
            deps = self.deps()
            deps.candidate_evidence("nvim", shared, probe=True)
            deps.candidate_evidence("nvim", private, probe=True)
            record = maintenance.inventory(self.app)["by_name"]["nvim"]
            self.assertTrue(record["activation_pending"], record)
            plan = maintenance.plan_package_repair(self.app, ["nvim"], activate=True)
            self.assertEqual(plan["errors"], [])
            self.assertEqual(plan["items"][0]["action"], "activate")
            with patch.object(self.app, "editor_check"):
                maintenance.apply_package_repair(self.app, plan)
        self.assertTrue(renorm_deps.command_matches(
            self.app.RUNTIME_DATA, "nvim", shared))
        self.assertEqual(self.deps().saved()["selected"]["nvim"], str(shared))

    def test_startup_does_not_switch_an_unavailable_shared_provider(self):
        _config, private, _shared = self._provider_fixture(shared_ok=False)
        runtime = self.runtime()
        before = (runtime / "dependencies.json").read_text()
        (self.base / "bin").mkdir(exist_ok=True)
        with patch.dict(os.environ, {"PATH": str(self.isolated_bin())}), \
                patch.object(renorm_validation, "command_tools", return_value={"nvim"}):
            with self.assertRaisesRegex(RuntimeError, "Shared nvim"):
                self.app.startup_validation("workspace")
        self.assertEqual((runtime / "dependencies.json").read_text(), before)
        self.assertEqual(renorm_deps.Dependencies(self.app).saved()["selected"]["nvim"],
                         str(self.app.ENTRY.parent / "nvim"))
        self.assertTrue(private.is_file())

    def test_startup_rejects_an_old_private_binding_for_a_shared_provider(self):
        _config, private, shared = self._provider_fixture(shared_ok=True)
        self.selection({"nvim": str(private.relative_to(self.runtime()))},
                       releases={"nvim": self.deps().releases["nvim"]["sha256"]},
                       verified={"nvim": renorm_deps.signature(private)})
        self.deps().ensure_command("nvim", private)
        runtime = self.runtime()
        before = (runtime / "dependencies.json").read_text()
        with patch.dict(os.environ, {"PATH": str(self.isolated_bin())}), \
                patch.object(renorm_validation, "command_tools", return_value={"nvim"}):
            with self.assertRaisesRegex(RuntimeError, "activation is pending"):
                self.app.startup_validation("workspace")
        self.assertEqual((runtime / "dependencies.json").read_text(), before)
        self.assertTrue(shared.is_file())
        self.assertTrue(renorm_deps.command_matches(runtime, "nvim", private))

    def _optional_termpdf_fixture(self):
        self.save_config("pdf_preview")
        runtime = self.runtime()
        tool = fake_tool(runtime / "tools/termpdf/termpdf", "termpdf", "termpdf 1.0")
        self.selection({"termpdf": "tools/termpdf/termpdf"},
                       releases={"termpdf": self.deps().releases["termpdf"]["sha256"]},
                       verified={"termpdf": renorm_deps.signature(tool)})
        shutil.rmtree(runtime / "tools/termpdf")
        return runtime

    def test_optional_unavailable_degrades_without_blocking_startup(self):
        runtime = self._optional_termpdf_fixture()
        before = (runtime / "dependencies.json").read_text()
        with patch.object(renorm_validation, "command_tools", return_value={"termpdf"}):
            status = self.app.startup_validation("workspace")
        self.assertEqual(status["status"], "ok")
        self.assertFalse(status["features"]["pdf_preview"])
        self.assertEqual((runtime / "dependencies.json").read_text(), before)

    def test_active_workspace_evaluation_does_not_change_bindings(self):
        runtime = self._optional_termpdf_fixture()
        before = (runtime / "dependencies.json").read_text()
        with patch.object(renorm_validation, "command_tools", return_value={"termpdf"}), \
                patch.dict(os.environ, {"ZELLIJ_SESSION_NAME": "renormterm-current"}):
            status = self.app.startup_validation("workspace")
        self.assertEqual(status["status"], "ok")
        self.assertFalse(status["features"]["pdf_preview"])
        self.assertEqual((runtime / "dependencies.json").read_text(), before)

    def test_pruned_selection_keeps_external_execution_targets(self):
        self.assertEqual(
            self.app.pruned_selection({
                "nvim": "/opt/homebrew/bin/nvim",
                "pandoc": "tools/pandoc/pandoc",
                "unused": "tools/unused/unused",
            }, {"nvim", "pandoc", "unused", "missing"}),
            {"nvim": "/opt/homebrew/bin/nvim"})

    def test_pruning_a_private_installation_keeps_its_shared_selection(self):
        runtime = self.runtime()
        private = fake_tool(runtime / "tools/nvim" / self.deps().release_entry("nvim"), "nvim", "NVIM v0.13.0")
        shared = fake_tool(self.base / "shared/nvim", "nvim", "NVIM v0.13.0")
        self.selection({"nvim": str(private.relative_to(runtime))},
                       releases={"nvim": "0" * 64},
                       verified={"nvim": renorm_deps.signature(private)})
        deps = self.deps()
        policy = {"default": "private", "overrides": {"nvim": "shared"}}
        temp = self.app.setup_runtime(deps, {"nvim": shared}, {}, True,
                                      drop={"nvim"})
        self.assertFalse((runtime / "tools/nvim").exists())
        wrapper = runtime / "commands/nvim"
        self.assertTrue(wrapper.is_file())
        self.assertIn(str(shared), wrapper.read_text())
        self.assertTrue(renorm_deps.command_matches(runtime, "nvim", shared))
        data = json.loads((runtime / "dependencies.json").read_text())
        self.assertEqual(data["selected"]["nvim"], str(shared))
        self.assertIsNone((data.get("releases") or {}).get("nvim"))

    def test_explicit_shared_preference_falls_back_to_private_in_install_plan(self):

        config = self.catalog.default_config()
        config["dependencies"]["overrides"]["nvim"] = "shared"
        private = fake_tool(self.runtime() / "tools/nvim" / self.deps().release_entry("nvim"),
                            "nvim", "NVIM v0.13.0")
        options = self.dependency_options(config)
        options.preset = "minimal"
        options.repair = ["nvim"]
        with patch.object(renorm_deps.Dependencies, "policy_supported",
                          lambda _self, _name, policy: policy in {"shared", "private"}), \
                patch.object(renorm_deps.Dependencies, "scan",
                             return_value={"nvim": private}), \
                patch.object(renorm_config.Catalog, "preset_tools",
                             lambda _catalog, _preset, _platform: {"nvim"}), \
                patch.object(renorm_config, "from_options", return_value=config), \
                redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "compatible Shared"):
                self.app.dependency_plan(options)

    def test_historical_dependency_metadata_requires_clean_reinstall(self):
        runtime = self.runtime()
        private = fake_tool(runtime / "tools/nvim" / self.deps().release_entry("nvim"),
                            "nvim", "NVIM v0.13.0")
        path = runtime / "dependencies.json"
        data = {"policy": {"overrides": {"nvim": "private"}},
                "selected": {"nvim": str(private.relative_to(runtime))},
                "verified": {"nvim": renorm_deps.signature(private)},
                "releases": {"nvim": self.deps().releases["nvim"]["sha256"]}}
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(RuntimeError, "Clean reinstall"):
            self.app.startup_validation("workspace")
        self.assertEqual(json.loads(path.read_text()), data)

    def test_public_v010_installation_is_rejected(self):
        runtime = self.runtime()
        private = fake_tool(runtime / "tools/nvim" / self.deps().release_entry("nvim"),
                            "nvim", "NVIM v0.13.0")
        metadata = {
            "policy": {"default": "private", "overrides": {}},
            "selected": {"nvim": str(private.relative_to(runtime))},
            "verified": {"nvim": renorm_deps.signature(private)},
            "releases": {"nvim": self.deps().releases["nvim"]["sha256"]}}
        path = runtime / "dependencies.json"
        path.write_text(json.dumps(metadata))
        renorm_config.config_path(self.app).write_text(json.dumps({
            "version": 1, "preset": "custom", "features": {},
            "languages": {}, "retain": [],
            "dependencies": {"default": "auto", "overrides": {}}}))
        with self.assertRaisesRegex(RuntimeError, "(?i)cannot be upgraded directly.*uninstall"):
            renorm_config.load_or_default(self.app, self.catalog, "darwin")
        with self.assertRaisesRegex(RuntimeError, "(?i)cannot be upgraded directly.*uninstall"):
            self.app.startup_validation("workspace")
        self.assertEqual(json.loads(path.read_text()), metadata)

    def test_current_config_does_not_hide_legacy_recovery_index(self):
        self.save_config()
        index = self.app.STATE / "managed/index.json"
        index.parent.mkdir(parents=True)
        index.write_text(json.dumps({"version": 2, "workspaces": {}, "terminals": {}}))
        before = index.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "cannot be upgraded directly.*release notes"):
            self.app.startup_validation("workspace")
        self.assertEqual(index.read_bytes(), before)
        self.assertFalse((self.app.STATE / "validation").exists())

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
                          return_value={"typst": private}), \
                redirect_stdout(io.StringIO()):
            _deps, selected, actions, _policy = self.app.dependency_plan(options)
        self.assertEqual(selected["typst"], private)
        self.assertNotIn("typst", actions)

    def dependency_plan_with(self, config, *, mode=None, dep=(), shared=(), base=None,
                            names=("nvim", "pandoc"), base_names=("nvim",), provided=True,
                            dry_run=True, local=False):
        capabilities = {"nvim": {"private", "shared"}, "pandoc": {"shared"},
                        "zellij": {"private", "shared"}}

        def supported(_self, name, policy):
            return policy in capabilities.get(name, set())

        def resolve(_self, name, config=None, *, policy=None, **options):
            selected = policy or _self.configured_policy(config, name)
            if selected == "shared" and name in shared:
                path = Path("/shared") / name
                return {"name": name, "provider": "shared", "target": path,
                        "status": "compatible", "error": "",
                        "result": {"ok": True, "version": "1.0", "unverified": False},
                        "alternative": None,
                        "candidates": [{"source": "shared", "path": path}]}
            return {"name": name, "provider": selected, "target": None,
                    "status": "uninstalled", "error": "not installed",
                    "result": None, "alternative": None, "candidates": []}

        captured = {}

        def scan(_self, *args, **kwargs):
            policies = kwargs.get("policies") or {}
            captured["policies"] = dict(policies)
            return {name: Path("/shared") / name for name in kwargs.get("names", ())
                    if policies.get(name) == "shared" and name in shared}

        options = self.dependency_options(config, mode, dep, dry_run=dry_run)
        options.local = local
        options.preset = "minimal"
        options.repair = sorted(set(names))
        if not provided:
            options.config_data = None
        with patch.object(renorm_deps.Dependencies, "policy_supported", supported), \
                patch.object(renorm_deps.Dependencies, "resolve", resolve), \
                patch.object(renorm_deps.Dependencies, "scan", scan), \
                patch.object(renorm_config.Catalog, "preset_tools",
                             lambda _catalog, _preset, _platform: set(names)), \
                patch.object(renorm_config, "load", return_value=base), \
                patch.object(renorm_config, "from_options", return_value=config), \
                redirect_stdout(io.StringIO()) as output:
            result = self.app.dependency_plan(options)
        return result, captured, output.getvalue()

    def test_dependency_install_hints_require_valid_homebrew_formula(self):
        release = {"url": "https://example.invalid/tool.tar.gz"}
        cases = (
            ("formula", {"tmux": "tmux"}, "tmux", None, None,
             "Homebrew: brew install tmux"),
            ("formula selected instead of package", {"npm": "node"}, "npm", "npm", None,
             "Homebrew: brew install node"),
            ("padded formula", {"tmux": " tmux "}, "tmux", None, None,
             "Homebrew: brew install tmux"),
            ("missing formula uses verified release", {}, "termpdf", None, release,
             f"verified release: {release['url']}"),
            ("invalid formula uses verified release", {"termpdf": None}, "termpdf", None, release,
             f"verified release: {release['url']}"),
            ("blank formula uses Ubuntu package", {"rg": "   "}, "rg", "ripgrep", None,
             "Ubuntu package: sudo apt-get install ripgrep"),
            ("non-string formula uses generic hint", {"tool": 1}, "tool", None, None,
             "install tool outside RenormTerm or disable the component that requires it"),
            ("no formula or package uses generic hint", {}, "tool", "", None,
             "install tool outside RenormTerm or disable the component that requires it"),
        )
        for label, brew, name, package, release_info, expected in cases:
            with self.subTest(label):
                actual = self.app.dependency_install_hint(
                    SimpleNamespace(brew=brew), name, package, release_info)
                self.assertEqual(actual, expected)
                self.assertNotIn("None", actual)

    def test_macos_missing_tool_plan_uses_homebrew_formula_not_none(self):
        config = self.catalog.default_config()
        with patch.object(self.app.host, "DARWIN", True), \
                patch.object(self.app.host, "LINUX", False), \
                patch.object(renorm_deps.host, "DARWIN", True), \
                patch.object(renorm_deps.host, "LINUX", False):
            (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
                config, mode="private", names=("zellij",), base_names=(), local=True)
        self.assertEqual(selected, {})
        self.assertEqual(actions["zellij"][0], "manual")
        self.assertEqual(policy["overrides"], {})
        self.assertIn("Homebrew: brew install zellij", output)
        self.assertNotIn("brew install None", output)

    def test_auto_mode_reuses_shared_then_falls_back_to_private(self):
        config = self.catalog.default_config()
        (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
            config, mode="auto", shared={"nvim", "pandoc"})
        self.assertEqual(captured["policies"], {"pandoc": "shared", "nvim": "shared"})
        self.assertEqual(actions, {})
        self.assertIn("Reused Shared: nvim, pandoc", output)
        self.assertEqual(policy["overrides"], {"pandoc": "shared", "nvim": "shared"})

        config = self.catalog.default_config()
        (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
            config, mode="auto", shared={"pandoc"})
        self.assertEqual(captured["policies"], {"pandoc": "shared", "nvim": "private"})
        self.assertEqual(actions["nvim"][0], "private")
        self.assertIn("New Private: nvim", output)
        self.assertEqual(policy["overrides"], {"pandoc": "shared"})

    def test_auto_mode_reuses_a_compatible_shared_mason_tool(self):
        config = self.catalog.default_config()

        def provider(_self, name, policy):
            return {"policy": policy,
                    "provider": "shared" if policy == "shared" else "private",
                    "target": f"/shared/{name}" if policy == "shared" else None,
                    "version": "1.0", "label": name, "reason": "",
                    "install": False}

        options = self.dependency_options(config, "auto")
        options.preset = "minimal"
        options.repair = ["ruff"]
        with patch.object(renorm_config.Catalog, "preset_tools",
                          lambda _catalog, _preset, _platform: {"ruff"}), \
                patch.object(renorm_config, "load", return_value=None), \
                patch.object(renorm_deps.Dependencies, "mason_provider", provider), \
                patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                             side_effect=lambda _self, name, config=None, *, policy=None, **o: {
                                 "name": name, "provider": policy or "private",
                                 "target": Path("/shared") / name if policy == "shared" else None,
                                 "status": "compatible" if policy == "shared" else "uninstalled",
                                 "error": "", "result": {"ok": policy == "shared", "version": "1.0"},
                                 "alternative": None, "candidates": []}), \
                patch.object(renorm_deps.Dependencies, "scan", return_value={}), \
                redirect_stdout(io.StringIO()) as output:
            _deps, selected, actions, policy = self.app.dependency_plan(options)
        self.assertEqual(policy["overrides"]["ruff"], "shared")
        self.assertNotIn("ruff", actions)
        self.assertIn("Reused Shared: ruff", output.getvalue())

    def test_interactive_install_offers_modes_and_advanced_adjustments(self):
        config = self.catalog.default_config()
        with patch.object(sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", side_effect=["1", "y"]):
            (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
                config, shared={"nvim", "pandoc"}, dry_run=False)
        self.assertEqual(policy["overrides"], {"nvim": "shared", "pandoc": "shared"})

        config = self.catalog.default_config()
        prompts = []

        def answer(prompt):
            prompts.append(prompt)
            if "Mode" in prompt:
                return "3"
            if "Apply" in prompt:
                return "y"
            if "pandoc" in prompt:
                return ""
            return "p"

        with patch.object(sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", side_effect=answer):
            (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
                config, shared={"nvim", "pandoc"}, dry_run=False)
        self.assertEqual(policy["overrides"], {"pandoc": "shared"})
        self.assertEqual(actions["nvim"][0], "private")
        self.assertTrue(any("Mode" in prompt for prompt in prompts))
        self.assertTrue(any("nvim [auto: shared]" in prompt for prompt in prompts))

        config = self.catalog.default_config()
        prompts = []

        def unavailable(prompt):
            prompts.append(prompt)
            if "Mode" in prompt:
                return "3"
            return "y"

        with patch.object(sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", side_effect=unavailable):
            (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
                config, shared={"pandoc"}, dry_run=False)
        self.assertEqual(policy["overrides"], {"pandoc": "shared"})
        self.assertFalse(any("nvim [auto" in prompt for prompt in prompts))

    def test_application_only_upgrade_rejects_dependency_mode(self):
        config = self.catalog.default_config()
        options = self.dependency_options(config, "auto")
        options.application_upgrade = True
        options.repair = ["nvim"]
        with self.assertRaisesRegex(RuntimeError, "not supported for application-only upgrades"):
            self.app.dependency_plan(options)

    def test_unattended_auto_plan_has_no_prompt(self):
        config = self.catalog.default_config()
        (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
            config, mode="auto", shared={"pandoc"}, dry_run=False)
        self.assertEqual(actions["nvim"][0], "private")

    def test_private_mode_prefers_private_and_keeps_shared_only_shared(self):
        config = self.catalog.default_config()
        (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
            config, mode="private", shared={"nvim", "pandoc"})
        self.assertEqual(captured["policies"], {"pandoc": "shared", "nvim": "private"})
        self.assertEqual(actions["nvim"][0], "private")
        self.assertIn("New Private: nvim", output)

    def test_advanced_mode_applies_explicit_overrides_without_prompts(self):

        config = self.catalog.default_config()
        with self.assertRaisesRegex(RuntimeError, "compatible Shared"):
            self.dependency_plan_with(
                config, mode="advanced", dep=[("nvim", "shared")], shared=set())

    def test_private_only_and_shared_only_restrictions(self):
        config = self.catalog.default_config()
        (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
            config, mode="auto", shared={"pandoc"}, names=("zellij", "pandoc"),
            base_names=())
        self.assertEqual(captured["policies"], {"pandoc": "shared", "zellij": "private"})
        self.assertEqual(actions["zellij"][0], "private")

    def test_auto_reuses_a_compatible_shared_zellij(self):
        config = self.catalog.default_config()
        (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
            config, mode="auto", shared={"zellij", "pandoc"}, names=("zellij", "pandoc"),
            base_names=())
        self.assertEqual(captured["policies"], {"pandoc": "shared", "zellij": "shared"})
        self.assertEqual(actions, {})

    def test_established_policies_are_not_switched_by_availability(self):
        base = self.catalog.default_config()
        base["dependencies"]["overrides"] = {"nvim": "private"}
        config = self.catalog.default_config()
        config["dependencies"]["overrides"] = {"nvim": "private"}
        (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
            config, base=base, shared={"nvim"}, provided=False)
        self.assertEqual(captured["policies"]["nvim"], "private")

        base = self.catalog.default_config()
        base["dependencies"]["overrides"] = {"nvim": "shared"}
        config = self.catalog.default_config()
        config["dependencies"]["overrides"] = {"nvim": "shared"}
        (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
            config, base=base, shared=set())
        self.assertEqual(captured["policies"]["nvim"], "shared")
        self.assertEqual(actions["nvim"][0], "manual")

    def test_explicit_auto_replans_established_policies(self):

        base = self.catalog.default_config()
        base["dependencies"]["overrides"] = {"nvim": "private"}
        config = self.catalog.default_config()
        config["dependencies"]["overrides"] = {"nvim": "private"}
        with self.assertRaisesRegex(RuntimeError, "first installation"):
            self.dependency_plan_with(
                config, mode="auto", base=base, shared={"nvim"})

    def test_established_selection_without_override_is_preserved(self):

        self.selection({"nvim": "/shared/nvim"})
        base = self.catalog.default_config()
        config = self.catalog.default_config()
        (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
            config, base=base, shared={"nvim"}, provided=False)
        self.assertEqual(captured["policies"]["nvim"], "private")
        self.assertEqual(policy["overrides"], {})
        self.assertEqual(actions["nvim"][0], "private")

    def test_new_dependency_uses_auto_and_persists_concrete_policy(self):
        base = self.catalog.default_config()
        base["dependencies"]["overrides"] = {"nvim": "private"}
        config = self.catalog.default_config()
        config["dependencies"]["overrides"] = {"nvim": "private"}
        (_deps, selected, actions, policy), captured, output = self.dependency_plan_with(
            config, base=base, base_names=("nvim",), names=("nvim", "pandoc"),
            shared={"pandoc"})
        self.assertEqual(captured["policies"], {"pandoc": "private", "nvim": "private"})
        self.assertEqual(policy["overrides"], {})

    def test_refresh_does_not_switch_a_missing_private_tool_to_shared(self):
        config = self.save_config("document_preview")
        self.selection({"typst": "tools/typst/typst"})
        fake_tool(self.app.ENTRY.parent / "typst", "typst", "0.15.1")
        options = SimpleNamespace(config_data=config, update=True, local=False,
                                  dry_run=True, mode=None, dep=[], preset="minimal",
                                  feature=[], language=[], component=[],
                                  archives=None, prune_unused_private=False,
                                  repair=["typst"])
        with patch.object(renorm_config.Catalog, "preset_tools",
                          lambda _catalog, _preset, _platform: {"typst"}), \
                redirect_stdout(io.StringIO()):
            _deps, selected, _actions, _policy = self.app.dependency_plan(options)
        self.assertNotIn("typst", selected)

    def test_install_plan_propagates_private_mason_effective_targets(self):
        config = self.catalog.default_config()
        config["languages"]["python"]["lsp"] = True
        config["preset"] = "custom"
        config["dependencies"]["overrides"]["pyright"] = "private"
        renorm_config.save(self.app, config)
        runtime = self.runtime()
        self.packaged_mason("pyright", "pyright-langserver", "1.1.414", "pyright")
        self.selection({})
        options = self.dependency_options(config)
        options.preset = "minimal"
        options.repair = ["pyright"]
        with patch.object(renorm_config.Catalog, "preset_tools",
                          lambda _catalog, _preset, _platform: {"pyright"}), \
                patch.object(renorm_config, "load", return_value=None), \
                patch.object(renorm_config, "from_options", return_value=config), \
                redirect_stdout(io.StringIO()):
            _deps, selected, actions, _policy = self.app.dependency_plan(options)
        self.assertEqual(selected["pyright"],
                         runtime / "mason/bin/pyright-langserver")
        self.assertNotIn("pyright", actions)
        self.assertEqual(options.plan_selected["pyright"],
                         "mason/bin/pyright-langserver")

    def test_explicit_mason_install_plans_node_runtime_prerequisites(self):
        config = self.catalog.default_config()
        config["languages"]["python"]["lsp"] = True
        config["preset"] = "custom"
        config["dependencies"]["overrides"]["pyright"] = "private"
        renorm_config.save(self.app, config)
        fake_tool(self.app.ENTRY.parent / "node", "node", "v24.0.0")
        fake_tool(self.app.ENTRY.parent / "npm", "npm", "11.0.0")
        self.runtime()
        self.selection({})
        options = self.dependency_options(config)
        options.preset = "minimal"
        options.repair = ["pyright"]
        with patch.object(renorm_config.Catalog, "preset_tools",
                          lambda _catalog, _preset, _platform: {"pyright"}), \
                patch.object(renorm_config, "load", return_value=None), \
                patch.object(renorm_config, "from_options", return_value=config), \
                redirect_stdout(io.StringIO()):
            _deps, selected, actions, policy = self.app.dependency_plan(options)
        self.assertIn("node", selected)
        self.assertIn("npm", selected)
        self.assertNotIn("node", policy["overrides"])
        self.assertNotIn("npm", policy["overrides"])
        self.assertNotIn("node", actions)
        self.assertNotIn("npm", actions)

    def test_install_plan_propagates_new_private_mason_targets(self):
        config = self.catalog.default_config()
        config["languages"]["python"]["linter"] = True
        config["preset"] = "custom"
        config["dependencies"]["overrides"]["ruff"] = "private"
        self.runtime()
        self.selection({})
        options = self.dependency_options(config)
        options.preset = "minimal"
        options.repair = ["ruff"]
        with patch.object(renorm_config.Catalog, "preset_tools",
                          lambda _catalog, _preset, _platform: {"ruff"}), \
                patch.object(renorm_config, "load", return_value=None), \
                patch.object(renorm_config, "from_options", return_value=config), \
                redirect_stdout(io.StringIO()):
            _deps, selected, actions, _policy = self.app.dependency_plan(options)
        self.assertEqual(selected["ruff"], self.app.RUNTIME_DATA / "mason/bin/ruff")
        self.assertIn("ruff", actions)
        self.assertEqual(actions["ruff"][0], "mason")

    def test_mason_provider_reports_shared_and_private_provisioning(self):
        config = self.catalog.default_config()
        config["preset"] = "custom"
        for identifier in config["features"]:
            config["features"][identifier] = False
        for values in config["languages"].values():
            for role in values:
                values[role] = False
        config["languages"]["python"]["lsp"] = True
        config["dependencies"]["overrides"]["pyright"] = "shared"
        renorm_config.save(self.app, config)
        fake_tool(self.app.ENTRY.parent / "pyright-langserver", "pyright", "1.1.414")

        config["dependencies"]["overrides"]["pyright"] = "private"
        renorm_config.save(self.app, config)
        provider = self.deps().mason_provider("pyright", "private")
        self.assertIsNone(provider["provider"])
        self.assertTrue(provider["install"])
        shared = self.deps().mason_provider("pyright", "shared")
        self.assertEqual(shared["provider"], "shared")
        self.assertFalse(shared["install"])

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
                        deps, {}, {}, False,
                        mason_selection=["ruff"])
                self.assertEqual(package.exists(), package_exists)
                self.assertEqual(checked[-1] == runtime, package_exists)

    def test_refresh_does_not_restore_missing_optional_mason_tool(self):
        deps, package, runtime = self.mason_runtime_case("missing")
        checked = []
        with patch.object(self.app, "editor_check",
                          lambda path, **kwargs: checked.append(path)):
            self.app.setup_runtime(
                deps, {}, {}, False,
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
                deps, {}, {}, False,
                mason_selection=[], drop={"pandoc"}, prune_mason={"ruff"})
        self.assertFalse((self.app.RUNTIME_DATA / "tools/pandoc").exists())
        self.assertFalse(package.exists())
        self.assertFalse(deps.mason_owned("ruff"))

    def test_shared_language_tool_is_reused_without_mason_install(self):
        config = self.catalog.default_config()
        for identifier in config["features"]:
            config["features"][identifier] = False
        for values in config["languages"].values():
            for role in values:
                values[role] = False
        config["languages"]["python"]["lsp"] = True
        config["dependencies"]["overrides"]["pyright"] = "shared"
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
                          return_value={"pyright": shared}), \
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
                                 if name == "pyright"}, True,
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
                                  dry_run=True, mode=None, dep=[], preset="minimal",
                                  feature=[], language=[], component=[],
                                  archives=None, prune_unused_private=False,
                                  repair=["pyright"])
        with patch.object(renorm_config.Catalog, "preset_tools",
                          lambda _catalog, _preset, _platform: {"pyright"}), \
                patch.object(renorm_deps.Dependencies, "scan", return_value={}), \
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
        source = archive_dir / "typst"
        fake_tool(source)
        archive = archive_dir / "typst-test.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            bundle.add(source, arcname="typst")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        release = dict(deps.releases["typst"])
        release.update(url="https://example.invalid/typst-test.tar.gz",
                       sha256=digest, members=["typst"])
        deps.releases["typst"] = release
        with patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.setup_runtime(
                deps, {}, {"typst": ("private", None)}, False, archives=archive_dir)
        saved = self.deps().saved()
        self.assertEqual(saved["releases"]["typst"], digest)
        self.assertTrue((self.app.RUNTIME_DATA / "tools/typst/typst").is_file())

    def test_failed_first_install_does_not_commit_a_pin(self):
        self.selection({})
        deps = self.deps()
        archive_dir = self.base / "archives"
        archive_dir.mkdir()
        source = archive_dir / "typst"
        source.write_text("#!/bin/sh\nexit 1\n")
        source.chmod(0o755)
        archive = archive_dir / "typst-test.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            bundle.add(source, arcname="typst")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        release = dict(deps.releases["typst"])
        release.update(url="https://example.invalid/typst-test.tar.gz",
                       sha256=digest, members=["typst"])
        deps.releases["typst"] = release
        with patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            with self.assertRaises(RuntimeError):
                self.app.setup_runtime(
                    deps, {}, {"typst": ("private", None)}, False, archives=archive_dir)
        saved = self.deps().saved()
        self.assertNotIn("typst", saved.get("releases", {}))
        self.assertFalse((self.app.RUNTIME_DATA / "tools/typst").exists())

    def test_plain_apply_preserves_pending_verification_after_external_change(self):
        self.selection({"typst": "tools/typst/typst"})
        path = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        deps = self.deps()
        digest = deps.releases["typst"]["sha256"]
        verified = renorm_deps.signature(path)
        (self.app.RUNTIME_DATA / "dependencies.json").write_text(json.dumps({
            "policy": {"default": "private", "overrides": {}},
            "selected": {"typst": "tools/typst/typst"},
            "verified": {"typst": verified}, "releases": {"typst": digest},
        }))
        path.write_text(path.read_text() + "\n# changed outside RenormTerm\n")
        deps = self.deps()
        with patch.object(self.app, "install_lazy", lambda runtime: None), \
                patch.object(self.app, "editor_check", lambda *args, **kwargs: None):
            self.app.setup_runtime(
                deps, {"typst": self.app.RUNTIME_DATA / "tools/typst/typst"}, {}, False)
        saved = self.deps().saved()
        self.assertEqual(saved["verified"]["typst"], verified)
        self.assertIn("typst", self.deps().release_refresh_names(saved["selected"]))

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
                       "pandoc": self.app.RUNTIME_DATA / "tools/pandoc/pandoc"}, {}, False)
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
                deps, {"typst": self.app.RUNTIME_DATA / "tools/typst/typst"}, {}, False,
                mason_selection=[], refresh={"typst"})
        saved = self.deps().saved()
        self.assertEqual(saved["releases"], {"typst": pin})
        self.assertEqual(saved["selected"]["typst"], "tools/typst/typst")

    def test_legacy_pin_does_not_override_an_explicit_new_record(self):
        self.selection({"typst": "tools/typst/typst"}, releases={"typst": "0" * 64})
        fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        deps = self.deps()
        deps.records["private_files"] = {
            "typst": {"archive_sha256": deps.releases["typst"]["sha256"]}}
        deps.store()
        self.assertIn("typst", deps.release_refresh_names(
            {"typst": "tools/typst/typst"}))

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
                {}, False,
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
                {}, False,
                mason_selection=[])
        self.assertNotIn("typst", self.deps().saved().get("releases", {}))
        self.assertIn("typst", self.deps().release_refresh_names(
            self.deps().saved()["selected"]))


    def test_install_prune_plan_is_explicit_and_keeps_manual_tools(self):
        self.save_config()
        catalog = Catalog(ROOT)
        config = catalog.default_config()
        deps = SimpleNamespace(
            catalog=catalog, names=set(catalog.core), mason=set(),
            packages={}, libraries={}, brew={}, releases={},
            saved=lambda: {"selected": {}},
            scan=lambda *args, **kwargs: {name: Path("/usr/bin/true") for name in catalog.core},
            resolve=lambda name, config=None, **options: {
                "name": name, "provider": "shared", "target": None,
                "status": "uninstalled", "error": "not installed",
                "result": None, "alternative": None, "candidates": []},
            private_tools=lambda with_size=False: {"pandoc": {"directory": "/runtime/tools/pandoc",
                                                             "path": "/runtime/tools/pandoc/pandoc"}},
            mason_receipts=lambda with_size=False: {
                "ruff": {"name": "ruff", "source": "ruff", "version": "0.17.7"},
                "marksman": {"name": "marksman", "source": "marksman", "version": "1"}},
            mason_owned=lambda name, packages=None: name == "ruff",
            mason_unknown=lambda: [],
            encode=lambda path: str(path),
            default_policy=lambda name: "shared",
            policy_supported=lambda name, policy: policy == "shared",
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



    # -- Phase 4.5.3 package lifecycle ------------------------------------

    def release_archive(self, name="typst", version="typst 0.15.1"):
        deps = self.deps()
        archive_dir = self.base / "lifecycle-archives"
        archive_dir.mkdir(exist_ok=True)
        source = archive_dir / name
        if name == "typst":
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

    def packaged_mason(self, name, executable, version, version_executable=None):
        package, _receipt = self.receipt(name, version)
        for filename in {executable, version_executable or executable}:
            path = package / filename
            path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{filename} {version}'\n")
            path.chmod(0o755)
        bin_dir = self.app.RUNTIME_DATA / "mason/bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        link = bin_dir / executable
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to("../packages/" + name + "/" + executable)
        deps = self.deps()
        meta = deps.mason_receipts()[name]
        deps.records["mason"] = {name: {key: meta[key] for key in
                                        ("source", "version", "receipt_sha256")}}
        deps.store()
        return package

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

    def fake_release(self):
        return fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")

    def test_named_mason_without_declared_executable_is_not_ready(self):
        runtime = self.runtime()
        package = runtime / "mason/packages/ruff"
        package.mkdir(parents=True)
        (package / "mason-receipt.json").write_text(json.dumps({
            "source": {"id": "pkg:github/example/ruff@0.17.7"}}))
        self.deps().sync_mason_records(["ruff"], before={})
        helper = package / "helper.sh"
        helper.write_text("#!/bin/sh\nexit 0\n")
        helper.chmod(0o755)
        record = maintenance.inventory(self.app)["by_name"]["ruff"]
        self.assertTrue(record["damaged"])
        self.assertFalse(record["installed"])
        self.assertIn("declared Mason executable is missing", record["error"])
        self.assertNotIn("helper.sh", str(record["path"]))

        declared = package / "ruff"
        declared.write_text("#!/bin/sh\nprintf 'ruff 0.17.7\\n'\n")
        declared.chmod(0o755)
        self.deps().candidate_evidence("ruff", declared, probe=True)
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
                deps, {"typst": self.app.RUNTIME_DATA / "tools/typst/typst"}, {}, False,
                mason_selection=[], refresh={"typst"})
        saved = self.deps().saved()
        self.assertIn("typst", saved["releases"])
        self.assertNotIn("typst", self.deps().release_refresh_names(saved["selected"]))
        record = maintenance.inventory(self.app)["by_name"]["typst"]
        self.assertFalse(record["needs_update"], record.get("refresh_reason"))

    def test_package_uninstall_preserves_activation_and_removes_mason(self):
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("taplo")

        plan = maintenance.plan_package_uninstall(self.app, "taplo", config=config)
        self.assertEqual(plan["action"], "remove")
        self.assertFalse(plan["blockers"])
        self.assertEqual(plan["config"]["languages"]["toml"],
                         {"lsp": True, "formatter": True})
        labels = {item["label"] for item in plan["affected"]["components"]}
        self.assertEqual(labels, {"TOML LSP", "TOML FORMATTER"})
        self.assertEqual([item["kind"] for item in plan["remove"]], ["mason"])
        self.assertFalse(plan["remove"][0]["manual"])

        def fake_plan(options, refresh=()):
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
                         {"lsp": True, "formatter": True})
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

        def fake_plan(options, refresh=()):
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
        self.assertTrue(plan["config"]["languages"]["markdown"]["lsp"])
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
        self.assertTrue(plan["config"]["languages"]["typst"]["compiler"])
        self.assertFalse(plan["config"]["features"]["typst_static_preview"])
        self.assertFalse(plan["config"]["features"]["document_preview"])
        self.assertEqual(plan["changes"]["components"], [])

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
        self.assertTrue(plan["config"]["languages"]["python"]["lsp"])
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
            self.assertTrue(plan["config"]["languages"]["python"]["lsp"])
            self.assertFalse(plan["errors"])

            def fake_plan(options, refresh=()):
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

    def test_active_package_removal_preserves_activation_and_reports_impact(self):
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        renorm_config.save(self.app, config)
        self.owned_mason("taplo")
        plan = maintenance.plan_package_uninstall(self.app, "taplo", config=config)
        self.assertEqual(plan["errors"], [])
        self.assertTrue(plan["config"]["languages"]["toml"]["lsp"])
        self.assertTrue(plan["config"]["languages"]["toml"]["formatter"])
        unavailable = {item["name"] for item in plan["impact"]["components"]
                       if not item["available"]}
        self.assertEqual(unavailable, {"TOML LSP", "TOML FORMATTER"})
        self.assertIn("taplo", plan["excluded_packages"])
        maintenance.apply_package_uninstall(self.app, plan)
        saved = renorm_config.load(self.app, self.catalog)
        self.assertTrue(saved["languages"]["toml"]["lsp"])
        self.assertTrue(saved["languages"]["toml"]["formatter"])
        self.assertFalse((self.app.RUNTIME_DATA / "mason/packages/taplo").exists())

    def core_fd_fixture(self, include_shared=True):
        config = self.save_config()
        config["dependencies"]["overrides"]["fd"] = "shared"
        renorm_config.save(self.app, config)
        script = ("#!/bin/sh\n"
                  "case \"$1\" in\n"
                  "  --version) printf '%s\\n' 'fd 10.3.0' ;;\n"
                  "  --help) printf '%s\\n' '--hidden' ;;\n"
                  "  *) printf '%s\\n' '--hidden' ;;\n"
                  "esac\n")
        private = self.app.RUNTIME_DATA / "tools/fd/fd"
        private.parent.mkdir(parents=True, exist_ok=True)
        private.write_text(script)
        private.chmod(0o755)
        shared = self.app.ENTRY.parent / "fd"
        if include_shared:
            shared.parent.mkdir(parents=True, exist_ok=True)
            shared.write_text(script)
            shared.chmod(0o755)
            self.selection({"fd": str(shared)})
        else:
            self.selection({})
        return config, private, shared

    def test_core_inactive_private_copy_can_be_removed_when_shared_is_effective(self):
        _config, private, shared = self.core_fd_fixture()
        with patch.dict(os.environ, {"PATH": f"{self.app.ENTRY.parent}:/usr/bin:/bin"}):
            candidate = next(item for item in
                             maintenance.inventory(self.app)["by_name"]["fd"]["candidates"]
                             if item["source"] == "private")
            plan = maintenance.plan_package_uninstall(
                self.app, "fd",
                installation=maintenance.package_installation(candidate))
            self.assertEqual(plan["errors"], [])
            self.assertIn("shared", plan["impact"]["provider_after"])
            maintenance.apply_package_uninstall(self.app, plan)
        self.assertFalse(private.exists())
        self.assertTrue(shared.exists())
        selected = json.loads((self.app.RUNTIME_DATA / "dependencies.json").read_text())
        self.assertEqual(selected["selected"]["fd"], str(shared))

        clean = maintenance.plan_clean(self.app)
        self.assertNotIn("fd", [item.get("name") for item in clean["items"]])

    def test_core_private_copy_is_listed_as_inactive_and_blocked_without_target(self):
        _config, private, _shared = self.core_fd_fixture(include_shared=False)
        clean = maintenance.plan_clean(self.app)
        item = next(item for item in clean["items"] if item.get("name") == "fd")
        self.assertEqual(item["group"], "inactive")
        self.assertFalse(item["default"])
        with patch.dict(os.environ, {"PATH": self.app.ENTRY.parent.as_posix()}), \
                patch.object(renorm_deps.Dependencies, "public_path",
                             lambda deps: [deps.app.ENTRY.parent]):
            candidate = next(item for item in
                             maintenance.inventory(self.app)["by_name"]["fd"]["candidates"]
                             if item["source"] == "private")
            plan = maintenance.plan_package_uninstall(
                self.app, "fd",
                installation=maintenance.package_installation(candidate))
        self.assertTrue(any("core dependency" in error for error in plan["errors"]))
        self.assertTrue(private.exists())

    def test_core_clean_lists_inactive_copy_when_shared_is_selected(self):
        _config, _private, _shared = self.core_fd_fixture()
        with patch.dict(os.environ, {"PATH": f"{self.app.ENTRY.parent}:/usr/bin:/bin"}):
            clean = maintenance.plan_clean(self.app)
        item = next(item for item in clean["items"] if item.get("name") == "fd")
        self.assertEqual(item["group"], "inactive")
        self.assertFalse(item["default"])
        self.assertFalse(item["path"] in clean["default_selection"])

    def test_inactive_private_removal_reports_provider_and_fallback_loss(self):
        config = self.save_config()
        config["dependencies"]["overrides"]["typst"] = "shared"
        renorm_config.save(self.app, config)
        private = fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst",
                            "typst", "typst 0.15.1")
        shared = fake_tool(self.app.ENTRY.parent / "typst", "typst", "typst 0.15.1")
        self.selection({"typst": str(shared)})
        with patch.dict(os.environ, {"PATH": f"{self.app.ENTRY.parent}:/usr/bin:/bin"}):
            record = maintenance.inventory(self.app)["by_name"]["typst"]
            candidate = next(item for item in record["candidates"]
                             if item["source"] == "private")
            plan = maintenance.plan_package_uninstall(
                self.app, "typst",
                installation=maintenance.package_installation(candidate))
            self.assertEqual(plan["errors"], [])
            self.assertIn("shared", plan["impact"]["provider_after"])
            maintenance.apply_package_uninstall(self.app, plan)
        self.assertFalse(private.exists())
        self.assertTrue(shared.exists())
        self.assertEqual((self.app.RUNTIME_DATA / "dependencies.json")
                         .read_text().count(str(shared)), 1)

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

    def test_uninstall_restores_staged_files_when_install_plan_changes(self):
        _config, package, plan, _base, _target = self.package_uninstall_fixture()
        real = maintenance._package_install_signature
        def changed(*args, **kwargs):
            result = dict(real(*args, **kwargs))
            result["reviewed"] = "changed"
            return result
        with patch.object(maintenance, "_package_install_signature",
                          side_effect=changed):
            with self.assertRaisesRegex(RuntimeError, "plan changed after Review"):
                maintenance.apply_package_uninstall(self.app, plan)
        self.assertTrue(package.is_dir())
        self.assertTrue((self.app.RUNTIME_DATA / "mason/bin/taplo").is_symlink())
        self.assertFalse(maintenance._package_journal(self.app).exists())
        self.assertEqual(list(self.app.DATA.glob(
            maintenance.PACKAGE_TRANSACTION_PREFIX + "*")), [])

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

        def core_release(instance, root):
            original_init(instance, root)
            instance.core = [name for name in instance.core if name == "typst"]

        self.fake_release()
        self.selection({"typst": "tools/typst/typst"}, releases={})
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("taplo")
        with patch.object(renorm_config.Catalog, "__init__", core_release):
            plan = maintenance.plan_package_uninstall(self.app, "taplo", config=config)
        self.assertFalse(plan["errors"], plan["errors"])

        with patch.object(renorm_deps.Dependencies, "sync_mason_records",
                          side_effect=RuntimeError("injected commit failure")), \
                patch.object(renorm_config, "restore",
                             side_effect=RuntimeError("injected rollback failure")), \
                patch.object(renorm_config.Catalog, "__init__", core_release), \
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

        def core_release(instance, root):
            original_init(instance, root)
            instance.core = [name for name in instance.core if name == "typst"]

        self.fake_release()
        self.selection({"typst": "tools/typst/typst"}, releases={})
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("taplo")
        with patch.object(renorm_config.Catalog, "__init__", core_release):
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
                    patch.object(renorm_config.Catalog, "__init__", core_release), \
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

        def core_release(instance, root):
            original_init(instance, root)
            instance.core = [name for name in instance.core if name == "typst"]

        self.fake_release()
        self.selection({"typst": "tools/typst/typst"}, releases={})
        config = self.save_config()
        config["languages"]["toml"] = {"lsp": True, "formatter": True}
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        package = self.owned_mason("taplo")
        with patch.object(renorm_config.Catalog, "__init__", core_release):
            plan = maintenance.plan_package_uninstall(self.app, "taplo", config=config)
        real_write = maintenance._write_package_journal

        def interrupted(app, data):
            if data.get("state") == "installed":
                raise OSError("injected interruption before journal update")
            return real_write(app, data)

        with patch.object(renorm_config.Catalog, "__init__", core_release), \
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
                         {"lsp": True, "formatter": True})

    def test_custom_feature_lifecycle_installs_and_removes_independently(self):
        config = self.save_config("pdf_preview")
        original_init = renorm_config.Catalog.__init__

        def no_core(instance, root):
            original_init(instance, root)
            instance.core = []

        def unpack(instance, name, target, archive=None):
            target.mkdir(parents=True, exist_ok=True)
            path = target / instance.release_entry(name)
            path.write_text("#!/bin/sh\n"
                            "case \"$1\" in\n"
                            "  --version) printf '%s\\n' 'termpdf 0.5.0' ;;\n"
                            "  --help) printf '%s\\n' '--watch --force-kitty --control-socket' ;;\n"
                            "esac\n")
            path.chmod(0o755)
            return path

        with patch.object(renorm_config.Catalog, "__init__", no_core):
            report = maintenance.inventory(self.app, config)
            termpdf = report["by_name"]["termpdf"]
            self.assertFalse(termpdf["installed"])
            self.assertFalse(termpdf["missing"])
            self.assertIn("PDF Preview", termpdf["used_by"])

            options = self.dependency_options(config)
            _deps, selected, actions, _policy = self.app.dependency_plan(options)
            self.assertNotIn("termpdf", selected)
            self.assertNotIn("termpdf", actions)

            plan = maintenance.plan_package_repair(
                self.app, ["termpdf"], config=config, install_missing=True)
            self.assertFalse(plan["errors"])
            self.assertEqual(plan["items"][0]["action"], "private-install")
            with patch.object(renorm_deps.Dependencies, "unpack", unpack):
                maintenance.apply_package_repair(self.app, plan)
            self.assertIn("termpdf", self.deps().saved()["selected"])
            self.deps().candidate_evidence(
                "termpdf", self.app.RUNTIME_DATA / "tools/termpdf/termpdf", probe=True)
            record = maintenance.inventory(self.app, config)["by_name"]["termpdf"]
            self.assertTrue(record["installed"])
            self.assertTrue(record["selected"])
            clean = maintenance.plan_clean(self.app)
            self.assertNotIn("termpdf", [item["name"] for item in clean["items"]])
            features, _components, unavailable = renorm_validation.feature_status(
                self.catalog, config, {"termpdf": {"ok": True}}, "linux")
            self.assertTrue(features["pdf_preview"])
            self.assertEqual(unavailable, [])

            config["features"]["pdf_preview"] = False
            renorm_config.save(self.app, config)
            self.assertIn("termpdf", self.deps().saved()["selected"])
            features, _components, _unavailable = renorm_validation.feature_status(
                self.catalog, config, {"termpdf": {"ok": True}}, "linux")
            self.assertFalse(features["pdf_preview"])

            config["features"]["pdf_preview"] = True
            renorm_config.save(self.app, config)
            plan = maintenance.plan_package_uninstall(
                self.app, "termpdf", config=config)
            self.assertFalse(plan["errors"])
            self.assertTrue(plan["config"]["features"]["pdf_preview"])
            maintenance.apply_package_uninstall(self.app, plan)
            self.assertNotIn("termpdf", self.deps().saved()["selected"])
            self.assertTrue(renorm_config.load(self.app, self.catalog)["features"]["pdf_preview"])
            features, _components, unavailable = renorm_validation.feature_status(
                self.catalog, config, {}, "linux")
            self.assertFalse(features["pdf_preview"])
            self.assertIn("feature.pdf_preview", unavailable)

            options = self.dependency_options(config)
            options.application_upgrade = True
            _deps, selected, actions, _policy = self.app.dependency_plan(options)
            self.assertNotIn("termpdf", selected)
            self.assertNotIn("termpdf", actions)

            plan = maintenance.plan_package_repair(
                self.app, ["termpdf"], config=config, install_missing=True)
            self.assertFalse(plan["errors"])
            with patch.object(renorm_deps.Dependencies, "unpack", unpack):
                maintenance.apply_package_repair(self.app, plan)
            features, _components, _unavailable = renorm_validation.feature_status(
                self.catalog, config, {"termpdf": {"ok": True}}, "linux")
            self.assertTrue(features["pdf_preview"])

    def test_package_uninstall_rejects_config_changed_after_review(self):
        config, package, plan, _base, _target = self.package_uninstall_fixture()
        changed = renorm_config.load(self.app, self.catalog)
        changed["features"]["document_preview"] = True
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

    def test_workspace_start_blocks_and_recovers_package_staging(self):
        _config, package, plan, base, target = self.package_uninstall_fixture()
        backup_token = {"version": 1, "state": "installing", "base": base,
                        "target": target, "txid": "0" * 32, "manifest": None}
        for state in ("staging", "staged"):
            with self.subTest(state=state):
                data = self.stage_taplo_removal(plan, base, target)
                if state == "staging":
                    # Simulate termination mid-staging: one entry is still in place.
                    last = data["entries"][-1]
                    original, backup = Path(last["path"]), Path(last["backup"])
                    backup.rename(original)
                data["state"] = state
                maintenance._write_package_journal(self.app, data)
                journal = maintenance._package_journal(self.app)
                with patch.object(maintenance, "_recover_package_transaction",
                                  side_effect=AssertionError("recovery during startup")):
                    with self.assertRaisesRegex(
                            RuntimeError, "interrupted package transaction.*must be recovered"):
                        with renorm_managed.workspace_start(self.app):
                            self.fail("workspace admitted during unresolved package transaction")
                self.assertTrue(journal.is_file())
                # The shared startup lock was released; exclusive recovery can proceed.
                with maintenance.locked(self.app):
                    pass
                self.assertFalse(journal.exists())
                self.assertTrue(package.is_dir())
                with renorm_managed.workspace_start(self.app):
                    pass

    def test_workspace_start_blocks_install_tokens_and_ambiguity(self):
        _config, package, plan, base, target = self.package_uninstall_fixture()
        data = self.stage_taplo_removal(plan, base, target)
        data["state"] = "installing"
        maintenance._write_package_journal(self.app, data)
        # Missing install token is unresolved evidence until recovery runs.
        with self.assertRaisesRegex(RuntimeError, "interrupted package transaction"):
            with renorm_managed.workspace_start(self.app):
                self.fail("workspace admitted without package recovery")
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
        journal = maintenance._package_journal(self.app)
        with self.assertRaisesRegex(RuntimeError, "interrupted package transaction"):
            with renorm_managed.workspace_start(self.app):
                self.fail("workspace admitted with unresolved install token")
        with self.assertRaisesRegex(RuntimeError, "Cannot prove"):
            maintenance._recover_package_transaction(self.app)
        self.assertTrue(journal.is_file())
        self.assertTrue(maintenance._package_token(self.app).is_file())
        with self.assertRaisesRegex(RuntimeError, "interrupted package transaction"):
            with renorm_managed.workspace_start(self.app):
                self.fail("workspace admitted after ambiguous recovery")
        token["state"] = "committed"
        maintenance._write_package_token(self.app, token)
        maintenance._recover_package_transaction(self.app)
        self.assertFalse(journal.exists())
        with renorm_managed.workspace_start(self.app):
            pass

    def test_workspace_start_blocks_corrupt_journal_and_allows_stale_token(self):
        journal = maintenance._package_journal(self.app)
        journal.write_text("{not valid json")
        with self.assertRaisesRegex(
                RuntimeError, "interrupted package transaction.*unreadable"):
            with renorm_managed.workspace_start(self.app):
                self.fail("workspace admitted with corrupt package journal")
        self.assertEqual(journal.read_text(), "{not valid json")
        journal.unlink()
        # A token without a journal is stale evidence and does not block startup.
        maintenance._write_package_token(self.app, {
            "version": 1, "state": "installing", "base": None, "target": None,
            "txid": None, "manifest": None})
        with renorm_managed.workspace_start(self.app):
            pass
        self.assertTrue(maintenance._package_token(self.app).is_file())
        self.assertIsNone(maintenance.package_transaction_evidence(self.app).get("journal"))

    def test_workspace_start_preserves_application_activation_protection(self):
        activation = self.app.STATE / renorm_managed.JOURNAL
        activation.write_text("{}")
        with self.assertRaisesRegex(RuntimeError, "application activation"):
            with renorm_managed.workspace_start(self.app):
                self.fail("workspace admitted during application activation")
        self.assertTrue(activation.is_file())

    def test_package_repair_plan_distinguishes_redeploy_and_mason_repair(self):
        self.save_config()
        self.selection({"typst": "tools/typst/typst"}, releases={})
        fake_tool(self.app.RUNTIME_DATA / "tools/typst/typst")
        original_init = renorm_config.Catalog.__init__

        def core_release(instance, root):
            original_init(instance, root)
            instance.core = [name for name in instance.core if name == "typst"]

        with patch.object(renorm_config.Catalog, "__init__", core_release):
            plan = maintenance.plan_package_repair(self.app, ["typst"])
        self.assertFalse(plan["errors"])
        self.assertEqual(plan["items"][0]["action"], "private-redeploy")
        self.assertEqual(plan["refresh_private"], ["typst"])
        package = self.owned_mason("ruff", "0.17.7")
        (package / "ruff").unlink()
        with patch.object(renorm_config.Catalog, "__init__", core_release):
            plan = maintenance.plan_package_repair(self.app, ["ruff"])
        self.assertFalse(plan["errors"])
        self.assertEqual(plan["items"][0]["action"], "mason-reinstall")


    def test_missing_mason_install_requires_private_eligibility(self):
        config = self.save_config()
        config["languages"]["python"]["lsp"] = True
        config["dependencies"]["overrides"]["pyright"] = "shared"
        config["preset"] = "custom"
        renorm_config.save(self.app, config)
        with patch.object(maintenance, "_capture_install", return_value="plan"):
            shared = maintenance.plan_package_repair(
                self.app, ["pyright"], install_missing=True)
            config["dependencies"]["overrides"]["pyright"] = "private"
            renorm_config.save(self.app, config)
            private = maintenance.plan_package_repair(
                self.app, ["pyright"], install_missing=True)
        self.assertTrue(any("Shared" in error for error in shared["errors"]))
        self.assertFalse(private["errors"])
        self.assertEqual(private["items"][0]["action"], "mason-install")

    def test_package_repair_rejects_shared_configured_private_copies(self):
        config = self.save_config("document_preview")
        config["dependencies"]["overrides"].update({"typst": "shared", "ruff": "shared"})
        renorm_config.save(self.app, config)
        runtime = self.runtime()
        private = fake_tool(runtime / "tools/typst/typst")
        shared = fake_tool(self.app.ENTRY.parent / "typst")
        package = self.owned_mason("ruff", "0.17.7")
        before_shared = shared.read_bytes()
        deps = self.deps()
        self.selection({
            "typst": str(shared),
            "ruff": str(shared.parent / "ruff"),
        }, releases={"typst": deps.releases["typst"]["sha256"]},
            verified={"typst": renorm_deps.signature(private)})
        plan = maintenance.plan_package_repair(self.app, ["typst", "ruff"])
        self.assertEqual(plan["items"], [])
        self.assertEqual(plan["refresh_private"], [])
        errors = " ".join(plan["errors"])
        self.assertIn("typst: configured for Shared use", errors)
        self.assertIn("ruff: configured for Shared use", errors)
        self.assertTrue(private.is_file())
        self.assertEqual(shared.read_bytes(), before_shared)
        self.assertTrue(package.is_dir())

    def test_package_repair_refreshes_only_requested_release_scope(self):
        self.save_config("document_preview")
        runtime = self.runtime()
        fake_tool(runtime / "tools/typst/typst")
        fake_tool(runtime / "tools/pandoc/pandoc", "pandoc", "pandoc 3.14")
        self.selection({"typst": "tools/typst/typst",
                        "pandoc": "tools/pandoc/pandoc"}, releases={})
        with patch.object(maintenance, "_capture_install", return_value="plan"):
            plan = maintenance.plan_package_repair(self.app, ["typst"])
        self.assertFalse(plan["errors"], plan["errors"])
        self.assertEqual(plan["refresh_private"], ["typst"])
        self.assertEqual([item["name"] for item in plan["items"]], ["typst"])
        self.assertEqual(plan["items"][0]["action"], "private-redeploy")
        self.assertNotIn("pandoc", plan["refresh_private"])
        saved = self.deps().saved()
        self.assertEqual(saved["selected"]["pandoc"], "tools/pandoc/pandoc")

    def test_package_repair_blocks_running_work_for_release_refresh(self):
        self.save_config("document_preview")
        runtime = self.runtime()
        fake_tool(runtime / "tools/typst/typst")
        self.selection({"typst": "tools/typst/typst"}, releases={})
        activity = {"sessions": ["renormterm-live"], "terminals": [],
                    "previews": [], "workspaces": [], "operations": [],
                    "unknown": False}
        with patch.object(maintenance, "_capture_install", return_value="plan"), \
                patch.object(maintenance, "activity", return_value=activity):
            plan = maintenance.plan_package_repair(self.app, ["typst"])
        self.assertFalse(plan["errors"], plan["errors"])
        self.assertEqual(plan["refresh_private"], ["typst"])
        self.assertTrue(any("Close running RenormTerm work before replacing packages" in
                            blocker for blocker in plan["blockers"]))
        with patch.object(self.app, "install") as install:
            with self.assertRaisesRegex(RuntimeError, "Close running RenormTerm work"):
                maintenance.apply_package_repair(self.app, plan)
        install.assert_not_called()

    def test_application_upgrade_refreshes_changed_private_release_pin(self):
        config = self.save_config("document_preview")
        runtime = self.runtime()
        path = fake_tool(runtime / "tools/typst/typst")
        deps = self.deps()
        self.selection({"typst": "tools/typst/typst"},
                       releases={"typst": "0" * 64},
                       verified={"typst": renorm_deps.signature(path)})
        self.assertIn("typst", deps.release_refresh_names(
            (self.deps().saved().get("selected") or {})))
        options = self.dependency_options(config)
        options.application_upgrade = True
        with patch.object(renorm_config, "load", return_value=None), \
                redirect_stdout(io.StringIO()):
            _deps, _selected, actions, _policy = self.app.dependency_plan(options)
        self.assertEqual(actions["typst"], ("private", None))

    def test_application_upgrade_refreshes_changed_private_release_content(self):
        config = self.save_config("document_preview")
        runtime = self.runtime()
        path = fake_tool(runtime / "tools/typst/typst")
        deps = self.deps()
        pin = deps.releases["typst"]["sha256"]
        self.selection({"typst": "tools/typst/typst"},
                       releases={"typst": pin},
                       verified={"typst": renorm_deps.signature(path)})
        path.write_text(path.read_text() + "\n# changed\n")
        self.assertIn("typst", deps.release_refresh_names(
            (self.deps().saved().get("selected") or {})))
        options = self.dependency_options(config)
        options.application_upgrade = True
        with patch.object(renorm_config, "load", return_value=None), \
                redirect_stdout(io.StringIO()):
            _deps, _selected, actions, _policy = self.app.dependency_plan(options)
        self.assertEqual(actions["typst"], ("private", None))


if __name__ == "__main__":
    unittest.main()
