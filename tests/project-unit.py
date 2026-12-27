#!/usr/bin/env python3
"""Project state and keyboard checks without sockets or a user systemd manager."""

import curses
from contextlib import contextmanager, redirect_stdout
import hashlib
import inspect
from io import StringIO
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
from renorm_display import display_width, tail_clip
from renorm_manage import Manager
from renorm_prompt import ESCAPE, PASTE_END, PASTE_START, Prompt
import renorm_process as process_state
import renorm_managed
import renorm_github as github
import renorm_keys
import renorm_client
import renorm_title
from renorm_client import TitleFilter


def serve_zellij(test, path, session):
    child = subprocess.Popen(
        [sys.executable, "-B", "-c", "import time; time.sleep(60)",
         "--server", str(path)],
        env=dict(os.environ, ZELLIJ_SESSION_NAME=session),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop():
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)

    test.addCleanup(stop)
    return child


class ShortcutTests(unittest.TestCase):
    def setUp(self):
        self.data = renorm_keys.registry(ROOT)
        self.sequences = [key for seq, _, _, *extra in self.data["actions"]
                          for key in (seq, *(extra[1] if len(extra) > 1 else []))]

    def test_single_prefix_and_passthrough(self):
        data = self.data
        base = renorm_keys.bindings(data, "renorm")
        self.assertNotIn('SwitchToMode "Pane";', base)
        for choice, sequence in (("Ctrl+r", "18"), ("Ctrl+g", "7"), ("Ctrl+b", "2"), ("F8", "27 91 49 57 126")):
            settings = {"workspace_prefix": choice}
            self.assertEqual(renorm_keys.effective_prefix(data, settings), choice)
            self.assertEqual(renorm_keys.effective_prefix(data, settings, "F8"), "F8")
            self.assertEqual(settings["workspace_prefix"], choice)
            keys = renorm_keys.bindings(data, "renorm", "workspace", "token", prefix=choice)
            self.assertEqual(keys.count('SwitchToMode "Pane";'), 1)
            key = choice.replace("+", " ")
            self.assertIn(f'bind "{key}" {{ SwitchToMode "Pane";', keys)
            self.assertIn(f'bind "{key}" {{ SwitchToMode "Normal"; Write {sequence};', keys)

    def test_generated_workspace_shortcuts(self):
        data = self.data
        self.assertNotIn("r", data["groups"])
        self.assertEqual(data["groups"]["f"], "Find")
        self.assertEqual(data["groups"]["l"], "Layout")
        self.assertEqual(data["groups"]["b"], "Tabs")
        self.assertEqual(data["groups"]["w"], "Workspace")
        keys = renorm_keys.bindings(data, "renorm", "workspace", "client", prefix="F8")
        self.assertNotIn('bind "Ctrl r" { SwitchToMode "Pane";', keys)
        for binding in ('bind "F8" { SwitchToMode "Pane";',
                        'bind "l" { SwitchToMode "EnterSearch";',
                        'bind "b" { SwitchToMode "RenameTab";'):
            self.assertIn(binding, keys)
        self.assertNotIn('bind "r" { SwitchToMode "Resize";', keys)
        hints = renorm_keys.hints(data)
        self.assertEqual(hints["Session"].splitlines(), [
            "b  Browse · Project", "p  Switch Project · Project",
            "d  Detach · Project", "c  Close Project · Project",
        ])
        self.assertIn('bind "d" { SwitchToMode "Normal"; Detach; }', keys)
        self.assertNotIn('"renorm-popup" "stop"', keys)
        self.assertNotIn('bind "F8" { SwitchToMode "Pane";',
                         renorm_keys.bindings(data, "renorm", "workspace", "client"))
        self.assertIn('bind "," { SwitchToMode "Normal"; Run "renorm" "_manage" "shortcut:settings"',
                      keys)
        self.assertIn("s  Save Current File", hints["RenameTab"])
        self.assertIn("l/Right  Focus Right", hints["EnterSearch"])
        self.assertIn("s  Resize Split", hints["EnterSearch"])
        self.assertIn("S  Pane Layout", hints["EnterSearch"])
        self.assertIn('bind "S" { Run "renorm" "_manage" "resize-pane-enter"',
                      keys)
        self.assertNotIn("shortcut:resize_pane", keys)
        self.assertNotIn('bind "R" { SwitchToMode "Resize"; }', keys)
        self.assertIn('bind "Ctrl F12" { SwitchToMode "Resize"; }', keys)
        self.assertIn('bind "Ctrl Alt F12" { SwitchToMode "Normal"; }', keys)
        pane = keys.split("    pane {", 1)[1].split("\n    tab {", 1)[0]
        resize = keys.split("    resize {", 1)[1].split("\n    normal {", 1)[0]
        entersearch = keys.split("    entersearch {", 1)[1].split("\n    renametab {", 1)[0]
        for block in (pane, resize):
            self.assertIn('bind "Ctrl F12" { Run "/bin/true"', block)
            self.assertIn('bind "Ctrl Alt F12" { Run "/bin/true"', block)
        self.assertIn('bind "Ctrl F12" { SwitchToMode "Resize"; }', entersearch)
        self.assertIn('bind "Ctrl Alt F12" { SwitchToMode "Normal"; }', entersearch)
        self.assertIn('bind "Esc" { SwitchToMode "Normal"; }', resize)
        self.assertIn('bind "q" { SwitchToMode "Normal"; }', resize)
        self.assertIn("NoOp;", resize)
        self.assertNotIn('bind "i" { SwitchToMode "Normal"; }', resize)
        for binding in ('bind "h" { Resize "Increase Left"; }',
                        'bind "H" { Resize "Decrease Left"; }',
                        'bind "l" { Resize "Increase Right"; }',
                        'bind "L" { Resize "Decrease Right"; }',
                        'bind "w" { MovePane "Up"; }',
                        'bind "a" { MovePane "Left"; }',
                        'bind "s" { MovePane "Down"; }',
                        'bind "d" { MovePane "Right"; }',
                        'bind "c" { Run "/bin/true" "renorm-layout" "columns" { background true; }; }',
                        'bind "r" { Run "/bin/true" "renorm-layout" "rows" { background true; }; }'):
            self.assertIn(binding, resize)
        self.assertRegex(keys, r'bind [^\n]*"Esc"[^\n]*\{ SwitchToMode "Normal"; \}')
        self.assertEqual(set(hints), set(renorm_keys.MODES.values()))
        self.assertNotIn("Prompt", hints)
        self.assertNotIn("Locked", hints)
        documented = (ROOT / "README.md").read_text().split("<!-- shortcuts:start -->")[1]
        self.assertEqual(documented.split("<!-- shortcuts:end -->")[0].strip(), renorm_keys.readme_table(data))

    def test_ctrl_wheel_is_forwarded_to_the_focused_application(self):
        config = (ROOT / "config/zellij/config.kdl").read_text()
        self.assertIn('bind "Ctrl ScrollUp" { Write 27 91 60 56 48 59 49 59 49 77; }', config)
        self.assertIn('bind "Ctrl ScrollDown" { Write 27 91 60 56 49 59 49 59 49 77; }', config)
        self.assertNotIn('bind "Ctrl ScrollUp" { ResizeScroll', config)
        self.assertNotIn('bind "Ctrl ScrollDown" { ResizeScroll', config)

    def test_registry_groups_and_sequences_are_consistent(self):
        data = self.data
        groups = data["groups"]
        self.assertEqual(set(groups), {"c", "f", "g", "p", "t", "l", "b", "w"})
        self.assertEqual(set(groups), set(renorm_keys.MODES) - {""})
        self.assertEqual(len(self.sequences), len(set(self.sequences)))
        for sequence in self.sequences:
            parts = sequence.split()
            self.assertTrue(1 <= len(parts) <= 2, sequence)
            if len(parts) == 1:
                self.assertNotIn(parts[0], groups)
            else:
                self.assertIn(parts[0], groups)
        for shorter in self.sequences:
            for longer in self.sequences:
                self.assertFalse(shorter != longer
                                 and longer.split()[:len(shorter.split())] == shorter.split(),
                                 f"{shorter} is a prefix of {longer}")
        by_id = {entry[1]: entry for entry in data["actions"]}
        for action, sequence in {"split_right": "l r", "split_below": "l b",
                                 "resize_split": "l s", "resize_pane": "l S",
                                 "grep": "f g", "diagnostics": "c d",
                                 "history": "t h", "close_object": "b c",
                                 "close": "w c"}.items():
            self.assertEqual(by_id[action][0], sequence)
        for entry in data["actions"]:
            for alias in (entry[4] if len(entry) > 4 else []):
                self.assertEqual(alias.split()[0], entry[0].split()[0])

    def test_control_requests_follow_attached_prefix(self):
        for name, sequence in self.data["prefixes"].items():
            with self.subTest(prefix=name):
                control = Mock()
                control.recv.side_effect = [b"left", b"rzpane", b"recent"]
                client = MagicMock(status=None)
                ready = [([control], [], [])] * 3 + [([client.master], [], [])]
                with (patch("renorm_client.select.select", side_effect=ready),
                      patch("renorm_client.os.read", return_value=b""),
                      patch("renorm_client.os.waitpid", return_value=(1, 0)),
                      patch("renorm_client.write_all") as write):
                    renorm_client.Client.wait(client, control, bytes(sequence))
                self.assertEqual([call.args[1] for call in write.call_args_list],
                                 [bytes(sequence) + key for key in (b"\x1b[15~", b"lS", b"wp")])

    def test_project_control_keys_match_registry(self):
        from renorm_client import PROJECT_KEYS
        by_id = {entry[1]: entry[0] for entry in self.data["actions"]}
        expected = {action.encode(): seq.replace(" ", "").encode()
                    for action, seq in by_id.items()
                    if action in {"folder", "recent", "close"}}
        self.assertEqual(PROJECT_KEYS, expected)


class StartupReadinessTests(unittest.TestCase):
    def test_timeout_reports_the_failed_readiness_condition(self):
        from renorm_macos import DarwinManager
        with self.assertRaisesRegex(RuntimeError, "Workspace editor RPC did not initialize"):
            DarwinManager.wait_for(lambda: False, lambda: "Workspace editor RPC did not initialize",
                                   timeout=0)

    def test_failed_client_cleanup_disables_mouse_reporting(self):
        self.assertIn(b"\x1b[?1000l", renorm_client.TERMINAL_RESET)
        self.assertIn(b"\x1b[?1006l", renorm_client.TERMINAL_RESET)
        self.assertIn(b"\x1b[?25h", renorm_client.TERMINAL_RESET)


class ResizeHandoffTests(unittest.TestCase):
    def test_delayed_responses_are_dropped_after_user_input(self):
        self.assertEqual(renorm_client.resize_handoff(b"presize", True),
                         renorm_client.RESIZE_APPROVE)
        self.assertEqual(renorm_client.resize_handoff(b"pcancel", True),
                         renorm_client.RESIZE_CANCEL)
        self.assertIsNone(renorm_client.resize_handoff(b"presize", False))
        self.assertIsNone(renorm_client.resize_handoff(b"pcancel", False))


