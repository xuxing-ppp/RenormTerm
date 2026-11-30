#!/usr/bin/env python3
"""RenormTerm Manager entry, reviewed plans and curses smoke tests."""

from contextlib import contextmanager
import io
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

from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

import renorm_config
import renorm_deps
import renorm_maintenance
import renorm_manager
import renorm_platform


def load_app():
    loader = SourceFileLoader("renorm_manager_fixture", str(ROOT / "bin/renorm"))
    spec = spec_from_loader(loader.name, loader)
    module = module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


class FakeManager:
    def __init__(self, base):
        self.base = base
        self.store = base / "state/renormterm/managed"
        self.socket = base / "run/zellij/tmux"
        self.panes_value = []
        self.created = 0
        self.focused = False
        self.calls = []
        self.origin_value = None
        self.session_live = {}

    @staticmethod
    def private(path):
        path.mkdir(parents=True, mode=0o700, exist_ok=True)

    @staticmethod
    def write_file(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
        path.chmod(0o600)

    def origin(self):
        return self.origin_value

    def menu_theme(self):
        return "dark"

    def zellij(self, *args, **options):
        self.calls.append(args)
        if "new-pane" in args:
            self.created += 1
            self.panes_value = [{
                "id": 5, "pane_id": "terminal_5", "is_plugin": False, "exited": False,
                "terminal_command": str(ROOT / "bin/renorm") + " _manager",
            }]
            return SimpleNamespace(returncode=0, stdout="terminal_5\n", stderr="")
        if "list-panes" in args:
            return SimpleNamespace(returncode=0,
                                   stdout=json.dumps(self.panes_value), stderr="")
        if "list-clients" in args:
            pane = "terminal_5" if self.focused else "terminal_1"
            return SimpleNamespace(
                returncode=0, stderr="",
                stdout="CLIENT_ID ZELLIJ_PANE_ID RUNNING_COMMAND\n1 " + pane + " bash\n")
        if "pipe" in args:
            if "renorm-focus-pane" in args:
                self.focused = True
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def panes(self, name):
        return self.panes_value

    def zellij_sessions(self, **options):
        return self.session_live

    def terminals(self, workspace=None):
        return []

    def scope(self, kind, key=""):
        return set()

    def live(self):
        return {}

    @contextmanager
    def locked(self, write=False):
        data = {"workspaces": {"renormterm-abcdef012345": {"path": str(self.base / "project")}},
                "terminals": {}}
        yield data


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.app = load_app()
        self.addCleanup(lambda: sys.modules.pop("renorm_manager_fixture", None))
        self.manager = FakeManager(self.base)
        self.manager.origin_value = "renormterm-abcdef012345"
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
            ROOT=ROOT,
            host=SimpleNamespace(DARWIN=False, LINUX=True, MANAGED=False,
                                 copy_runtime=renorm_platform.copy_runtime,
                                 preview_ended=renorm_platform.preview_ended),
            manager=lambda: self.manager,
            zellij_env=lambda make=True: {"ZELLIJ_SOCKET_DIR": str(self.base / "run/zellij")},
            paths=lambda: {},
            install_lazy=lambda runtime: None,
            editor_check=lambda *args, **kwargs: None,
            needs_lua_launcher_repair=lambda runtime: False,
        )
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.app.STATE.mkdir(parents=True, exist_ok=True)
        self.catalog = renorm_config.Catalog(ROOT)
        renorm_config.save(self.app, self.catalog.default_config())

    def test_manager_pane_requires_the_exact_internal_argument(self):
        panes = [
            {"id": 1, "terminal_command": str(ROOT / "bin/renorm") + " _manager",
             "is_plugin": False, "exited": False},
            {"id": 2, "terminal_command": str(ROOT / "bin/renorm") + " _manager-open",
             "is_plugin": False, "exited": False},
            {"id": 3, "terminal_command": "/tmp/renorm _manager/other",
             "is_plugin": False, "exited": False},
            {"id": 4, "terminal_command": str(ROOT / "bin/renorm") + " _manager",
             "is_plugin": False, "exited": True},
        ]
        found = renorm_manager.manager_pane(panes)
        self.assertEqual(renorm_manager.pane_id(found), "terminal_1")
        self.assertEqual(
            renorm_manager.pane_id(renorm_manager.manager_pane(panes, {"pane": "terminal_1"})),
            "terminal_1")

    def test_open_workspace_reuses_and_focuses_an_existing_manager(self):
        self.manager.panes_value = [{
            "id": 5, "pane_id": "terminal_5", "is_plugin": False, "exited": False,
            "terminal_command": str(ROOT / "bin/renorm") + " _manager",
        }]
        with patch.dict(os.environ, {"ZELLIJ_ORIGIN_PANE_ID": "terminal_1",
                                     "ZELLIJ_PANE_ID": "1"}, clear=False):
            self.assertEqual(renorm_manager.open_workspace(self.app), 0)
        self.assertEqual(self.manager.created, 0)
        self.assertTrue(self.manager.focused)

    def test_open_workspace_creates_once_then_reuses(self):
        with patch.dict(os.environ, {"ZELLIJ_ORIGIN_PANE_ID": "terminal_1",
                                     "ZELLIJ_PANE_ID": "1"}, clear=False):
            self.assertEqual(renorm_manager.open_workspace(self.app), 0)
            self.assertEqual(self.manager.created, 1)
            self.manager.focused = False
            self.assertEqual(renorm_manager.open_workspace(self.app), 0)
        self.assertEqual(self.manager.created, 1)
        self.assertTrue(self.manager.focused)

    def test_stale_instance_record_is_cleared(self):
        renorm_manager.write_record(self.app, "renormterm-abcdef012345", "terminal_9")
        record = renorm_manager.record_path(self.app, "renormterm-abcdef012345")
        data = json.loads(record.read_text())
        data["pid"] = 99999999
        record.write_text(json.dumps(data))
        self.assertIsNone(renorm_manager.stale_record(self.app, "renormterm-abcdef012345"))
        self.assertFalse(record.exists())

    def test_plan_file_is_private_and_removed_after_load(self):
        value = {"version": 1, "kind": "update", "request": {"kind": "update", "only": ["x"]},
                 "expect": "0" * 64}
        path = renorm_manager.write_plan(self.app, value)
        try:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(renorm_manager.load_plan(self.app, path)["kind"], "update")
            self.assertFalse(path.exists())
        finally:
            path.unlink(missing_ok=True)

    def test_plan_file_outside_state_is_rejected(self):
        outside = self.base / "outside.json"
        outside.write_text("{}")
        with self.assertRaises(RuntimeError):
            renorm_manager.load_plan(self.app, outside)

    def test_config_apply_rejects_a_changed_snapshot(self):
        config = self.catalog.default_config()
        config["features"]["git"] = True
        base = renorm_config.snapshot(self.app)
        plan = {"version": 1, "kind": "config", "base": renorm_manager.snapshot_digest(base),
                "config": config, "prune_unused_private": False,
                "output": "reviewed", "digest": "0" * 64}
        changed = self.catalog.default_config()
        changed["features"]["pdf_preview"] = True
        renorm_config.save(self.app, changed)
        with self.assertRaises(renorm_manager.ConfigChanged):
            renorm_manager.apply_config_plan(self.app, plan)

    def test_config_apply_rejects_a_changed_install_plan(self):
        config = self.catalog.default_config()
        base = renorm_config.snapshot(self.app)
        plan = {"version": 1, "kind": "config", "base": renorm_manager.snapshot_digest(base),
                "config": config, "prune_unused_private": False,
                "output": "reviewed", "digest": "0" * 64}
        with patch.object(renorm_manager, "capture_install", return_value="different plan"):
            with self.assertRaises(renorm_manager.PlanChanged):
                renorm_manager.apply_config_plan(self.app, plan)

    def test_config_apply_passes_snapshot_and_prune_to_install(self):
        config = self.catalog.default_config()
        config["features"]["git"] = True
        base = renorm_config.snapshot(self.app)
        captured = {}

        def install(options):
            captured["options"] = options

        plan = {"version": 1, "kind": "config", "base": renorm_manager.snapshot_digest(base),
                "config": config, "prune_unused_private": True,
                "output": "reviewed",
                "digest": __import__("hashlib").sha256(b"reviewed").hexdigest()}
        with patch.object(renorm_manager, "capture_install", return_value="reviewed"), \
                patch.object(self.app, "install", side_effect=install):
            renorm_manager.apply_config_plan(self.app, plan)
        options = captured["options"]
        self.assertEqual(options.expected_config, base)
        self.assertTrue(options.prune_unused_private)
        self.assertTrue(options.full_scan)
        self.assertEqual(options.config_data["features"]["git"], True)

    def test_reviewed_operation_digest_is_enforced(self):
        request = {"kind": "clean", "paths": ["/tmp/example"]}
        with patch.object(renorm_manager, "build_operation_plan",
                          return_value={"kind": "clean", "items": []}):
            with self.assertRaises(renorm_manager.PlanChanged):
                renorm_manager.apply_request(
                    self.app, {"request": request, "expect": "0" * 64})

    def test_clean_selection_rejects_blocked_and_missing_items(self):
        plan = {"items": [
            {"category": "cache", "path": "/tmp/a", "size": 1, "blocked": None},
            {"category": "private", "path": "/tmp/b", "size": 2, "blocked": "running"},
        ], "notices": [], "total": 3}
        with self.assertRaises(RuntimeError):
            renorm_maintenance.select_clean(plan, ["/tmp/b"])
        with self.assertRaises(RuntimeError):
            renorm_maintenance.select_clean(plan, ["/tmp/missing"])
        selected = renorm_maintenance.select_clean(plan, ["/tmp/a"])
        self.assertEqual([item["path"] for item in selected["items"]], ["/tmp/a"])

    def test_update_digest_includes_selected_scope(self):
        plan = {"refresh_private": ["a"], "refresh_shared": ["b"], "missing_core": [],
                "missing_optional": [], "duplicates": [], "blocked": [], "running": {}}
        with patch.object(renorm_maintenance, "plan_update", return_value=plan):
            left = renorm_manager.build_operation_plan(
                self.app, {"kind": "update", "only": ["a"]})
            right = renorm_manager.build_operation_plan(
                self.app, {"kind": "update", "only": ["b"]})
        self.assertNotEqual(renorm_manager.plan_digest(left), renorm_manager.plan_digest(right))

    def test_uninstall_blocks_runtime_and_configuration(self):
        for category in ("runtime", "config"):
            with self.subTest(category=category):
                with self.assertRaises(RuntimeError):
                    renorm_manager.build_operation_plan(
                        self.app, {"kind": "uninstall", "remove": [category]})


    def test_table_layout_hides_low_priority_columns_without_misalignment(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        columns = [("Tool", 20, 5), ("Policy", 10, 5), ("Source", 12, 5),
                   ("Version", 18, 5), ("Backend", 16, 3)]
        active, starts = ui._table_layout(columns, 60)
        self.assertEqual([title for title, _size, _priority in active],
                         ["Tool", "Policy", "Source"])
        self.assertEqual(starts, [0, 22, 34])
        active, _starts = ui._table_layout(columns, 100)
        self.assertEqual(len(active), 5)

    def test_install_plan_parser_separates_installs_removals_and_keeps(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        output = """Reuse: fd, rg, git
Plan termpdf: private release https://example/termpdf
Plan pyright: private Mason package
Remove unused private tools: gh, lazygit
Retained unused managed Mason packages: marksman
Keep manually installed Mason packages: ruff
"""
        installs, reuse, remove, keep, notes = ui._parse_install_plan(output)
        self.assertEqual([item[0] for item in installs], ["termpdf", "pyright"])
        self.assertEqual(reuse, ["fd", "rg", "git"])
        self.assertEqual(remove, [("Private", "gh, lazygit")])
        self.assertEqual(keep, [("Mason", "marksman"), ("Manual", "ruff")])

    def test_word_wrap_keeps_words_together(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        self.assertEqual(ui._word_wrap("Apply changes before closing Manager?", 30),
                         ["Apply changes before closing", "Manager?"])


    def test_mouse_navigation_and_content_hit_testing(self):
        from renorm_manager_ui import ManagerUI
        from unittest.mock import patch
        import curses
        ui = ManagerUI(self.app)
        ui.session = None
        ui._screen = SimpleNamespace(getmaxyx=lambda: (35, 120))
        ui._nav_positions = {5: 2}
        with patch.object(curses, "getmouse", return_value=(0, 4, 5, 0, curses.BUTTON1_PRESSED)):
            ui._mouse()
        self.assertEqual(ui.section, ("dependencies", None))
        self.assertEqual(ui.focus, "nav")
        ui.section = ("dependencies", None)
        ui._row_positions = {10: 3}
        ui.views[("dependencies", None)] = {"index": 0, "offset": 0}
        with patch.object(curses, "getmouse", return_value=(0, 30, 10, 0, curses.BUTTON1_PRESSED)):
            ui._mouse()
        self.assertEqual(ui.focus, "content")
        self.assertEqual(ui.views[("dependencies", None)]["index"], 3)
        ui.focus = "content"
        ui._row_positions = {8: 1}
        with patch.object(curses, "getmouse", return_value=(0, 4, 8, 0, curses.BUTTON4_PRESSED)):
            ui._mouse()
        self.assertEqual(ui.focus, "nav")

    def test_review_table_width_tracks_terminal(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui.stage["features"]["pdf_preview"] = True
        ui.stage["preset"] = "custom"
        lines = ui._config_review_lines(False, [], [], [], 40)
        text = "\n".join(value for _role, value in lines)
        self.assertIn("Install Dependencies", text)
        self.assertNotIn("Plan" + " " * 40, text)

    def test_shortcut_registry_exposes_manager_binding(self):
        import renorm_keys
        data = renorm_keys.registry(ROOT)
        self.assertIn(["m", "manager", "RenormTerm Manager"], data["actions"])
        bindings = renorm_keys.bindings(data, str(ROOT / "bin/renorm"), "session", "token")
        self.assertIn('"_manager-open"', bindings)

    def test_language_rows_are_collapsed_until_expanded(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        rows = ui._feature_blocks()
        language_rows = [row for row in rows if (row.get("payload") or {}).get("kind") == "language"]
        component_rows = [row for row in rows if (row.get("payload") or {}).get("kind") == "component"]
        self.assertEqual(len(language_rows), len(self.catalog.languages))
        self.assertEqual(component_rows, [])
        ui._toggle_expansion("python")
        expanded = ui._feature_blocks()
        self.assertGreater(
            len([row for row in expanded if (row.get("payload") or {}).get("kind") == "component"]), 0)

    def test_language_state_is_all_partial_or_off(self):
        from renorm_manager_ui import ManagerUI
        ui = ManagerUI(self.app)
        ui.session = None
        ui._toggle_language("python")
        roles = ui.stage["languages"]["python"]
        self.assertTrue(all(roles.values()))
        rows = ui._feature_blocks()
        python = next(row for row in rows if (row.get("payload") or {}).get("id") == "python"
                      and row["payload"]["kind"] == "language")
        self.assertEqual(python["state"], "on")
        role = next(iter(roles))
        ui._toggle_component("python", role)
        rows = ui._feature_blocks()
        python = next(row for row in rows if (row.get("payload") or {}).get("id") == "python"
                      and row["payload"]["kind"] == "language")
        self.assertEqual(python["state"], "mixed")


class ManagerPTYTests(unittest.TestCase):
    @staticmethod
    def isolated_environment(base):
        env = dict(os.environ)
        for key, sub in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                         ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                         ("XDG_CACHE_HOME", "cache"), ("XDG_RUNTIME_DIR", "run")):
            path = base / sub
            path.mkdir(parents=True, exist_ok=True)
            env[key] = str(path)
        env["TERM"] = "xterm-256color"
        env["RENORM_PYTHON"] = sys.executable
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        return env

    @staticmethod
    def wait_for(client, needle, timeout=12):
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            client.drain()
            if needle in client.output:
                return True
            if client.exited():
                return False
            time.sleep(0.05)
        return False

    @unittest.skipUnless(sys.version_info >= (3, 11), "launcher requires Python 3.11+")
    def test_manager_starts_switches_pages_resizes_and_quits(self):
        from renorm_test import Frontend
        import time

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        env = self.isolated_environment(base)
        client = Frontend([sys.executable, "-B", str(ROOT / "bin/renorm"),
                           "manage", "--direct"], env)
        self.addCleanup(client.cleanup)

        self.assertTrue(self.wait_for(client, b"RenormTerm Manager"))
        for key in (b"2", b"3", b"4", b"1"):
            os.write(client.fd, key)
            time.sleep(0.25)
            client.drain()
            self.assertFalse(client.exited())
        import fcntl
        import struct
        import termios
        fcntl.ioctl(client.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 20, 60, 0, 0))
        os.kill(client.pid, __import__("signal").SIGWINCH)
        time.sleep(0.4)
        client.drain()
        self.assertIn(b"Overview", client.output)
        os.write(client.fd, b"q")
        deadline = time.monotonic() + 5
        while not client.exited() and time.monotonic() < deadline:
            time.sleep(0.05)
            client.drain()
        self.assertTrue(client.exited())
        self.assertEqual(client.status, 0)

    @unittest.skipUnless(sys.version_info >= (3, 11), "launcher requires Python 3.11+")
    def test_unsaved_exit_can_discard_staged_changes(self):
        from renorm_test import Frontend
        import time

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        env = self.isolated_environment(base)
        client = Frontend([sys.executable, "-B", str(ROOT / "bin/renorm"), "_manager"], env)
        self.addCleanup(client.cleanup)
        self.assertTrue(self.wait_for(client, b"RenormTerm Manager"))
        for key in (b"2", b"j", b" "):
            os.write(client.fd, key)
            time.sleep(0.3)
            client.drain()
        self.assertTrue(self.wait_for(client, b"Unsaved", 5))
        os.write(client.fd, b"q")
        self.assertTrue(self.wait_for(client, b"Apply changes before closing"))
        self.assertFalse(client.exited())
        os.write(client.fd, b"k")
        time.sleep(0.2)
        os.write(client.fd, b"\n")
        deadline = time.monotonic() + 5
        while not client.exited() and time.monotonic() < deadline:
            time.sleep(0.05)
            client.drain()
        self.assertTrue(client.exited())
        self.assertEqual(client.status, 0)
        self.assertFalse((base / "config/renormterm/config.json").exists())


if __name__ == "__main__":
    unittest.main()
