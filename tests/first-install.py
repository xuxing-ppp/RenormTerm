#!/usr/bin/env python3
"""Structured first-install planning, disclosure and durable transaction tests."""

from contextlib import contextmanager, redirect_stdout
import io
import copy
import json
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import renorm_config
import renorm_deps
import renorm_install as installer
renorm_install = installer
import renorm_maintenance
import renorm_managed
import renorm_private


class FakeManager:
    @staticmethod
    def read_json(path):
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return None

    @staticmethod
    def write_file(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)


def inactive():
    return {"status": "inactive", "sessions": [], "terminals": [],
            "workspaces": [], "unknown": False}


def tool(path, version="tool 1.0"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{version}'\n")
    path.chmod(0o755)
    return path


class FirstInstallBase(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.app = SimpleNamespace(
            ROOT=ROOT,
            HOME=self.base / "home",
            CONFIG=self.base / "config/renormterm",
            DATA=self.base / "data/renormterm",
            STATE=self.base / "state/renormterm",
            RUNTIME_DATA=self.base / "data/renormterm/runtime",
            CACHE=self.base / "cache/renormterm",
            RUNTIME=self.base / "run",
            ENTRY=self.base / "home/.local/bin/renorm",
            MANIFEST=self.base / "state/renormterm/deployment.json",
            Manager=FakeManager,
            host=SimpleNamespace(DARWIN=False, LINUX=True),
        )
        for directory in (self.app.CONFIG, self.app.STATE, self.app.CACHE,
                          self.app.RUNTIME):
            directory.mkdir(parents=True, exist_ok=True)
        self.app.install_lazy = lambda runtime: None
        self.app.editor_check = lambda *args, **kwargs: None
        self.app.relocate_links = lambda stage: None
        self.app.shell_hook_plan = lambda app, current=None: ([], [])
        self.app.paths = lambda: {}
        self.app.manifest = lambda: {}
        self.app.owned_link = lambda path, known: (
            path.is_symlink() and str(path.readlink()) == known.get(str(path)))
        self.app.replace_deployment_link = self._replace_link
        self.catalog = renorm_config.Catalog(ROOT)
        self.shared_missing = set()
        self.shared_root = self.base / "shared"
        self.release_calls = []
        patcher = patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                               side_effect=self._resolve)
        patcher.start()
        self.addCleanup(patcher.stop)
        host_patcher = patch.object(installer, "host", SimpleNamespace(DARWIN=False, LINUX=True))
        host_patcher.start()
        self.addCleanup(host_patcher.stop)

    def _replace_link(self, path, target):
        path = Path(path)
        if target is None:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            path.unlink()
        path.symlink_to(target)

    def _resolve(self, deps, name, config=None, *, policy=None, probe=True,
                 recheck=False, exclude=None):
        provider = policy or deps.configured_policy(config, name)
        if provider == "shared" and name not in self.shared_missing:
            target = tool(self.shared_root / name)
            return {
                "name": name, "provider": "shared", "target": target,
                "result": {"ok": True, "version": "shared 1.0"},
                "status": "compatible", "error": "", "installable": False,
                "candidates": [{"source": "shared", "path": target, "ok": True}],
                "alternative": None,
            }
        return {
            "name": name, "provider": provider, "target": None, "result": None,
            "status": "uninstalled" if provider == "private" else "incompatible",
            "error": f"no compatible {provider} installation",
            "installable": provider == "private", "candidates": [],
            "alternative": None,
        }

    def options(self, **overrides):
        values = dict(
            preset=None, feature=[], language=[], component=[], dep=[],
            mode=None, dependency_mode=None, update=False, local=False,
            dry_run=False, archives=None, pilot=False, yes=True,
            prune_unused_private=False,
        )
        values.update(overrides)
        return SimpleNamespace(**values)


class FirstInstallPlanTests(FirstInstallBase):
    def test_three_presets_scope_core_and_out_of_scope_initialization(self):
        minimal_scope = {}
        for preset in ("minimal", "recommended", "full"):
            self.shared_missing = {"typst"}  # out of scope for Minimal
            plan = installer.plan_first_install(
                self.app, self.options(preset=preset, dep=[("zellij", "private")]))
            self.assertFalse(plan["blockers"], plan["blockers"])
            scope = set(plan["scope"])
            minimal_scope[preset] = scope
            applicable_core = set(self.catalog.core) & set(
                renorm_deps.platform_tools(set(self.catalog.core)))
            self.assertTrue(applicable_core <= scope)
            self.assertTrue(all(plan["config"]["features"].values()))
            self.assertTrue(all(
                value for roles in plan["config"]["languages"].values()
                for value in roles.values()))
            self.assertEqual(set(plan["config"]["dependencies"]["providers"]),
                             set(self.catalog.tool_names()))
            self.assertEqual(plan["config"]["dependencies"]["providers"]["zellij"],
                             "private")
            self.assertNotIn("preset", plan["config"])
            # Out-of-scope dependencies are initialized explicitly only.
            self.assertEqual(
                plan["config"]["dependencies"]["providers"]["typst"], "private")
            if preset == "full":
                self.assertIn("typst", {item["name"] for item in plan["items"]})
            else:
                self.assertNotIn("typst", {item["name"] for item in plan["items"]})
            # Planning writes no configuration, runtime, record or plan state.
            self.assertFalse(renorm_config.config_path(self.app).exists())
            self.assertFalse(renorm_private.record_path(self.app).exists())
            self.assertFalse(self.app.RUNTIME_DATA.exists())
            self.assertFalse(renorm_install.journal_path(self.app).exists())
            self.assertFalse((self.app.STATE / "execution-plan.json").exists())
        self.assertTrue(minimal_scope["minimal"] < minimal_scope["recommended"])
        self.assertTrue(minimal_scope["recommended"] < minimal_scope["full"])
        # Selected range is not additional; all selected installations stay visible.
        full = installer.plan_first_install(
            self.app, self.options(preset="full", dep=[("zellij", "private")]))
        self.assertTrue(full["installations"])
        self.assertEqual(full["additional"], [])
        for item in full["installations"]:
            self.assertFalse(item["additional"])
            self.assertEqual(item["chain"], [item["name"]])
        text = installer.format_plan(full)
        self.assertIn("Selected scope and complete plan:", text)
        self.assertIn("Additional Installations:\n  None", text)
        for item in full["installations"]:
            self.assertIn(item["name"], text)

    def test_missing_shared_rejects_whole_order_and_auto_private_never_installs_shared(self):
        self.shared_missing = {"zellij", "git"}
        plan = installer.plan_first_install(
            self.app, self.options(preset="minimal"))
        # Auto picks Private where supported, without installing Shared software.
        self.assertEqual(plan["config"]["dependencies"]["providers"]["zellij"], "private")
        self.assertEqual(plan["config"]["dependencies"]["providers"]["git"], "shared")
        self.assertTrue(any(item["name"] == "zellij" and item["action"] == "install"
                            for item in plan["items"]))
        self.assertTrue(any("git:" in blocker for blocker in plan["blockers"]))
        self.assertTrue(any(item["name"] == "git" and item["action"] == "blocked"
                            for item in plan["items"]))
        # Explicit Shared missing also rejects the whole order.
        self.shared_missing = {"zellij"}
        explicit = installer.plan_first_install(
            self.app, self.options(preset="minimal", dep=[("zellij", "shared")]))
        self.assertTrue(any("zellij:" in blocker for blocker in explicit["blockers"]))
        # Executing a blocked plan returns before any persistent write.
        with patch.object(installer, "_begin", side_effect=AssertionError("started transaction")):
            with self.assertRaisesRegex(installer.InstallError, "blocked"):
                with redirect_stdout(io.StringIO()):
                    installer.install_first(self.app, self.options(
                        preset="minimal", dep=[("zellij", "shared")]))
        self.assertFalse(renorm_config.config_path(self.app).exists())
        self.assertFalse(self.app.RUNTIME_DATA.exists())
        self.assertFalse(renorm_private.record_path(self.app).exists())


class AdditionalDisclosureTests(FirstInstallBase):
    def _plan(self):
        catalog = copy.copy(self.catalog)
        catalog.mason = dict(catalog.mason)
        catalog.mason["pyright"] = dict(catalog.mason["pyright"], runtime=["node", "typst"])
        catalog.mason["node"] = {"label": "Node", "executable": "node", "runtime": ["helper"]}
        catalog.mason["helper"] = {"label": "Helper", "executable": "helper"}
        catalog.private_supported("nvim")
        catalog._release_names = (
            set(catalog._release_names) | {"pyright", "node", "typst", "helper", "make"})
        config = catalog.default_config()
        for name in catalog.tool_names():
            config["dependencies"]["providers"][name] = (
                "private" if name in {"pyright", "node", "typst", "helper", "make"} else "shared")
        # Healthy recorded Private installation is reused read-only.
        root = renorm_private.expected_location(self.app, "typst",
                                               renorm_private.BACKEND_RELEASE)
        tool(root / "typst", "typst 0.15.1")
        records = renorm_private.load(self.app)
        record = renorm_private.capture(
            self.app, "typst", renorm_private.BACKEND_RELEASE, root,
            version="typst 0.15.1")
        renorm_private.save(self.app, renorm_private.set_record(records, "typst", record))
        releases = {
            name: {"url": f"https://example.invalid/{name}-1.0.tar.gz", "sha256": "b" * 64}
            for name in ("pyright", "node", "helper", "make")
        }

        class PlanDeps:
            def __init__(self):
                self.catalog = catalog
                self.mason = catalog.mason
                self.releases = releases

            @contextmanager
            def observation(self):
                yield

            def configured_policy(self, config, name):
                return config["dependencies"]["providers"][name]

            @staticmethod
            def release_entry(name):
                return name

            def resolve(self, name, config=None, probe=True):
                provider = self.configured_policy(config, name)
                if provider == "shared" and name == "rg":
                    return {"status": "compatible", "target": self.root_shared,
                            "result": {"ok": True, "version": "ripgrep 16.0.0"},
                            "error": "", "installable": False,
                            "candidates": [], "alternative": None}
                if provider == "private" and name == "typst":
                    target = Path(root) / "typst"
                    return {"status": "compatible", "target": target,
                            "result": {"ok": True, "version": "typst 0.15.1"},
                            "error": "", "installable": False,
                            "candidates": [], "alternative": None}
                return {"status": "uninstalled", "target": None, "result": None,
                        "error": "not installed", "installable": True,
                        "candidates": [], "alternative": None}

            root_shared = tool(self.base / "shared/rg")

        deps = PlanDeps()
        required = {"pyright", "node", "typst", "helper", "make", "rg"}
        return installer.build_plan(
            self.app, config, goals={"pyright"}, required=required,
            operation="install", deps=deps, catalog=catalog)

    def test_direct_indirect_prep_only_additions_and_healthy_reuse(self):
        plan = self._plan()
        self.assertEqual(plan["blockers"], [])
        items = {item["name"]: item for item in plan["items"]}
        self.assertFalse(items["pyright"]["additional"])
        self.assertEqual(items["pyright"]["type"], "selected")
        self.assertEqual(items["pyright"]["action"], "install")
        self.assertTrue(items["node"]["additional"])
        self.assertEqual(items["node"]["type"], "direct-runtime-prerequisite")
        self.assertEqual(items["node"]["chain"], ["pyright", "node"])
        self.assertTrue(items["helper"]["additional"])
        self.assertEqual(items["helper"]["type"], "indirect-runtime-prerequisite")
        self.assertEqual(items["helper"]["chain"], ["pyright", "node", "helper"])
        self.assertEqual(items["node"]["type_label"], "direct runtime prerequisite")
        self.assertEqual(items["helper"]["type_label"], "indirect runtime prerequisite")
        self.assertTrue(items["make"]["additional"])
        self.assertEqual(items["make"]["type"], "preparation-only")
        self.assertEqual(items["make"]["type_label"], "preparation-only tool")
        self.assertIn("Preparation-only", items["make"]["reason"])
        # Healthy installation is reused and is never an additional install.
        self.assertEqual(items["typst"]["action"], "reuse")
        self.assertFalse(items["typst"]["additional"])
        self.assertEqual(items["rg"]["action"], "verify-shared")
        self.assertFalse(items["rg"]["additional"])
        self.assertEqual([item["name"] for item in plan["additional"]],
                         ["helper", "make", "node"])
        presentation = installer.plan_presentation(plan)
        section = next(item for item in presentation["sections"]
                       if item["id"] == "additional")
        self.assertEqual(section["heading"], "Additional Installations")
        self.assertEqual([item["name"] for item in section["items"]],
                         ["helper", "make", "node"])
        for item in section["items"]:
            self.assertTrue(item["source"])
            self.assertTrue(item["version"])
            self.assertTrue(item["type_label"])
            self.assertTrue(item["reason"])
            self.assertTrue(item["chain"])
        text = installer.format_plan(plan)
        self.assertIn("Additional Installations:", text)
        self.assertIn("reason: ", text)
        self.assertIn("chain: pyright -> node -> helper", text)
        self.assertNotIn("  typst:", text.split("Additional Installations:", 1)[1])


class DurableInstallationTests(FirstInstallBase):
    def setUp(self):
        super().setUp()
        self.shared_missing = set()
        # Only two explicit Private tools are installed in these transactions.
        rename = renorm_deps.Dependencies.unpack

        def unpack(deps, name, target, archive_path=None):
            self.release_calls.append(name)
            target.mkdir(parents=True, exist_ok=True)
            entry = target / deps.release_entry(name)
            entry.parent.mkdir(parents=True, exist_ok=True)
            tool(entry, f"{name} 1.0")
            (target / "LICENSE").write_text("fixture license")
            return entry

        self.unpack_patch = patch.object(renorm_deps.Dependencies, "unpack", new=unpack)
        self.unpack_patch.start()
        self.addCleanup(self.unpack_patch.stop)
        self.check_patch = patch.object(
            renorm_deps.Dependencies, "check",
            new=lambda deps, name, path, env=None: (f"{name} 1.0", ""))
        self.check_patch.start()
        self.addCleanup(self.check_patch.stop)
        self.activity_patch = patch.object(
            renorm_maintenance, "activity", side_effect=lambda app: inactive())
        self.activity_patch.start()
        self.addCleanup(self.activity_patch.stop)

    def private_options(self, **overrides):
        values = dict(preset="minimal", yes=True,
                      dep=[("zellij", "private"), ("tree-sitter", "private")])
        values.update(overrides)
        return self.options(**values)

    def test_successful_first_install_commits_record_only_after_verified_runtime(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(installer.install_first(self.app, self.private_options()), 0)
        config = renorm_config.load(self.app, self.catalog)
        self.assertEqual(config["version"], 3)
        self.assertEqual(config["dependencies"]["providers"]["zellij"], "private")
        self.assertEqual(set(config["dependencies"]["providers"]),
                         set(self.catalog.tool_names()))
        for name in ("zellij", "tree-sitter"):
            state = renorm_private.health(self.app, name)
            self.assertEqual(state["status"], renorm_private.HEALTHY, state)
            self.assertTrue((self.app.RUNTIME_DATA / "tools" / name).is_dir())
            record = renorm_private.record(self.app, name)
            self.assertEqual(record["version"], f"{name} 1.0")
            self.assertEqual(record["pin"], renorm_private.current_pin(
                self.app, name, renorm_private.BACKEND_RELEASE))
        self.assertFalse(renorm_install.journal_path(self.app).exists())
        leftovers = [path for path in Path(self.app.DATA).iterdir()
                     if path.name.startswith(installer.ROOT_PREFIX)]
        self.assertEqual(leftovers, [])
        for stale in (self.app.RUNTIME_DATA / "dependencies.json",
                      self.app.RUNTIME_DATA / "commands",
                      self.app.RUNTIME_DATA / "mason-selected.txt",
                      self.app.STATE / "dependencies.json",
                      self.app.STATE / "execution-plan.json",
                      self.app.STATE / "validation"):
            self.assertFalse(stale.exists(), stale)

    def test_interactive_confirmation_rejects_changed_shared_selection(self):
        def confirm(prompt):
            self.shared_missing.add("git")
            return "yes"

        with patch.object(sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", side_effect=confirm), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(installer.InstallError, "plan changed"):
                installer.install_first(self.app, self.private_options(yes=False))
        self.assertFalse(installer.transaction_pending(self.app))
        self.assertFalse(self.app.RUNTIME_DATA.exists())

    def test_shell_hook_write_preserves_external_parent_mode(self):
        home = self.app.HOME
        home.mkdir(mode=0o755)
        os.chmod(home, 0o755)
        bashrc = home / ".bashrc"
        before = b"export USER_SETTING=1\n"
        bashrc.write_bytes(before)
        bashrc.chmod(0o640)
        after = before + b"# RenormTerm hook\n"
        record = {"path": str(bashrc), "shell": "bash",
                  "separator": False, "created": False}
        self.app.shell_hook_plan = lambda app, current=None: ([{
            "path": bashrc, "key": "shell_bashrc", "shell": "bash",
            "before": before, "after": after, "mode": 0o640,
        }], [record])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(installer.install_first(
                self.app, self.options(preset="minimal", yes=True,
                                       dep=[("zellij", "private")])), 0)
        self.assertEqual(home.stat().st_mode & 0o777, 0o755)
        self.assertEqual(bashrc.read_bytes(), after)
        self.assertEqual(bashrc.stat().st_mode & 0o777, 0o640)
        # RenormTerm-owned state remains private.
        self.assertEqual(self.app.STATE.stat().st_mode & 0o777, 0o700)
        self.assertEqual(renorm_private.health(self.app, "zellij")["status"],
                         renorm_private.HEALTHY)

    def test_preparation_uses_staged_private_nvim_interpreter(self):
        checks = []

        def editor(path, **kwargs):
            candidate = kwargs.get("nvim")
            checks.append((str(path), candidate, bool(candidate and Path(candidate).is_file())))

        self.app.editor_check = editor
        with redirect_stdout(io.StringIO()):
            self.assertEqual(installer.install_first(
                self.app, self.options(preset="minimal", yes=True,
                                       dep=[("nvim", "private")])), 0)
        self.assertEqual(len(checks), 1)
        stage, candidate, existed = checks[0]
        self.assertIn(".renorm-install-", stage)
        self.assertTrue(candidate and candidate.startswith(stage))
        self.assertTrue(candidate.endswith("nvim-linux-x86_64/bin/nvim")
                        or candidate.endswith("nvim-macos-arm64/bin/nvim"), candidate)
        self.assertTrue(existed)
        self.assertEqual(renorm_private.health(self.app, "nvim")["status"],
                         renorm_private.HEALTHY)

    def test_incompatible_staged_private_nvim_is_not_used_for_mason_preparation(self):
        calls = []
        self.app.editor_check = lambda *args, **kwargs: calls.append((args, kwargs))

        def check(deps, name, path, env=None):
            if name == "nvim":
                return "nvim 0.11.6", "requires >= 0.13.0"
            return f"{name} 1.0", ""

        with patch.object(renorm_deps.Dependencies, "check", new=check):
            with self.assertRaisesRegex(installer.InstallError, "not compatible"):
                with redirect_stdout(io.StringIO()):
                    installer.install_first(
                        self.app, self.options(preset="minimal", yes=True,
                                               dep=[("nvim", "private")]))
        self.assertEqual(calls, [])
        self.assertFalse(renorm_config.config_path(self.app).exists())
        self.assertFalse(renorm_private.record_path(self.app).exists())
        self.assertFalse(self.app.RUNTIME_DATA.exists())
        self.assertFalse(installer.journal_path(self.app).exists())

    def test_apply_failure_rolls_back_runtime_configuration_and_records(self):
        config_path = renorm_config.config_path(self.app)
        records_path = renorm_private.record_path(self.app)
        original = installer._atomic_write

        def fail(path, data, mode, *, temporary=None):
            if Path(path) == records_path:
                raise installer.InstallError("injected record write failure")
            return original(path, data, mode, temporary=temporary)

        with patch.object(installer, "_atomic_write", side_effect=fail):
            with self.assertRaises(installer.InstallError):
                with redirect_stdout(io.StringIO()):
                    installer.install_first(self.app, self.private_options())
        self.assertFalse(config_path.exists())
        self.assertFalse(records_path.exists())
        self.assertFalse(self.app.RUNTIME_DATA.exists())
        self.assertFalse(renorm_install.journal_path(self.app).exists())
        leftovers = [path for path in Path(self.app.DATA).iterdir()
                     if path.name.startswith(installer.ROOT_PREFIX)]
        self.assertEqual(leftovers, [])
        for stale in (self.app.STATE / "execution-plan.json",
                      self.app.RUNTIME_DATA / "dependencies.json"):
            self.assertFalse(stale.exists(), stale)

    def test_preparation_failure_cleans_staging_and_commits_no_record(self):
        with patch.object(renorm_deps.Dependencies, "check",
                          new=lambda deps, name, path, env=None: ("tool", "bad content")):
            with self.assertRaisesRegex(installer.InstallError, "bad content"):
                with redirect_stdout(io.StringIO()):
                    installer.install_first(self.app, self.private_options())
        self.assertFalse(renorm_config.config_path(self.app).exists())
        self.assertFalse(renorm_private.record_path(self.app).exists())
        self.assertFalse(self.app.RUNTIME_DATA.exists())
        self.assertFalse(renorm_install.journal_path(self.app).exists())

    def _partial_crash(self):
        """Leave a journal in installing state after runtime and config writes."""
        journal = installer._begin(self.app)
        prepared = installer._prepare_transaction(
            self.app, installer.plan_first_install(self.app, self.private_options()),
            self.private_options(), journal)
        payloads = prepared.pop("payloads")
        journal.update(prepared)
        journal["state"] = "installing"
        installer._write_journal(self.app, journal)
        runtime = journal["runtime"]
        Path(runtime["staged"]).rename(Path(runtime["target"]))
        config_entry = next(entry for entry in journal["files"]
                            if Path(entry["path"]) == renorm_config.config_path(self.app))
        installer._atomic_write(
            Path(config_entry["path"]), payloads[config_entry["path"]],
            config_entry["after"]["mode"])
        return journal, payloads

    def test_interrupted_install_is_recovered_under_maintenance_lock(self):
        journal, _payloads = self._partial_crash()
        self.assertTrue(installer.transaction_pending(self.app))
        evidence = installer.transaction_evidence(self.app)
        self.assertEqual(evidence["state"], "installing")
        # Opening a workspace refuses pending installation evidence.
        with self.assertRaisesRegex(RuntimeError, "interrupted installation transaction"):
            with renorm_managed.workspace_start(self.app):
                pass
        for status in ("active", "unknown"):
            with patch.object(renorm_maintenance, "activity", return_value={"status": status}):
                with self.assertRaisesRegex(RuntimeError, "before recovery"):
                    with renorm_maintenance.locked(self.app):
                        self.fail("recovery proceeded without idle evidence")
            self.assertTrue(installer.transaction_pending(self.app))
            self.assertTrue(self.app.RUNTIME_DATA.exists())
        # The common maintenance lock settles the proven rollback.
        with renorm_maintenance.locked(self.app):
            pass
        self.assertFalse(renorm_config.config_path(self.app).exists())
        self.assertFalse(renorm_private.record_path(self.app).exists())
        self.assertFalse(self.app.RUNTIME_DATA.exists())
        self.assertFalse(installer.transaction_pending(self.app))
        self.assertFalse(Path(journal["root"]).exists())

    def test_ambiguous_install_evidence_is_preserved_and_blocks_writes(self):
        journal, _payloads = self._partial_crash()
        config_path = renorm_config.config_path(self.app)
        foreign = b"foreign configuration content\n"
        config_path.write_bytes(foreign)
        with self.assertRaisesRegex(installer.InstallError, "preserved"):
            installer.recover(self.app)
        self.assertTrue(installer.transaction_pending(self.app))
        self.assertTrue(Path(journal["root"]).is_dir())
        self.assertEqual(config_path.read_bytes(), foreign)
        evidence = installer.transaction_evidence(self.app)
        self.assertEqual(evidence["state"], "rollback-failed")
        with self.assertRaises(installer.InstallError):
            with renorm_maintenance.locked(self.app):
                pass
        self.assertEqual(config_path.read_bytes(), foreign)
        self.assertTrue(installer.transaction_pending(self.app))

    def _managed_deployment(self):
        deployment = {
            "root": str(self.base / "managed-app"), "owner": "renormterm",
            "artifact": None, "artifact_id": None, "registered": False,
            "kind": "artifact",
        }
        source = {"revision": "test", "version": "test", "summary": "test",
                  "dirty": False, "provenance": "local"}
        return deployment, source

    def test_managed_first_install_commits_manifest_and_links_with_transaction(self):
        link = self.app.HOME / ".local/bin/renorm"
        self.app.paths = lambda: {link: ROOT / "bin/renorm"}
        deployment, source = self._managed_deployment()
        options = self.options(preset="minimal", yes=True, dep=[("zellij", "private")],
                               managed_targets=self.app.paths())
        self.shared_missing = {"tree-sitter"}
        with patch("renorm_deployment.inspect", return_value=deployment), \
                patch("renorm_deployment.check_install"), \
                patch("renorm_deployment.revision_info", return_value=source), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(installer.install_first(self.app, options), 0)
        manifest = json.loads(self.app.MANIFEST.read_text())
        self.assertEqual(manifest["application_owner"], "renormterm")
        self.assertEqual(manifest["links"][str(link)], str(ROOT / "bin/renorm"))
        self.assertNotIn("activation", manifest)
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.readlink(), ROOT / "bin/renorm")
        self.assertEqual(renorm_private.health(self.app, "zellij")["status"],
                         renorm_private.HEALTHY)
        self.assertFalse(installer.transaction_pending(self.app))

    def test_managed_manifest_failure_rolls_back_links_runtime_config_and_records(self):
        link = self.app.HOME / ".local/bin/renorm"
        self.app.paths = lambda: {link: ROOT / "bin/renorm"}
        deployment, source = self._managed_deployment()
        options = self.options(preset="minimal", yes=True, dep=[("zellij", "private")],
                               managed_targets=self.app.paths())
        original = installer._atomic_write

        def fail(path, data, mode, *, temporary=None):
            if Path(path) == self.app.MANIFEST:
                raise installer.InstallError("injected manifest failure")
            return original(path, data, mode, temporary=temporary)

        with patch("renorm_deployment.inspect", return_value=deployment), \
                patch("renorm_deployment.check_install"), \
                patch("renorm_deployment.revision_info", return_value=source), \
                patch.object(installer, "_atomic_write", side_effect=fail), \
                redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(installer.InstallError, "injected manifest failure"):
                installer.install_first(self.app, options)
        self.assertFalse(link.exists() or link.is_symlink())
        self.assertFalse(self.app.MANIFEST.exists())
        self.assertFalse(renorm_config.config_path(self.app).exists())
        self.assertFalse(renorm_private.record_path(self.app).exists())
        self.assertFalse(self.app.RUNTIME_DATA.exists())
        self.assertFalse(installer.transaction_pending(self.app))

    def test_active_runtime_blocks_before_transaction(self):
        active = {"status": "active", "sessions": ["rt-active"], "terminals": [],
                  "workspaces": [{"session": "rt-active", "path": "/tmp/rt-active"}],
                  "unknown": False}
        with patch.object(renorm_maintenance, "activity", return_value=active):
            with patch.object(installer, "_begin", side_effect=AssertionError("started")):
                with self.assertRaisesRegex(installer.InstallError, "Close running"):
                    with redirect_stdout(io.StringIO()):
                        installer.install_first(self.app, self.private_options())
        self.assertFalse(installer.journal_path(self.app).exists())


if __name__ == "__main__":
    unittest.main()