class LazygitPublishConfigTests(unittest.TestCase):
    def test_publish_requires_a_native_confirmation_prompt(self):
        text = (ROOT / "config/lazygit/config.yml").read_text()
        block = text.split("key: 'p'", 1)[1].split("key: 'o'", 1)[0]
        self.assertEqual(block.count("type: menuFromCommand"), 2)
        self.assertIn("title: Review GitHub publication", block)
        self.assertIn("type: confirm", block)
        self.assertIn("title: Confirm GitHub publication", block)
        self.assertIn("command: 'renorm _github publish {{.Form.Confirm | quote}}'", block)
        self.assertLess(block.index("type: confirm"),
                        block.index("renorm _github publish"))


class ProjectPickerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="rt-picker-", dir="/tmp")
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        app = SimpleNamespace(ROOT=ROOT, STATE=self.base / "state", CACHE=self.base / "cache",
                              zellij_env=lambda _: {"ZELLIJ_SOCKET_DIR": str(self.base / "runtime")})
        self.manager = Manager(app)
        self.rows = [dict(id=f"p{index}", path=str(self.base / f"project-{index}"),
                          status="Closed", tasks="", opened=index, active=False)
                     for index in range(15)]

    def test_choices_keep_structured_columns_and_raw_path(self):
        path = Path.home() / "rt-picker" / "project"
        row = dict(self.rows[0], id="home", path=str(path), status="Detached", tasks="term BUSY")
        with patch.object(self.manager, "workspaces", return_value=[row]):
            rows, items = self.manager.project_choices()
        self.assertEqual(rows, [row])
        self.assertEqual(items, [("home", "~/rt-picker/project", "Detached", "term BUSY", str(path))])

    def test_tail_clip_keeps_a_wide_project_name(self):
        for value in ("~/projects/" + "very-long-" * 4 + "target", "~/项目/" + "长路径" * 5 + "名称",
                      "~/tmp/👩🏽‍💻-project"):
            clipped = tail_clip(value, 12)
            self.assertLessEqual(display_width(clipped), 12)
            self.assertTrue(clipped.startswith("…"))
            self.assertTrue(clipped.endswith(value.rsplit("/", 1)[1][-2:]))

    def test_all_projects_are_listed_most_recent_first(self):
        with patch.object(self.manager, "workspaces", return_value=self.rows), \
                patch.object(sys.stdin, "isatty", return_value=True), \
                patch.object(self.manager, "pick", return_value=None) as pick:
            self.assertEqual(self.manager.projects(), 0)
        items = pick.call_args.args[1]
        self.assertEqual(len(items), 15)
        self.assertEqual(items[0][0], "p14")

    def test_cancel_returns_without_opening_anything(self):
        with patch.object(self.manager, "workspaces", return_value=self.rows), \
                patch.object(sys.stdin, "isatty", return_value=True), \
                patch.object(self.manager, "pick", return_value=None), \
                patch.object(self.manager, "frontend") as frontend, \
                patch.object(self.manager, "switch") as switch:
            self.assertEqual(self.manager.projects(), 0)
        frontend.assert_not_called()
        switch.assert_not_called()

    def test_selection_reuses_the_existing_session_or_opens_the_project(self):
        row = self.rows[0]
        Path(row["path"]).mkdir()
        with patch.object(self.manager, "workspaces", return_value=[row]), \
                patch.object(sys.stdin, "isatty", return_value=True), \
                patch.object(self.manager, "pick", return_value=row["id"]), \
                patch.object(self.manager, "origin", return_value=None), \
                patch.object(self.manager, "ensure_ui") as prepare, \
                patch.object(self.manager, "frontend", return_value=0) as frontend:
            self.assertEqual(self.manager.projects(), 0)
        prepare.assert_called_once_with(row["id"])
        frontend.assert_called_once_with(row["id"])

    def test_missing_project_path_keeps_the_record(self):
        row = self.rows[0]
        with patch.object(self.manager, "workspaces", return_value=[row]), \
                patch.object(sys.stdin, "isatty", return_value=True), \
                patch.object(self.manager, "pick", return_value=row["id"]):
            with self.assertRaisesRegex(RuntimeError, "record was kept"):
                self.manager.projects()

    def test_opening_from_inside_a_multiplexer_uses_the_ssh_shell(self):
        row = self.rows[0]
        Path(row["path"]).mkdir()
        with patch.dict(os.environ, {"ZELLIJ": "1"}), \
                patch.object(self.manager, "workspaces", return_value=[row]), \
                patch.object(sys.stdin, "isatty", return_value=True), \
                patch.object(self.manager, "pick", return_value=row["id"]), \
                patch.object(self.manager, "origin", return_value=None), \
                patch.object(self.manager, "frontend") as frontend:
            with self.assertRaisesRegex(RuntimeError, "outside this terminal multiplexer"):
                self.manager.projects()
        frontend.assert_not_called()


class DrawScreen:
    def __init__(self, height, width, keys):
        self.height = height
        self.width = width
        self.keys = iter(keys)
        self.rows = [[] for _ in range(height)]

    def getmaxyx(self):
        return self.height, self.width

    def bkgdset(self, *args):
        pass

    def erase(self):
        self.rows = [[] for _ in range(self.height)]

    def addstr(self, y, x, text, style):
        self.rows[y].append((x, text, style))

    def refresh(self):
        pass

    def get_wch(self):
        return next(self.keys)


class ProjectPromptTests(unittest.TestCase):
    def draw(self, items, keys=(ESCAPE,), height=16, width=80):
        screen = DrawScreen(height, width, keys)
        with patch("curses.init_pair"), patch("curses.color_pair", side_effect=lambda number: number), \
                patch("curses.curs_set"), patch("curses.mousemask"):
            prompt = Prompt(screen, "dark")
            prompt.choose("Projects", items)
        return prompt, screen

    @staticmethod
    def row(screen, y):
        return "".join(text for _, text, _ in sorted(screen.rows[y]) if text.strip())

    def test_project_columns_headers_and_status_colors(self):
        items = [("a", "~/projects/attached", "Attached", "", "/home/u/projects/attached"),
                 ("b", "~/projects/detached", "Detached", "", "/home/u/projects/detached"),
                 ("c", "~/projects/closed", "Closed", "", "/home/u/projects/closed"),
                 ("e", "~/projects/unknown", "Unknown", "", "/home/u/projects/unknown")]
        prompt, screen = self.draw(items)
        header = {text: (x, style) for x, text, style in screen.rows[2] if text.strip()}
        self.assertEqual(header["PROJECT PATH"][0], 5)
        status_x, _ = header["STATUS"]
        self.assertEqual(status_x + display_width("STATUS"), screen.width - 1)
        self.assertNotIn("|", "".join(text for row in screen.rows for _, text, _ in row))
        expected = ("selected_attached", "detached", "closed", "unknown")
        for index, role in enumerate(expected):
            text = items[index][2]
            style = next(style for _, value, style in screen.rows[3 + index] if value == text)
            self.assertEqual(style, prompt.styles[role])
            self.assertIn(items[index][1], self.row(screen, 3 + index))

    def test_two_column_choices_keep_their_existing_layout(self):
        _, screen = self.draw([("a", "Alpha"), ("b", "Beta")])
        self.assertIn("Alpha", self.row(screen, 2))
        self.assertIn("Beta", self.row(screen, 3))
        self.assertNotIn("PROJECT PATH", "".join(self.row(screen, y) for y in range(screen.height)))

    def test_search_accepts_both_full_and_pretty_paths(self):
        item = ("a", "~/projects/foo", "Detached", "", "/home/person/projects/foo")
        for query in ("/home/person", "~/projects"):
            with self.subTest(query=query):
                _, screen = self.draw([item], list(query) + [ESCAPE])
                self.assertIn("~/projects/foo", self.row(screen, 3))
                self.assertNotIn("No matches", "".join(self.row(screen, y) for y in range(screen.height)))

    def test_narrow_rows_keep_status_and_project_name_before_tasks(self):
        path = "~/a/very/long/directory/project-name"
        tasks = "terminal BUSY (python, node)"
        item = ("a", path, "Detached", tasks, "/home/person/a/very/long/directory/project-name")
        _, screen = self.draw([item], height=16, width=40)
        rendered = self.row(screen, 3)
        self.assertIn("project-name", rendered)
        self.assertIn("Detached", rendered)
        self.assertNotIn("BUSY", rendered)
        status = next((x, text) for x, text, _ in screen.rows[3] if text == "Detached")
        self.assertEqual(status[0] + display_width(status[1]), screen.width - 1)


class WorkspaceRuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="rt-runtime-", dir="/tmp")
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.runtime = self.base / "run"
        self.runtime.mkdir(mode=0o700)
        self.sockets = self.runtime / "renormterm"
        self.sockets.mkdir(mode=0o700)
        app = SimpleNamespace(
            ROOT=ROOT, HOME=self.base / "home", STATE=self.base / "state",
            CACHE=self.base / "cache", RUNTIME=self.runtime, APP="renormterm",
            host=SimpleNamespace(DARWIN=False, MANAGED=False),
            zellij_env=lambda _: {"ZELLIJ_SOCKET_DIR": str(self.sockets)},
            tool_command=lambda name: name, SHELL_BASELINE="RENORM_SHELL_BASELINE",
            shell_baseline=lambda: "{}",
            terminal_env=lambda: {"PATH": os.environ.get("PATH", "")})
        self.manager = Manager(app)
        self.paths = {}
        self.names = {}
        with self.manager.locked(write=True) as data:
            data["version"] = 3
            for key in ("detached", "attached", "exited", "stopped", "unknown", "residual", "empty"):
                path = self.base / key
                self.paths[key] = path
                self.names[key] = self.manager.workspace_name(str(path))
                data["workspaces"][self.names[key]] = {
                    "path": str(path), "closed": key == "exited"}

    def rows(self, sessions, panes, clients=None, terminals=None, live=None):
        clients = clients or {}
        if terminals is not None:
            with self.manager.locked(write=True) as data:
                data["terminals"].update(terminals)
        calls = []
        with patch("renorm_activity.activity",
                   side_effect=AssertionError("normal listing used direct activity")), \
                patch.object(self.manager, "tmux_available", return_value=True), \
                patch.object(self.manager, "live", return_value={} if live is None else live), \
                patch.object(self.manager, "scope", return_value=set()), \
                patch.object(self.manager, "zellij_sessions", return_value=sessions), \
                patch.object(self.manager, "panes",
                             side_effect=lambda name: (calls.append(name), panes.get(name))[1]), \
                patch.object(self.manager, "client_count",
                             side_effect=lambda name: clients.get(name)):
            rows = self.manager.workspaces(all=True)
        return {row["id"]: row for row in rows}, calls

    def test_internal_pane_is_not_a_user_shell(self):
        entry = self.manager.entry
        panes = [
            {"id": 1, "terminal_command": f"{entry} _edit"},
            {"id": 2, "terminal_command": f"{entry} _settings", "is_floating": True},
            {"id": 3, "terminal_command": f"{entry} _manage"},
            {"id": 4, "terminal_command": "/bin/zsh -l"},
            {"id": 5, "terminal_command": "/bin/zsh -l", "exited": True},
        ]
        self.assertTrue(self.manager.is_renorm_internal(panes[1]))
        self.assertTrue(self.manager.is_renorm_internal(panes[2]))
        self.assertFalse(self.manager.is_renorm_internal(panes[3]))
        self.assertEqual([row["id"] for row in self.manager.legacy_panes(panes)], [4])

    def test_darwin_internal_pane_is_not_a_user_shell(self):
        from renorm_macos import DarwinManager
        manager = DarwinManager(self.manager.app)
        entry = manager.entry
        panes = [
            {"id": 1, "terminal_command": f"{entry} _edit"},
            {"id": 2, "terminal_command": f"{entry} _settings", "is_floating": True},
            {"id": 3, "terminal_command": "/bin/zsh -l"},
        ]
        self.assertEqual([row["id"] for row in manager.legacy_panes(panes)], [3])

    def test_darwin_stop_target_ignores_internal_pane_but_not_user_shells(self):
        from renorm_macos import DarwinManager
        manager = DarwinManager(self.manager.app)
        name = self.names["detached"]
        data = {"workspaces": {name: {"path": str(self.paths["detached"])}}, "terminals": {}}
        internal_pane = {"id": 2, "terminal_command": f"{manager.entry} _settings",
                         "is_floating": True}
        with patch.object(manager, "panes", return_value=[internal_pane]), \
                patch.object(manager, "client_records", return_value=[]), \
                patch.object(manager, "client_count", return_value=0):
            target = manager.target(data, "stop", name)
            self.assertEqual(target["legacy"], [])
        shell = {"id": 3, "terminal_command": "/bin/zsh -l"}
        with patch.object(manager, "panes", return_value=[shell]):
            with self.assertRaisesRegex(RuntimeError, "user shell panes"):
                manager.target(data, "stop", name)

    def test_tmux_control_commands_detach_stdin(self):
        app = self.manager.app
        with patch("renorm_manage.command") as command:
            self.manager.tmux("list-panes", "-a")
        command.assert_called_once_with(
            ["tmux", "-N", "-u", "-S", self.manager.socket, "-f", ROOT / "config/tmux.conf",
             "list-panes", "-a"],
            env={"PATH": os.environ.get("PATH", "")}, stdin=subprocess.DEVNULL)

    def socket(self, path):
        if os.path.lexists(path):
            path.unlink()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.listen(8)
        self.addCleanup(listener.close)
        return listener

    def test_live_sessions_are_active_and_stale_panes_are_ignored(self):
        names = self.names
        rows, calls = self.rows(
            {names["detached"]: True, names["attached"]: True, names["exited"]: False},
            {names["detached"]: [{"id": 1}], names["attached"]: [{"id": 2}],
             names["exited"]: [{"id": 3}], names["stopped"]: [{"id": 4}]},
            {names["detached"]: 0, names["attached"]: 2})
        self.assertEqual((rows[names["detached"]]["status"], rows[names["detached"]]["active"]),
                         ("Detached", True))
        self.assertEqual((rows[names["attached"]]["status"], rows[names["attached"]]["active"]),
                         ("Attached", True))
        self.assertEqual((rows[names["exited"]]["status"], rows[names["exited"]]["active"]),
                         ("Closed", False))
        self.assertEqual((rows[names["stopped"]]["status"], rows[names["stopped"]]["active"]),
                         ("Closed", False))
        self.assertNotIn(names["exited"], calls)
        self.assertNotIn(names["stopped"], calls)

    def test_live_but_unreadable_ui_stays_active_and_unknown(self):
        name = self.names["unknown"]
        rows, _ = self.rows({name: True}, {name: None})
        self.assertEqual((rows[name]["status"], rows[name]["active"]), ("Unknown", True))

    def test_query_failure_falls_back_to_panes_and_keeps_unknown(self):
        attached = self.names["attached"]
        unknown = self.names["unknown"]
        rows, _ = self.rows(None, {attached: [{"id": 1}], unknown: None},
                            {attached: 1, unknown: 0})
        self.assertEqual((rows[attached]["status"], rows[attached]["active"]), ("Attached", True))
        self.assertEqual((rows[unknown]["status"], rows[unknown]["active"]), ("Unknown", True))

    def test_persistent_terminal_keeps_closed_project_visible(self):
        name = self.names["residual"]
        identifier = "a" * 32
        rows, _ = self.rows(
            {}, {name: []}, terminals={
                identifier: {"workspace": name, "name": "term", "default_name": "term",
                             "name_auto": True, "created": 1}},
            live={identifier: (False, False, 123, "/dev/tty", False)})
        self.assertEqual((rows[name]["status"], rows[name]["active"], rows[name]["tasks"]),
                         ("Closed", True, "1 persistent terminal"))

    def test_stale_terminal_records_are_filtered_from_list_without_mutation(self):
        name = self.names["residual"]
        records = {
            "a" * 32: {"workspace": name, "name": "A", "default_name": "A",
                       "name_auto": True, "created": 1},
            "b" * 32: {"workspace": name, "name": "B", "default_name": "B",
                       "name_auto": True, "created": 2},
        }
        with self.manager.locked(write=True) as data:
            data["terminals"].update(records)
        before = self.manager.index.read_bytes()
        rows, _ = self.rows({}, {name: []}, terminals=records,
                            live={"b" * 32: (False, False, 123, "/dev/tty", False)})
        self.assertEqual((rows[name]["status"], rows[name]["active"], rows[name]["tasks"]),
                         ("Closed", True, "1 persistent terminal"))
        self.assertEqual(self.manager.index.read_bytes(), before)
        rows, _ = self.rows({}, {name: []}, live={})
        self.assertEqual((rows[name]["status"], rows[name]["active"], rows[name]["tasks"]),
                         ("Closed", False, ""))
        self.assertEqual(self.manager.index.read_bytes(), before)

    def test_unverified_terminal_state_keeps_records_visible(self):
        name = self.names["residual"]
        identifier = "a" * 32
        with self.manager.locked(write=True) as data:
            data["terminals"][identifier] = {"workspace": name, "name": "term",
                                             "default_name": "term", "name_auto": True, "created": 1}
        before = self.manager.index.read_bytes()
        with patch("renorm_activity.activity",
                   side_effect=AssertionError("normal listing used direct activity")), \
                patch.object(self.manager, "tmux_available", return_value=True), \
                patch.object(self.manager, "live", return_value=None), \
                patch.object(self.manager, "zellij_sessions", return_value={}):
            rows = {row["id"]: row for row in self.manager.workspaces(all=True)}
        self.assertEqual((rows[name]["status"], rows[name]["active"], rows[name]["tasks"]),
                         ("Closed", True, "persistent terminal state unverified"))
        self.assertEqual(self.manager.index.read_bytes(), before)

    def test_persistent_backend_unavailable_is_reported_without_pruning(self):
        name = self.names["residual"]
        identifier = "b" * 32
        with self.manager.locked(write=True) as data:
            data["terminals"][identifier] = {"workspace": name, "name": "term",
                                             "default_name": "term", "name_auto": True, "created": 1}
        before = self.manager.index.read_bytes()
        with patch.object(self.manager, "zellij_sessions",
                          side_effect=RuntimeError("zellij unavailable")), \
                patch.object(self.manager, "tmux_available", return_value=False), \
                patch.object(self.manager, "panes",
                             side_effect=AssertionError("panes must not be queried")):
            rows = {row["id"]: row for row in self.manager.workspaces(all=True)}
        self.assertEqual((rows[name]["status"], rows[name]["active"], rows[name]["tasks"]),
                         ("Closed", False, "persistent terminals unavailable"))
        self.assertEqual(self.manager.index.read_bytes(), before)

    def test_legacy_project_index_is_rejected_without_rewriting(self):
        name = self.names["attached"]
        identifier = "c" * 32
        layout = self.manager.path(name) / "layout.json"
        self.manager.private(layout.parent)
        self.manager.write_json(layout, {"version": 3, "tabs": [
            ["row", [["leaf", {"file": str(self.base / "kept.txt")}],
                     ["leaf", {"id": identifier}]]]], "files": [str(self.base / "kept.txt")],
            "tab_order": [{"file": str(self.base / "kept.txt")}, {"id": identifier}]})
        self.manager.write_json(self.manager.index, {
            "version": 2, "workspaces": {name: {"path": str(self.paths["attached"])}},
            "terminals": {identifier: {"workspace": name, "name": "term", "created": 1}}})
        before = (self.manager.index.read_bytes(), layout.read_bytes())
        actions = [
            lambda: self.manager.locked().__enter__(),
            lambda: self.manager.terminals(name),
            lambda: self.manager.project_for(self.paths["attached"]),
            lambda: self.manager.workspaces(),
        ]
        with patch.object(self.manager, "zellij_sessions", return_value={}):
            for action in actions:
                with self.subTest(action=action), \
                        self.assertRaisesRegex(RuntimeError, "cannot be upgraded directly"):
                    action()
        self.assertEqual((self.manager.index.read_bytes(), layout.read_bytes()), before)

    def test_invalid_current_index_records_are_rejected_without_rewriting(self):
        self.manager.write_json(self.manager.index, {
            "version": 3, "workspaces": {"invalid": {"path": "relative"}}, "terminals": {}})
        before = self.manager.index.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "Invalid management index"):
            with self.manager.locked():
                pass
        self.assertEqual(self.manager.index.read_bytes(), before)

    def test_missing_project_index_is_listed_read_only_without_initialization(self):
        fresh = self.base / "fresh"
        project = fresh / "project"
        project.mkdir(parents=True)
        runtime = fresh / "run"
        runtime.mkdir(mode=0o700)
        sockets = runtime / "renormterm"
        sockets.mkdir(mode=0o700)
        app = SimpleNamespace(ROOT=ROOT, HOME=fresh / "home", STATE=fresh / "state",
                              CACHE=fresh / "cache", RUNTIME=runtime, APP="renormterm",
                              host=SimpleNamespace(DARWIN=False, MANAGED=False),
                              zellij_env=lambda _: {"ZELLIJ_SOCKET_DIR": str(sockets)},
                              tool_command=lambda name: name, SHELL_BASELINE="RENORM_SHELL_BASELINE",
                              shell_baseline=lambda: "{}",
                              terminal_env=lambda: {"PATH": os.environ.get("PATH", "")})
        manager = Manager(app)
        manager.zellij_sessions = lambda: {}
        name = manager.project_for(project, opening=True)
        data = json.loads(manager.index.read_text())
        self.assertEqual(data["version"], renorm_managed.INDEX_VERSION)
        self.assertEqual(data["workspaces"][name]["path"], str(project.resolve()))
        self.assertEqual(data["terminals"], {})
        self.assertEqual(manager.terminals(name), [])
        rows = {row["id"]: row for row in manager.workspaces()}
        self.assertEqual(rows[name]["status"], "Closed")
        listed = self.base / "fresh-listed"
        listed.mkdir()
        runtime2 = listed / "run"
        runtime2.mkdir(mode=0o700)
        sockets2 = runtime2 / "renormterm"
        sockets2.mkdir(mode=0o700)
        app2 = SimpleNamespace(ROOT=ROOT, HOME=listed / "home", STATE=listed / "state",
                               CACHE=listed / "cache", RUNTIME=runtime2, APP="renormterm",
                               host=SimpleNamespace(DARWIN=False, MANAGED=False),
                               zellij_env=lambda _: {"ZELLIJ_SOCKET_DIR": str(sockets2)},
                               tool_command=lambda name: name, SHELL_BASELINE="RENORM_SHELL_BASELINE",
                               shell_baseline=lambda: "{}",
                               terminal_env=lambda: {"PATH": os.environ.get("PATH", "")})
        manager2 = Manager(app2)
        manager2.zellij_sessions = lambda: {}
        self.assertEqual(manager2.workspaces(), [])
        self.assertFalse(manager2.index.exists())

    def test_terminals_settle_dead_sessions_and_preserve_unavailable_records(self):
        name = self.names["attached"]
        identifier = "d" * 32
        with self.manager.locked(write=True) as data:
            data["terminals"][identifier] = {"workspace": name, "name": "term",
                                             "default_name": "term", "name_auto": True, "created": 1}
        with patch.object(self.manager, "tmux_available", return_value=True), \
                patch.object(self.manager, "live", return_value={}), \
                patch.object(self.manager, "scope", return_value=set()):
            self.assertEqual(self.manager.terminals(name), [])
        with self.manager.locked() as data:
            self.assertEqual(data["terminals"], {})

        with self.manager.locked(write=True) as data:
            data["terminals"][identifier] = {"workspace": name, "name": "term",
                                             "default_name": "term", "name_auto": True, "created": 1}
        with patch.object(self.manager, "tmux_available", return_value=False):
            rows = self.manager.terminals(name)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["available"])

    def test_deployment_blockers_use_native_terminal_evidence_and_record_labels(self):
        import renorm_linux
        import renorm_maintenance as maintenance
        from types import SimpleNamespace as NS
        name = self.names["attached"]
        identifier = "e" * 32
        with self.manager.locked(write=True) as data:
            data["terminals"][identifier] = {"workspace": name, "name": "term",
                                             "default_name": "term", "name_auto": True, "created": 1}
        runtime = self.base / "activity-run"
        runtime.mkdir(mode=0o700, exist_ok=True)
        app = NS(STATE=self.base / "state", host=NS(MANAGED=False, DARWIN=False),
                 CACHE=self.base / "cache", APP="renormterm", HOME=self.base / "home",
                 RUNTIME=runtime, ROOT=ROOT)
        blockers = maintenance._uninstall_blockers(app)
        self.assertEqual(blockers, [])
        app.host.MANAGED = True
        with patch.object(renorm_linux, "activity_scopes",
                          return_value=(set(), {identifier}, False, False)):
            blockers = maintenance._uninstall_blockers(app)
        self.assertTrue(any("terminals: term" in message for message in blockers), blockers)

    def test_detach_requires_a_single_verified_client_and_leaves_records_untouched(self):
        name = self.names["attached"]
        token = "a" * 32
        clients = {token: {"pid": 123}}
        before = self.manager.index.read_bytes()
        with patch.object(self.manager, "client_records", return_value=clients) as records, \
                patch.object(self.manager, "client_count", return_value=1) as count, \
                patch.object(self.manager, "request_detach") as detach, \
                patch.object(self.manager, "prepare") as prepare, patch.object(self.manager, "leave_client") as leave:
            self.manager.queue_action(name, "detach")
            detach.assert_called_once_with(token, clients[token])
            detach.reset_mock()
            for value, entries in ((2, clients), (None, clients), (1, {}), (1, dict(clients, other={})), (0, clients)):
                with self.subTest(count=value, records=entries):
                    count.return_value = value
                    records.return_value = entries
                    with self.assertRaisesRegex(RuntimeError, "workspace prefix then w d"):
                        self.manager.queue_action(name, "detach")
            count.return_value = 1
            records.return_value = clients
            self.manager.private(self.manager.clients_dir / token)
            request = self.manager.clients_dir / token / "request.json"
            request.write_text("{}")
            with self.assertRaisesRegex(RuntimeError, "connection changed"):
                self.manager.queue_action(name, "detach")
            detach.assert_not_called()
            prepare.assert_not_called()
            leave.assert_not_called()
            self.assertEqual(request.read_text(), "{}")
        self.assertEqual(self.manager.index.read_bytes(), before)

    def test_resize_pane_enter_checks_the_focused_tab(self):
        name = self.names["attached"]
        focused = dict(id=2, tab_id=1, is_plugin=False, exited=False,
                       is_suppressed=False, is_floating=False, is_fullscreen=False)
        other = dict(focused, id=3)
        with patch.dict(os.environ, {"ZELLIJ_ORIGIN_PANE_ID": "terminal_2"}), \
                patch.object(self.manager, "identify_client", return_value="client"), \
                patch.object(self.manager, "panes", return_value=[focused, other]), \
                patch.object(self.manager, "editor", return_value="1") as editor, \
                patch.object(self.manager, "send_client") as send:
            self.manager.menu("resize-pane-enter", "client", name)
            self.assertIn("exit_resize", editor.call_args.args[1])
            self.assertEqual([call.args for call in send.call_args_list],
                             [("client", "rzmark"), ("client", "presize")])
        focused["is_fullscreen"] = True
        with patch.dict(os.environ, {"ZELLIJ_ORIGIN_PANE_ID": "terminal_2"}), \
                patch.object(self.manager, "identify_client", return_value="client"), \
                patch.object(self.manager, "panes", return_value=[focused, other]), \
                patch.object(self.manager, "editor", return_value="1") as editor, \
                patch.object(self.manager, "send_client") as send:
            self.manager.menu("resize-pane-enter", "client", name)
            self.assertTrue(any("Pane Zoom" in call.args[1] for call in editor.call_args_list))
            self.assertEqual([call.args for call in send.call_args_list],
                             [("client", "rzmark"), ("client", "pcancel")])
        focused["is_fullscreen"] = False
        with patch.dict(os.environ, {"ZELLIJ_ORIGIN_PANE_ID": "terminal_2"}), \
                patch.object(self.manager, "identify_client", return_value="client"), \
                patch.object(self.manager, "panes", return_value=[focused]), \
                patch.object(self.manager, "editor", return_value="1") as editor, \
                patch.object(self.manager, "send_client") as send:
            self.manager.menu("resize-pane-enter", "client", name)
            self.assertTrue(any("another tiled pane" in call.args[1] for call in editor.call_args_list))
            self.assertEqual([call.args for call in send.call_args_list],
                             [("client", "rzmark"), ("client", "pcancel")])

    def test_resize_pane_is_a_client_action(self):
        name = self.names["attached"]
        with patch.object(self.manager, "identify_client", return_value="client"), \
                patch.object(self.manager, "send_client") as send:
            self.manager.queue_action(name, "resize_pane", token="client")
        send.assert_called_once_with("client", "rzpane")

    def test_retired_popup_and_client_queue_cannot_stop_a_project(self):
        name = self.names["attached"]
        with patch.object(self.manager, "identify_client", return_value="client"), \
                patch.object(self.manager, "prepare") as prepare, patch.object(self.manager, "send_client") as send:
            self.manager.menu("stop", "client", name)
            self.manager.queue_action(name, "stop", token="client")
        prepare.assert_not_called()
        send.assert_not_called()


class CliTests(unittest.TestCase):
    def run_cli(self, *args, cwd=None):
        with tempfile.TemporaryDirectory(prefix="rt-cli-", dir="/tmp") as directory:
            home = Path(directory)
            env = os.environ.copy()
            env.update(HOME=str(home))
            env.pop("RENORM_PYTHON", None)
            for name in ("CONFIG", "DATA", "STATE", "CACHE", "RUNTIME"):
                env[f"XDG_{name}_HOME"] = str(home / name.lower())
            env.pop("ZELLIJ", None)
            env.pop("TMUX", None)
            return subprocess.run([sys.executable, "-B", str(ROOT / "bin/renorm"), *args],
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, timeout=60, cwd=cwd)

    def test_main_help_is_hierarchical_and_side_effect_free(self):
        with tempfile.TemporaryDirectory(prefix="rt-help-", dir="/tmp") as directory:
            home = Path(directory)
            env = os.environ.copy()
            env.update(HOME=str(home))
            env.pop("RENORM_PYTHON", None)
            for name in ("CONFIG", "DATA", "STATE", "CACHE", "RUNTIME"):
                env[f"XDG_{name}_HOME"] = str(home / name.lower())
            result = subprocess.run([sys.executable, "-B", str(ROOT / "bin/renorm"), "--help"],
                                    capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(result.returncode, 0)
            self.assertIn("Workspace:", result.stdout)
            self.assertIn("manage --help", result.stdout)
            self.assertNotIn("install", result.stdout)
            self.assertEqual(list(home.iterdir()), [])

    def test_manage_help_and_subcommand_help(self):
        result = self.run_cli("manage", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Installation:", result.stdout)
        self.assertIn("graphics-check", result.stdout)
        self.assertNotIn("  update ", result.stdout)
        result = self.run_cli("manage", "test-reap", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("usage: renorm manage test-reap", result.stdout)
        result = self.run_cli("manage", "update")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Unknown management command: update", result.stderr)
        result = self.run_cli("update")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Unknown command or project folder: update", result.stderr)
        result = self.run_cli("manage", "install", "--package", "typst", "--dry-run")
        self.assertEqual(result.returncode, 1)
        self.assertIn("requires an existing RenormTerm configuration", result.stderr)
        if sys.platform == "darwin":
            result = self.run_cli("manage", "graphics-check", "--help")
            self.assertEqual(result.returncode, 0)
            self.assertIn("usage: renorm manage graphics-check", result.stdout)

    def test_daily_command_help_and_dotted_paths(self):
        for command in ("projects", "browse"):
            result = self.run_cli(command, "--help")
            self.assertEqual(result.returncode, 0)
            self.assertIn(f"usage: renorm {command}", result.stdout)
        with tempfile.TemporaryDirectory(prefix="rt-path-", dir="/tmp") as directory:
            result = self.run_cli("./projects", cwd=directory)
        self.assertEqual(result.returncode, 1)
        self.assertIn("terminal is required", result.stderr)
        self.assertNotIn("Unknown command", result.stderr)

    def test_legacy_commands_forward_with_a_transition_hint(self):
        result = self.run_cli("install", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("usage: renorm manage install", result.stdout)
        self.assertIn("--package", result.stdout)
        self.assertIn("transitional", result.stderr)
        result = self.run_cli("deps", "--json", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("transitional", result.stderr)
        result = self.run_cli("manage", "bogus")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Unknown management command", result.stderr)

    def test_retired_la_command_uses_normal_project_path_dispatch(self):
        with tempfile.TemporaryDirectory(prefix="rt-path-", dir="/tmp") as directory:
            result = self.run_cli("la", cwd=directory)
            self.assertEqual(result.returncode, 1)
            self.assertIn("Unknown command or project folder: la", result.stderr)
            result = self.run_cli("la", "--help", cwd=directory)
            self.assertEqual(result.returncode, 1)
            self.assertIn("Expected one project folder", result.stderr)
            self.assertEqual(result.stdout, "")


class TermpdfLaunchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("renorm_entry", str(ROOT / "bin/renorm_app.py"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        cls.app = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.app)

    def test_owned_cache_directory_is_tightened_without_touching_contents(self):
        with tempfile.TemporaryDirectory(prefix="rt-cache-", dir="/tmp") as directory:
            path = Path(directory) / "zellij"
            path.mkdir()
            (path / "permissions.kdl").write_text("")
            path.chmod(0o775)
            self.app.private_directory(path, "Unsafe plugin permission directory")
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            self.assertTrue((path / "permissions.kdl").is_file())

    def test_unsafe_writable_permission_file_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="rt-perm-", dir="/tmp") as directory:
            path = Path(directory) / "permissions.kdl"
            path.write_text("granted")
            path.chmod(0o666)
            with self.assertRaisesRegex(RuntimeError, "Unsafe plugin permission file"):
                self.app.private_permission_file(path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o666)

    def test_readable_permission_file_is_tightened_before_use(self):
        with tempfile.TemporaryDirectory(prefix="rt-perm-", dir="/tmp") as directory:
            path = Path(directory) / "permissions.kdl"
            path.write_text("granted")
            path.chmod(0o644)
            self.app.private_permission_file(path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_symlinked_or_foreign_permission_file_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="rt-perm-", dir="/tmp") as directory:
            target = Path(directory) / "target"
            target.write_text("granted")
            link = Path(directory) / "permissions.kdl"
            link.symlink_to(target)
            with self.assertRaisesRegex(RuntimeError, "Unsafe plugin permission file"):
                self.app.private_permission_file(link)
            with patch.object(self.app.os, "getuid", return_value=os.getuid() + 1):
                with self.assertRaisesRegex(RuntimeError, "Unsafe plugin permission file"):
                    self.app.private_permission_file(target)

    def test_foreign_or_symlinked_cache_directory_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="rt-cache-", dir="/tmp") as directory:
            target = Path(directory) / "target"
            target.mkdir()
            link = Path(directory) / "zellij"
            link.symlink_to(target)
            with self.assertRaisesRegex(RuntimeError, "Unsafe plugin permission directory"):
                self.app.private_directory(link, "Unsafe plugin permission directory")

    def fake(self, directory, body):
        path = Path(directory) / "termpdf"
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
        return path

    def test_control_socket_failure_retries_without_the_flag(self):
        with tempfile.TemporaryDirectory(prefix="rt-termpdf-", dir="/tmp") as directory:
            record = Path(directory) / "args"
            binary = self.fake(directory,
                               f'echo "$@" >> {record}\n'
                               'if [ "$2" = "--control-socket" ]; then\n'
                               '  echo "control socket unavailable" >&2\n'
                               '  exit 1\n'
                               'fi\n'
                               'exit 0\n')
            code = self.app.run_termpdf(
                [str(binary), "--force-kitty", "--control-socket", "/tmp/missing.sock",
                 "--watch", "doc.pdf"], "/tmp/missing.sock")
            self.assertEqual(code, 0)
            calls = record.read_text().splitlines()
            self.assertEqual(len(calls), 2)
            self.assertIn("--control-socket", calls[0])
            self.assertNotIn("--control-socket", calls[1])

    def test_normal_exit_and_unrelated_failure_do_not_reopen(self):
        for detail, expected in (("", 0), ("failed to read PDF", 1)):
            with self.subTest(detail=detail), \
                    tempfile.TemporaryDirectory(prefix="rt-termpdf-", dir="/tmp") as directory:
                record = Path(directory) / "args"
                binary = self.fake(directory,
                                   f'echo "$@" >> {record}\n'
                                   + (f'echo "{detail}" >&2\n' if detail else "")
                                   + f"exit {expected}\n")
                with patch("sys.stderr", new=StringIO()):
                    code = self.app.run_termpdf(
                        [str(binary), "--force-kitty", "--control-socket", "/tmp/missing.sock",
                         "--watch", "doc.pdf"], "/tmp/missing.sock")
                self.assertEqual(code, expected)
                self.assertEqual(len(record.read_text().splitlines()), 1)


class TerminalTitleTests(unittest.TestCase):
    def test_workspace_title_uses_the_project_folder_name(self):
        self.assertEqual(renorm_title.workspace("/tmp/example/project-a/"),
                         "project-a | Workspace")
        self.assertEqual(renorm_title.workspace("/"), "/ | Workspace")

    def test_title_filter_rewrites_only_the_session_title(self):
        title = TitleFilter("renormterm-abc123", "project-a | Workspace")
        output = (b"prefix\x1b]0;renormterm-abc123 | Workspace\x07"
                  b"\x1b]8;;https://example.invalid\x07link\x1b]8;;\x07")
        self.assertEqual(title.feed(output),
                         (b"prefix\x1b]2;project-a | Workspace\x07"
                          b"\x1b]8;;https://example.invalid\x07link\x1b]8;;\x07"))

    def test_title_filter_buffers_split_sequences(self):
        title = TitleFilter("renormterm-abc123", "project-a | Workspace")
        self.assertEqual(title.feed(b"\x1b]0;renormterm-abc123 | Work"), b"")
        self.assertEqual(title.feed(b"space\x07"),
                         b"\x1b]2;project-a | Workspace\x07")

    def test_manager_sets_its_terminal_title(self):
        import renorm_manager
        app = SimpleNamespace()
        with patch("renorm_manager_ui.ManagerUI") as ui, \
                patch("renorm_manager.renorm_title.set_title") as set_title:
            ui.return_value.run.return_value = 0
            self.assertEqual(renorm_manager.run_ui(app), 0)
        set_title.assert_called_once_with("RenormTerm | Manager")

    def test_title_helper_writes_only_to_a_terminal(self):
        class Tty(StringIO):
            def isatty(self):
                return True

        stream = Tty()
        self.assertTrue(renorm_title.set_title("RenormTerm | Projects", stream))
        self.assertEqual(stream.getvalue(), "\x1b]2;RenormTerm | Projects\x07")
        self.assertFalse(renorm_title.set_title("RenormTerm | Projects", StringIO()))


class ProjectTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="rt-unit-", dir="/tmp")
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        app = SimpleNamespace(ROOT=ROOT, STATE=self.base / "state", CACHE=self.base / "cache",
                              zellij_env=lambda _: {"ZELLIJ_SOCKET_DIR": str(self.base / "runtime")},
                              tool_command=lambda name: name, SHELL_BASELINE="RENORM_SHELL_BASELINE",
                              shell_baseline=lambda: "{}",
                              terminal_env=lambda: {"PATH": os.environ.get("PATH", "")})
        self.manager = Manager(app)
        self.manager.zellij_sessions = lambda: {}
        self.project = self.base / "project"
        self.project.mkdir()

    def test_live_waits_for_a_draining_backend_scope(self):
        self.manager.socket = self.base / "absent-tmux"
        with patch.object(self.manager, "scope", side_effect=[{123}, {123}, set()]), \
                patch("renorm_manage.time.sleep") as sleep:
            self.assertEqual(self.manager.live(), {})
        self.assertEqual(sleep.call_count, 2)

    def test_live_does_not_retry_an_unverifiable_scope(self):
        self.manager.socket = self.base / "absent-tmux"
        with patch.object(self.manager, "scope", return_value=None), \
                patch("renorm_manage.time.sleep") as sleep:
            self.assertIsNone(self.manager.live())
        sleep.assert_not_called()

    def test_live_fails_closed_when_the_backend_never_drains(self):
        self.manager.socket = self.base / "absent-tmux"
        with patch.object(self.manager, "scope", return_value={123}), \
                patch("renorm_manage.time.sleep"), \
                patch("renorm_manage.time.monotonic", side_effect=[0, 0, 3]):
            self.assertIsNone(self.manager.live())

    def test_live_does_not_treat_other_server_errors_as_draining(self):
        self.manager.socket = self.base / "tmux"
        self.manager.socket.write_text("")
        result = SimpleNamespace(returncode=1, stdout="", stderr="lost server")
        with patch.object(self.manager, "tmux", return_value=result), \
                patch.object(self.manager, "scope", return_value={123}), \
                patch("renorm_manage.time.sleep") as sleep:
            self.assertIsNone(self.manager.live())
        sleep.assert_not_called()

    def test_preview_shortcuts_route_to_the_pane_or_its_editor(self):
        parent = {"id": 4, "tab_id": 2, "terminal_command": "renorm _edit"}
        preview = {"id": 8, "tab_id": 2, "terminal_command": "renorm _view pdf sample.pdf"}
        other = {"id": 1, "tab_id": 1, "terminal_command": "renorm _edit"}
        with patch.dict(os.environ, {"ZELLIJ_ORIGIN_PANE_ID": "terminal_8"}), \
                patch.object(self.manager, "identify_client", return_value="client"), \
                patch.object(self.manager, "panes", return_value=[other, preview, parent]), \
                patch.object(self.manager, "zellij", return_value=SimpleNamespace(returncode=0)) as zellij, \
                patch.object(self.manager, "editor", return_value="1") as editor, \
                patch.object(self.manager, "send_client") as send:
            for shortcut in ("preview_pdf", "preview_markdown", "preview_live"):
                self.manager.menu("shortcut:" + shortcut, origin="project")
                expression = editor.call_args.args[1]
                self.assertIn(shortcut, expression)
                self.assertIn("source_pane", expression)
                self.assertIn("terminal_8", expression)
                self.assertNotIn("terminal_4", expression)
            self.manager.menu("shortcut:compile", origin="project")
            expression = editor.call_args.args[1]
            self.assertIn("compile", expression)
            self.assertIn("source_pane", expression)
            self.assertIn("terminal_8", expression)
            self.assertIn("terminal_4", expression)
            self.assertEqual(editor.call_count, 4)
            zellij.assert_not_called()

            editor.reset_mock()
            for shortcut in ("next", "previous"):
                self.manager.menu("shortcut:" + shortcut, origin="project")
            editor.assert_not_called()

            self.manager.menu("shortcut:tree", origin="project")
            zellij.assert_not_called()
            for value in ("tree", "terminal_4", "terminal_8"):
                self.assertIn(value, editor.call_args.args[1])
            self.manager.menu("shortcut:preview_settings", origin="project")
            settings_expression = editor.call_args.args[1]
            self.assertIn("preview_settings", settings_expression)
            self.assertIn("pane", settings_expression)
            self.assertIn("terminal_4", settings_expression)
            self.assertNotIn("source_pane", settings_expression)
            self.manager.menu("shortcut:left", origin="project")
            send.assert_called_once_with("client", "left")
            self.manager.menu("shortcut:close_object", origin="project")
            self.assertEqual([call.args[-1] for call in zellij.call_args_list], ["27", "113"])

    def test_scope_exit_during_cgroup_read_is_verified(self):
        missing = self.base / "collected"
        with patch.object(self.manager, "scope_info", side_effect=[(missing, "old"), (None, None)]):
            self.assertEqual(self.manager.scope_snapshot("workspace", expected="old"), (None, None, set()))

    def test_scope_replacement_never_signals_new_instance(self):
        with patch.object(self.manager, "scope_info", return_value=(self.base, "new")), \
                patch.object(self.manager, "systemctl") as systemctl:
            with self.assertRaisesRegex(process_state.RiskChanged, "scope changed"):
                self.manager.stop_scope("workspace", expected="old")
            systemctl.assert_not_called()

    def test_scope_permission_errors_are_unknown(self):
        with patch.object(self.manager, "scope_info", side_effect=PermissionError):
            self.assertIsNone(self.manager.scope("workspace"))

    def test_missing_systemctl_uses_process_evidence(self):
        def missing(name):
            raise RuntimeError(f"{name} execution entry is missing")
        self.manager.app.tool_command = missing
        with patch.object(self.manager, "scope_processes", return_value={123}):
            self.assertEqual(self.manager.scope("backend"), {123})
        with patch.object(self.manager, "scope_processes", return_value=set()):
            self.assertEqual(self.manager.scope("backend"), set())
        with patch.object(self.manager, "scope_processes", side_effect=OSError):
            self.assertIsNone(self.manager.scope("backend"))

    def test_scope_uses_process_evidence_when_strict_tool_is_unvalidated(self):
        with patch.object(self.manager, "scope_snapshot",
                          side_effect=RuntimeError("compatibility not checked")), \
                patch.object(self.manager, "scope_processes", return_value={123}):
            self.assertEqual(self.manager.scope("workspace", "project"), {123})
        with patch.object(self.manager, "scope_snapshot",
                          side_effect=RuntimeError("compatibility not checked")), \
                patch.object(self.manager, "scope_processes", return_value=None):
            self.assertIsNone(self.manager.scope("workspace", "project"))

    def test_scope_processes_distinguishes_disappearing_and_unreadable(self):
        import renorm_linux
        unit = self.manager.unit("backend")

        class Entry:
            def __init__(self, name, read):
                self.name = name
                self.read = read

            def __truediv__(self, _other):
                return self

            def read_text(self):
                return self.read()

        class Proc:
            def __init__(self, entries):
                self.entries = entries

            def iterdir(self):
                return iter(self.entries)

        def failing(error):
            def read():
                raise error
            return read

        def run(entries):
            with patch.object(renorm_linux, "Path",
                              side_effect=lambda value: Proc(entries)
                              if value == "/proc" else Path(value)):
                return self.manager.scope_processes("backend")

        self.assertEqual(run([Entry("10", lambda: f"0::/user.slice/{unit}\n")]), {10})
        self.assertEqual(run([Entry("11", lambda: f"0::/user.slice/{unit}/child.scope\n")]), {11})
        self.assertEqual(run([Entry("10", failing(FileNotFoundError))]), set())
        self.assertEqual(run([Entry("10", failing(ProcessLookupError))]), set())
        self.assertIsNone(run([Entry("10", failing(PermissionError))]))

    def test_git_subdirectories_are_separate_projects(self):
        subprocess.run(["git", "init", "-q", self.project], check=True)
        nested = self.project / "sub directory"
        nested.mkdir()
        root = self.manager.project_for(self.project, opening=True)
        child = self.manager.project_for(nested, opening=True)
        self.assertNotEqual(child, root)
        nested.rmdir()
        self.assertEqual(self.manager.project_for(nested), child)

    def test_file_layout_prunes_terminal_refs_and_keeps_files(self):
        terminal = "a" * 32
        layout = {"version": 3, "files": ["/kept.txt"], "tabs": [
            ["row", [["leaf", {"file": "/kept.txt"}],
                     ["leaf", {"id": terminal}],
                     ["leaf", {"native": "native-1"}]]]],
            "tab_order": [{"file": "/kept.txt"}, {"id": terminal}, {"native": "native-1"}]}
        cleaned = self.manager.file_layout(layout, {terminal})
        encoded = json.dumps(cleaned)
        self.assertEqual(cleaned["version"], 4)
        self.assertIn("/kept.txt", encoded)
        self.assertNotIn(terminal, encoded)
        self.assertNotIn("native-1", encoded)

    def test_new_terminal_uses_the_explicit_interpreter_and_shell(self):
        name = self.manager.project_for(self.project, opening=True)
        created = {}

        def tmux(*args, start=False):
            created["args"] = args
            created["id"] = args[args.index("-s") + 1]
            return SimpleNamespace(returncode=0, stderr="")

        def live():
            if "id" not in created:
                return {}
            return {created["id"]: (False, False, 123, "/dev/tty", False)}

        with patch.object(self.manager, "tmux_available", return_value=True), \
                patch.object(self.manager, "live", side_effect=live), \
                patch.object(self.manager, "client_records", return_value={}), \
                patch.object(self.manager, "tmux", side_effect=tmux), \
                patch.object(self.manager, "tidy_backend"):
            identifier = self.manager.new_terminal(name, "/explicit/venv", "/bin/zsh")
        args = created["args"]
        self.assertEqual(identifier, created["id"])
        self.assertEqual(args[args.index("_terminal_shell") + 3], "/explicit/venv")
        self.assertEqual(args[args.index("_terminal_shell") + 4], "/bin/zsh")

    def test_persistent_close_always_confirms(self):
        name = self.manager.project_for(self.project, opening=True)
        identifier = "b" * 32
        target = {"terminals": [identifier], "ui": False, "editor": False, "legacy": []}
        with patch.object(self.manager, "target", return_value=target), \
                patch.object(self.manager, "stop_risks", return_value={f"persistent terminal {identifier}"}), \
                patch.object(self.manager, "live", return_value={}), \
                patch.object(self.manager, "pick", return_value="cancel") as pick, \
                patch.object(self.manager, "dispatch_commit") as dispatch:
            self.manager.prepare("terminal", identifier)
        pick.assert_called_once()
        dispatch.assert_not_called()

    def test_close_does_not_prompt_for_native_terminals(self):
        name = self.manager.project_for(self.project, opening=True)
        target = {"terminals": [], "ui": True, "editor": True, "legacy": [], "instance": "1"}
        with patch.object(self.manager, "client_count", return_value=1), \
                patch.object(self.manager, "client_records", return_value={}), \
                patch.object(self.manager, "target", return_value=target), \
                patch.object(self.manager, "editor", side_effect=lambda _, expr: "[]" if "modified" in expr else "1"), \
                patch.object(self.manager, "leave_client") as leave, \
                patch.object(self.manager, "dispatch_commit") as dispatch, \
                patch.object(self.manager, "pick") as pick:
            self.manager.prepare("close", name, token="c" * 32)
        pick.assert_not_called()
        leave.assert_called_once()
        dispatch.assert_not_called()

    def test_history_reads_the_live_tmux_capture_only(self):
        with patch.object(self.manager, "capture", return_value="line one\nline two\n\n\n"):
            self.assertEqual(self.manager.history("a" * 32), "line one\nline two\n")

    def activity_app(self, **host):
        values = {"DARWIN": False, "MANAGED": False}
        values.update(host)
        runtime = self.base / "activity-run"
        runtime.mkdir(mode=0o700, exist_ok=True)
        return SimpleNamespace(
            STATE=self.manager.store.parent, CACHE=self.base / "cache",
            HOME=self.base / "home", RUNTIME=runtime, ROOT=ROOT, APP="renormterm",
            host=SimpleNamespace(**values))

    @staticmethod
    def activity_sockets(app):
        return Path(app.RUNTIME) / "renormterm"

    def zellij_socket(self, app, name, directory=None):
        sockets = self.activity_sockets(app)
        sockets.mkdir(mode=0o700, exist_ok=True)
        root = directory or sockets / "contract_version_1"
        root.mkdir(mode=0o700, exist_ok=True)
        path = root / name
        if path.exists() or path.is_symlink():
            path.unlink()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.listen(8)
        self.addCleanup(listener.close)
        serve_zellij(self, path, name)
        return path

    def sleep_child(self):
        child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(60)"])
        def stop():
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
        self.addCleanup(stop)
        return child

    def test_resource_inspection_does_not_rewrite_or_treat_stale_records_as_live(self):
        import renorm_maintenance as maintenance
        name = "renormterm-" + hashlib.sha256(os.fsencode(self.project)).hexdigest()[:12]
        identifier = "f" * 32
        self.manager.private(self.manager.store)
        self.manager.write_json(self.manager.index, {
            "version": 3, "workspaces": {name: {"path": str(self.project)}},
            "terminals": {identifier: {"workspace": name, "name": "term", "created": 1}},
        })
        layout = self.manager.path(name) / "layout.json"
        self.manager.private(layout.parent)
        self.manager.write_json(layout, {"version": 3, "tabs": [["leaf", {"id": identifier}]], "files": []})
        index_before, layout_before = self.manager.index.read_bytes(), layout.read_bytes()
        app = self.activity_app()
        report = maintenance.activity(app)
        blockers = maintenance._uninstall_blockers(app)
        self.assertEqual(report["terminals"], [])
        self.assertEqual(report["sessions"], [])
        self.assertEqual(report["status"], "inactive")
        self.assertFalse(report["unknown"], report)
        self.assertEqual(blockers, [])
        self.assertEqual(self.manager.index.read_bytes(), index_before)
        self.assertEqual(layout.read_bytes(), layout_before)

    def test_legacy_project_index_inspection_reports_unknown_without_rewriting(self):
        import renorm_maintenance as maintenance
        identifier = "e" * 32
        self.manager.private(self.manager.store)
        self.manager.write_json(self.manager.index, {
            "version": 2, "workspaces": {}, "terminals": {},
        })
        before = self.manager.index.read_bytes()
        app = self.activity_app()
        report = maintenance.activity(app)
        blockers = maintenance._uninstall_blockers(app)
        self.assertTrue(report["unknown"])
        self.assertTrue(blockers, blockers)
        self.assertIn("unverified process state", blockers[0])
        self.assertIn(str(self.manager.index), blockers[0])
        self.assertEqual(self.manager.index.read_bytes(), before)

    def test_deployment_gate_passes_empty_or_stale_installations(self):
        import renorm_maintenance as maintenance
        import renorm_managed
        self.manager.private(self.manager.store)
        name = "renormterm-" + hashlib.sha256(os.fsencode(self.project)).hexdigest()[:12]
        identifier = "e" * 32
        self.manager.write_json(self.manager.index, {
            "version": 3, "workspaces": {name: {"path": str(self.project)}},
            "terminals": {identifier: {"workspace": name, "name": "term",
                                       "default_name": "term", "name_auto": True,
                                       "created": 1}},
        })
        app = self.activity_app()
        sockets = self.activity_sockets(app)
        sockets.mkdir(mode=0o700, exist_ok=True)
        stale = sockets / "stale-session"
        stale_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale_listener.bind(str(stale))
        stale_listener.close()
        before = self.manager.index.read_bytes()
        report = maintenance.activity(app)
        renorm_managed.check_inactive(app, maintenance)
        self.assertEqual(report["sessions"], [])
        self.assertEqual(report["terminals"], [])
        self.assertEqual(report["status"], "inactive")
        self.assertFalse(report["unknown"], report)
        self.assertEqual(self.manager.index.read_bytes(), before)

    def test_live_zellij_socket_blocks_with_an_opaque_session_id(self):
        import renorm_maintenance as maintenance
        self.manager.private(self.manager.store)
        self.manager.write_json(self.manager.index, {"version": 3, "workspaces": {}, "terminals": {}})
        app = self.activity_app()
        self.zellij_socket(app, "0123456789ab")
        report = maintenance.activity(app)
        blockers = maintenance._uninstall_blockers(app)
        self.assertEqual(report["sessions"], ["0123456789ab"])
        self.assertFalse(report["unknown"], report)
        self.assertTrue(blockers, blockers)
        self.assertIn("0123456789ab", blockers[0])

    def test_live_tmux_backend_without_records_blocks(self):
        import renorm_maintenance as maintenance
        import renorm_managed
        self.manager.private(self.manager.store)
        self.manager.write_json(self.manager.index, {"version": 3, "workspaces": {}, "terminals": {}})
        app = self.activity_app()
        sockets = self.activity_sockets(app)
        sockets.mkdir(mode=0o700, exist_ok=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(sockets / "tmux"))
        listener.listen(8)
        self.addCleanup(listener.close)
        report = maintenance.activity(app)
        blockers = maintenance._uninstall_blockers(app)
        self.assertEqual(report["sessions"], [])
        self.assertEqual(report["terminals"], ["private backend"])
        self.assertFalse(report["unknown"], report)
        self.assertTrue(blockers, blockers)
        self.assertIn("private backend", blockers[0])
        with self.assertRaisesRegex(RuntimeError, "private backend"):
            renorm_managed.check_inactive(app, maintenance)

    def test_closed_workspace_operation_and_preview_resource_do_not_block(self):
        import renorm_maintenance as maintenance
        name = "renormterm-" + hashlib.sha256(os.fsencode(self.project)).hexdigest()[:12]
        self.manager.private(self.manager.store)
        self.manager.write_json(self.manager.index, {
            "version": 3,
            "workspaces": {name: {"path": str(self.project), "operation": "close"}},
            "terminals": {},
        })
        index_before = self.manager.index.read_bytes()
        app = self.activity_app()
        child = self.sleep_child()
        preview = Path(app.CACHE) / "preview" / str(child.pid)
        preview.mkdir(parents=True, exist_ok=True)
        report = maintenance.activity(app)
        blockers = maintenance._uninstall_blockers(app)
        self.assertEqual(report["status"], "inactive", report)
        self.assertFalse(report["unknown"], report)
        self.assertEqual(blockers, [])
        self.assertEqual(self.manager.index.read_bytes(), index_before)
        child.terminate()
        child.wait(timeout=5)
        self.assertEqual(maintenance._uninstall_blockers(app), [])

    def test_confirmed_activity_survives_an_unrelated_probe_failure(self):
        import renorm_maintenance as maintenance
        self.manager.private(self.manager.store)
        self.manager.write_json(self.manager.index, {"version": 3, "workspaces": {}, "terminals": {}})
        app = self.activity_app()
        sockets = self.activity_sockets(app)
        self.zellij_socket(app, "abcdef123456", sockets / "contract_version_1")
        unsafe = sockets / "contract_version_2"
        unsafe.symlink_to(self.base / "outside")
        report = maintenance.activity(app)
        blockers = maintenance._uninstall_blockers(app)
        self.assertEqual(report["sessions"], ["abcdef123456"])
        self.assertTrue(report["unknown"])
        self.assertTrue(any(str(unsafe) in item for item in report["evidence"]))
        self.assertTrue(blockers, blockers)
        self.assertIn("abcdef123456", blockers[0])
        self.assertIn("unverified process state", blockers[0])

    def test_unreadable_client_state_blocks_as_unknown(self):
        import renorm_maintenance as maintenance
        self.manager.private(self.manager.store)
        self.manager.write_json(self.manager.index, {"version": 3, "workspaces": {}, "terminals": {}})
        outside = self.base / "outside-clients"
        outside.mkdir()
        app = self.activity_app()
        sockets = self.activity_sockets(app)
        sockets.mkdir(mode=0o700, exist_ok=True)
        clients = sockets / "clients"
        clients.symlink_to(outside)
        report = maintenance.activity(app)
        blockers = maintenance._uninstall_blockers(app)
        self.assertTrue(report["unknown"])
        self.assertTrue(any(str(clients) in item for item in report["evidence"]))
        self.assertTrue(blockers, blockers)
        self.assertIn("unverified process state", blockers[0])
        self.assertIn(str(clients), blockers[0])

    def test_unreadable_owned_evidence_is_unknown_without_hiding_activity(self):
        import renorm_maintenance as maintenance
        self.manager.private(self.manager.store)
        self.manager.write_json(self.manager.index, {"version": 3, "workspaces": {}, "terminals": {}})
        app = self.activity_app()
        self.zellij_socket(app, "abcdef123456")
        record = self.activity_sockets(app) / "clients" / ("9" * 32) / "client.json"
        record.parent.mkdir(mode=0o700, parents=True)
        record.write_text("{broken")
        report = maintenance.activity(app)
        blockers = maintenance._uninstall_blockers(app)
        self.assertEqual(report["status"], "active", report)
        self.assertEqual(report["sessions"], ["abcdef123456"])
        self.assertTrue(report["unknown"])
        self.assertTrue(any(str(record) in item for item in report["evidence"]))
        self.assertTrue(blockers, blockers)
        self.assertIn("abcdef123456", blockers[0])
        self.assertIn("unverified process state", blockers[0])
        self.assertIn(str(record), blockers[0])

    def test_scope_activity_includes_descendants_and_orphan_scopes(self):
        import renorm_linux
        proc = self.base / "proc"
        workspace = "renormterm-abc123def456"
        terminal = "a" * 32
        tag = self.manager.tag
        root = f"/user.slice/renorm-{tag}-"
        entries = {
            "10": f"0::/{root}workspace-{workspace}.scope/child.scope",
            "11": f"0::/{root}terminal-{terminal}.scope",
            "12": f"0::/{root}backend.scope",
            "13": "0::/user.slice/unrelated.scope",
            "14": f"0::/user.slice/other-renorm-{tag}-terminal-unrelated.scope",
        }
        for pid, cgroup in entries.items():
            (proc / pid).mkdir(parents=True)
            (proc / pid / "cgroup").write_text(cgroup + "\n")
        with patch("renorm_linux.Path", lambda value: proc if value == "/proc" else Path(value)):
            workspaces, terminals, backend, unknown = renorm_linux.activity_scopes(tag)
        self.assertEqual(workspaces, {workspace})
        self.assertEqual(terminals, {terminal})
        self.assertTrue(backend)
        self.assertFalse(unknown)

    def test_scope_activity_ignores_unreadable_unrelated_processes(self):
        import renorm_linux
        proc = self.base / "proc"
        (proc / "20").mkdir(parents=True)
        (proc / "20" / "cgroup").mkdir()
        with patch("renorm_linux.Path", lambda value: proc if value == "/proc" else Path(value)), \
                patch("renorm_linux.os.getuid", return_value=os.getuid() + 1):
            self.assertEqual(renorm_linux.activity_scopes(self.manager.tag), (set(), set(), False, False))
        with patch("renorm_linux.Path", lambda value: proc if value == "/proc" else Path(value)):
            self.assertTrue(renorm_linux.activity_scopes(self.manager.tag)[3])

    def test_macos_owner_evidence_blocks_survives_staleness_and_reports_pending(self):
        import renorm_maintenance as maintenance

        def fixture(record):
            runtime = self.base / "owner-run"
            runtime.mkdir(mode=0o700, exist_ok=True)
            sockets = runtime / "renormterm"
            sockets.mkdir(mode=0o700, exist_ok=True)
            owner = sockets / "tmux-owner.json"
            owner.write_text(json.dumps(record))
            self.manager.private(self.manager.store)
            self.manager.write_json(self.manager.index, {"version": 3, "workspaces": {}, "terminals": {}})
            app = SimpleNamespace(STATE=self.manager.store.parent, CACHE=self.base / "cache",
                                  HOME=self.base / "home", RUNTIME=runtime, ROOT=ROOT,
                                  APP="renormterm", host=SimpleNamespace(MANAGED=False, DARWIN=True))
            before = (self.manager.index.read_bytes(), owner.read_bytes())
            with patch("renorm_process.boot_id",
                       return_value="11111111-1111-4111-8111-111111111111"):
                report = maintenance.activity(app)
                blockers = maintenance._uninstall_blockers(app)
            self.assertEqual((self.manager.index.read_bytes(), owner.read_bytes()), before)
            return report, blockers

        process = process_state.process(os.getpid())
        if sys.platform == "darwin":
            parsed = time.strptime(" ".join(process.start.split()),
                                   "%a %b %d %H:%M:%S %Y")
            other_start = time.strftime(
                "%a %b %d %H:%M:%S %Y", time.localtime(time.mktime(parsed) - 86400))
        else:
            other_start = str(int(process.start) + 1)
        boot = "11111111-1111-4111-8111-111111111111"
        other_boot = "22222222-2222-4222-8222-222222222222"
        report, blockers = fixture({"boot": boot, "pid": os.getpid(),
                                    "start": process.start})
        self.assertIn("private backend", report["terminals"])
        self.assertFalse(report["unknown"], report)
        self.assertTrue(blockers, blockers)

        report, blockers = fixture({"boot": other_boot, "pid": os.getpid(),
                                    "start": process.start})
        self.assertEqual(report["terminals"], [])
        self.assertFalse(report["unknown"], report)
        self.assertEqual(blockers, [])

        report, blockers = fixture({"boot": "different", "pid": os.getpid(),
                                    "start": process.start})
        self.assertEqual(report["terminals"], [])
        self.assertTrue(report["unknown"], report)
        self.assertTrue(blockers, blockers)
        self.assertIn("private tmux owner record is invalid", blockers[0])

        report, blockers = fixture({"boot": boot, "pid": os.getpid(),
                                    "start": other_start})
        self.assertEqual(report["terminals"], [])
        self.assertFalse(report["unknown"], report)
        self.assertEqual(blockers, [])

        report, blockers = fixture({"boot": boot, "pid": os.getpid(),
                                    "start": "reused"})
        self.assertEqual(report["terminals"], [])
        self.assertTrue(report["unknown"], report)
        self.assertTrue(blockers, blockers)
        self.assertIn("private tmux owner record is invalid", blockers[0])

        report, blockers = fixture({"boot": boot, "pending": True})
        self.assertTrue(report["unknown"])
        self.assertTrue(blockers, blockers)
        self.assertIn("unverified process state", blockers[0])

    def test_darwin_stop_revalidates_its_target_under_the_index_lock(self):
        from contextlib import contextmanager
        from renorm_macos import DarwinManager
        manager = DarwinManager(self.manager.app)
        target = {"editor": False, "panes": [], "instance": None, "terminals": ["a" * 32],
                  "legacy": [], "clients": []}
        changed = dict(target, terminals=[*target["terminals"], "b" * 32])

        @contextmanager
        def locked():
            yield {}

        manager.locked = locked
        with patch.object(manager, "target", side_effect=[target, changed]), \
                patch.object(manager, "editor") as editor, \
                patch.object(manager, "end_terminal") as end:
            with self.assertRaisesRegex(RuntimeError, "project changed"):
                manager.commit({"operation": "stop", "name": "project", "target": target,
                                "modified": None, "discard": False, "token": None})
        editor.assert_not_called()
        end.assert_not_called()


class GithubTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="rt-github-", dir="/tmp")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.journal = self.root / "publish.json"
        self.spec = dict(root=str(self.root / "nested"), name="nested", visibility="private",
                         branch="topic/one", commit="a" * 40, account="example", protocol="ssh")
        self.remote = dict(id=42, full_name="example/nested", visibility="private")
        self.addCleanup(patch.stopall)
        patch.object(github, "journal_path", return_value=self.journal).start()
        patch.object(github, "current", return_value=self.spec).start()
        self.git = patch.object(github, "git", return_value="").start()

    def approved(self):
        return github.base64.urlsafe_b64encode(github.json.dumps(self.spec).encode()).decode()

    def test_publish_confirms_commit_and_recovers_from_push_failure(self):
        failure = SimpleNamespace(returncode=1)
        success = SimpleNamespace(returncode=0)
        with patch.object(github, "lookup", side_effect=[None, self.remote, self.remote]), \
                patch.object(github, "command", side_effect=[success, failure, success]) as run:
            with self.assertRaisesRegex(RuntimeError, "Push failed"):
                github.publish(self.approved())
            self.assertEqual(github.read_journal(self.journal)["id"], 42)
            github.publish(self.approved())
            self.assertEqual(run.call_args_list[0].args[0],
                             ["gh", "repo", "create", "example/nested", "--private"])
            self.assertEqual(run.call_count, 3)
            for call in run.call_args_list[1:]:
                args = call.args[0]
                self.assertEqual(args[-1], self.spec["commit"] + ":refs/heads/topic/one")
                self.assertNotIn("--force", args)
            self.git.assert_any_call("branch", "--set-upstream-to=origin/topic/one", "topic/one")
            self.assertIsNone(github.read_journal(self.journal))

    def test_publish_rejects_collision_and_changed_account(self):
        with patch.object(github, "lookup", return_value=self.remote), patch.object(github, "command") as create:
            with self.assertRaisesRegex(RuntimeError, "already exists"):
                github.publish(self.approved())
            create.assert_not_called()
        approved = self.approved()
        self.spec["account"] = "changed"
        with self.assertRaisesRegex(RuntimeError, "account, worktree or branch changed"):
            github.publish(approved)

    def test_https_publish_scopes_gh_helper_to_the_push(self):
        self.spec["protocol"] = "https"
        success = SimpleNamespace(returncode=0)
        with patch.object(github, "lookup", side_effect=[None, self.remote, self.remote]), \
                patch.object(github, "command", return_value=success) as run, \
                patch.object(github, "GH", "/bin/gh"):
            github.publish(self.approved())
        push = run.call_args_list[-1].args[0]
        self.assertIn("credential.https://github.com.helper=", push)
        self.assertIn("credential.https://github.com.helper=!/bin/gh auth git-credential", push)
        self.assertFalse([call for call in self.git.call_args_list
                          if call.args and call.args[0] == "config"])

    def test_review_names_the_transport(self):
        output = StringIO()
        with redirect_stdout(output):
            github.review("nested", "private", "ssh")
        text = output.getvalue()
        self.assertIn("SSH", text)
        self.assertNotIn("Cancel", text)
        self.assertEqual(len(text.strip().splitlines()), 1, text)

    def test_protocol_menu_offers_both_and_pins_a_pending_publication(self):
        def menu():
            output = StringIO()
            with redirect_stdout(output):
                github.protocols()
            return output.getvalue().splitlines()

        with patch.object(github, "gh", return_value=SimpleNamespace(stdout="ssh\n")):
            self.assertEqual(menu(), ["ssh\tSSH", "https\tHTTPS"])
        with patch.object(github, "gh", return_value=SimpleNamespace(stdout="")):
            self.assertEqual(menu(), ["https\tHTTPS", "ssh\tSSH"])
        with patch.object(github, "read_journal", return_value={"target": self.spec}):
            self.assertEqual(menu(), ["ssh\tSSH"])

    def test_ssh_login_disables_device_code_clipboard_when_supported(self):
        supported = SimpleNamespace(returncode=0, stdout="  --clipboard\n", stderr="")
        login = SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch.object(github, "ssh_session", return_value=True), \
                patch.object(github, "gh_env", return_value={}), \
                patch.object(github, "command", side_effect=[supported, login]) as run, \
                redirect_stdout(StringIO()):
            github.main("login")
        self.assertEqual(run.call_count, 2)
        self.assertIn("--clipboard=false", run.call_args_list[-1].args[0])
        self.assertEqual(run.call_args_list[-1].kwargs["env"]["GH_BROWSER"], "true")

    def test_ssh_login_keeps_older_gh_versions_working(self):
        unsupported = SimpleNamespace(returncode=0, stdout="  --web\n", stderr="")
        login = SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch.object(github, "ssh_session", return_value=True), \
                patch.object(github, "gh_env", return_value={}), \
                patch.object(github, "command", side_effect=[unsupported, login]) as run, \
                redirect_stdout(StringIO()):
            github.main("login")
        self.assertNotIn("--clipboard=false", run.call_args_list[-1].args[0])

    def test_local_login_keeps_the_browser_flow(self):
        login = SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch.object(github, "ssh_session", return_value=False), \
                patch.object(github, "gh_env", return_value={}), \
                patch.object(github, "command", return_value=login) as run, \
                redirect_stdout(StringIO()):
            github.main("login")
        self.assertEqual(run.call_count, 1)
        self.assertNotIn("--clipboard=false", run.call_args_list[0].args[0])
        self.assertNotIn("GH_BROWSER", run.call_args_list[0].kwargs["env"])

    def test_cancel_has_no_side_effects(self):
        github.publish("cancel")
        self.git.assert_not_called()

    def test_ambiguous_create_can_resume_only_the_reviewed_repository(self):
        with patch.object(github, "lookup", return_value=None), \
                patch.object(github, "command", side_effect=subprocess.TimeoutExpired("gh", 30)):
            with self.assertRaises(subprocess.TimeoutExpired):
                github.publish(self.approved())
        self.assertNotIn("id", github.read_journal(self.journal))
        with patch.object(github, "lookup", return_value=self.remote):
            with self.assertRaisesRegex(RuntimeError, "already exists"):
                github.publish(self.approved())


class RemoteResolutionTests(unittest.TestCase):
    def resolve(self, urls):
        def run(argv, **kwargs):
            return SimpleNamespace(returncode=0, stdout="\n".join(urls[argv[-1]]) + "\n")
        output = StringIO()
        with patch.object(github, "git", return_value="\n".join(urls)), \
                patch.object(github, "command", side_effect=run), redirect_stdout(output):
            github.open_url()
        return output.getvalue().strip()

    def test_recognizes_https_and_ssh_forms_without_credentials_or_suffix(self):
        for url in ("https://token@github.com/Owner/Repo.git",
                    "git@github.com:Owner/Repo.git",
                    "ssh://git@github.com/Owner/Repo.git",
                    "ssh://git@ssh.github.com:443/Owner/Repo.git",
                    "https://github.com/Owner/Repo"):
            with self.subTest(url=url):
                self.assertEqual(self.resolve({"origin": [url]}), "https://github.com/Owner/Repo")

    def test_prefers_a_github_origin_and_accepts_one_distinct_target(self):
        self.assertEqual(self.resolve({"origin": ["https://github.com/One/Repo"],
                                       "backup": ["git@github.com:Two/Other.git"]}),
                         "https://github.com/One/Repo")
        self.assertEqual(self.resolve({"a": ["git@github.com:One/Repo.git"],
                                       "b": ["ssh://git@github.com/One/Repo"]}),
                         "https://github.com/One/Repo")

    def test_case_variants_are_one_target_and_keep_the_preferred_spelling(self):
        self.assertEqual(self.resolve({"origin": ["https://github.com/Owner/Repo"],
                                       "backup": ["git@github.com:owner/repo.git"]}),
                         "https://github.com/Owner/Repo")
        self.assertEqual(self.resolve({"a": ["https://github.com/Owner/Repo"],
                                       "b": ["https://github.com/owner/repo"]}),
                         "https://github.com/Owner/Repo")

    def test_malformed_secondary_urls_do_not_hide_a_valid_origin(self):
        self.assertEqual(self.resolve({"origin": ["https://github.com/Owner/Repo"],
                                       "bad": ["https://[::1/Repo"]}),
                         "https://github.com/Owner/Repo")

    def test_suffix_removal_revalidates_the_path(self):
        for url in ("https://github.com/Owner/...git",
                    "https://github.com/Owner/....git"):
            with self.subTest(url=url):
                with self.assertRaisesRegex(RuntimeError, "No GitHub remote"):
                    self.resolve({"origin": [url]})

    def test_reports_missing_and_ambiguous_targets(self):
        for urls, message in (({"origin": ["https://gitlab.com/One/Repo.git"]}, "No GitHub remote"),
                              ({"upstream": ["https://github.com/One/Repo"],
                                "backup": ["https://github.com/Two/Repo"]}, "More than one GitHub remote"),
                              ({"origin": ["https://github.com/One/Repo",
                                           "https://github.com/Two/Repo"]}, "More than one GitHub remote")):
            with self.subTest(urls=urls):
                with self.assertRaisesRegex(RuntimeError, message):
                    self.resolve(urls)


class ConfirmationTests(unittest.TestCase):
    @patch("curses.mousemask")
    @patch("curses.init_pair")
    @patch("curses.color_pair", return_value=0)
    @patch("curses.curs_set")
    def test_only_explicit_selection_executes(self, *_):
        choices = [("confirm", "Continue"), ("cancel", "Cancel")]
        for keys, expected in (
            (["?", "\n"], "cancel"),
            ([curses.KEY_DOWN, "\n"], "confirm"),
            (["\t", curses.KEY_BTAB, "\n"], "cancel"),
            ([curses.KEY_UP, ESCAPE], None),
            (["Y"], "confirm"),
            (["N"], "cancel"),
            ([PASTE_START, "Y", "\n", PASTE_END, "\n"], "cancel"),
            ([curses.KEY_MOUSE, ESCAPE], None),
            ([curses.KEY_MOUSE, "\n"], "confirm"),
        ):
            with self.subTest(keys=keys):
                screen = Mock()
                screen.getmaxyx.return_value = (12, 36)
                screen.get_wch.side_effect = keys
                mouse = (0, 3, 5, 0, curses.BUTTON1_CLICKED)
                with patch("curses.getmouse", return_value=mouse):
                    self.assertEqual(Prompt(screen, "dark").confirm(
                        "Stop project?", choices, "cancel", ("confirm",)), expected)


if __name__ == "__main__":
    unittest.main()
