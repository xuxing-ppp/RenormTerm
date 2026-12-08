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
import renorm_reclaim as reclaim
import renorm_github as github
import renorm_keys
import renorm_title
from renorm_client import TitleFilter


class ShortcutTests(unittest.TestCase):
    def setUp(self):
        self.data = renorm_keys.registry(ROOT)
        self.sequences = [key for seq, _, _, *extra in self.data["actions"]
                          for key in (seq, *(extra[1] if len(extra) > 1 else []))]

    def test_generated_workspace_shortcuts(self):
        data = self.data
        self.assertNotIn("r", data["groups"])
        self.assertEqual(data["groups"]["f"], "Find")
        self.assertEqual(data["groups"]["l"], "Layout")
        self.assertEqual(data["groups"]["b"], "Tabs")
        self.assertEqual(data["groups"]["w"], "Workspace")
        keys = renorm_keys.bindings(data, "renorm", "workspace", "client", f8=True)
        for binding in ('bind "Ctrl r" { SwitchToMode "Pane";',
                        'bind "F8" { SwitchToMode "Pane";',
                        'bind "l" { SwitchToMode "Resize";',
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
        self.assertIn("s  Save Current File", hints["RenameTab"])
        self.assertIn("l/Right  Focus Right", hints["Resize"])
        self.assertEqual(set(hints), set(renorm_keys.MODES.values()))
        self.assertNotIn("Prompt", hints)
        self.assertNotIn("Locked", hints)
        documented = (ROOT / "README.md").read_text().split("<!-- shortcuts:start -->")[1]
        self.assertEqual(documented.split("<!-- shortcuts:end -->")[0].strip(), renorm_keys.readme_table(data))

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
                                 "grep": "f g", "diagnostics": "c d",
                                 "history": "t h", "close_object": "b c",
                                 "close": "w c"}.items():
            self.assertEqual(by_id[action][0], sequence)
        for entry in data["actions"]:
            for alias in (entry[4] if len(entry) > 4 else []):
                self.assertEqual(alias.split()[0], entry[0].split()[0])

    def test_project_control_keys_match_registry(self):
        from renorm_client import PROJECT_KEYS
        by_id = {entry[1]: entry[0] for entry in self.data["actions"]}
        expected = {action.encode(): seq.replace(" ", "").encode()
                    for action, seq in by_id.items()
                    if action in {"folder", "recent", "close"}}
        self.assertEqual(PROJECT_KEYS, expected)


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
                patch.object(self.manager, "frontend", return_value=0) as frontend:
            self.assertEqual(self.manager.projects(), 0)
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
        app = SimpleNamespace(ROOT=ROOT, STATE=self.base / "state", CACHE=self.base / "cache",
                              zellij_env=lambda _: {"ZELLIJ_SOCKET_DIR": str(self.base / "runtime")})
        self.manager = Manager(app)
        self.paths = {}
        self.names = {}
        with self.manager.locked(write=True) as data:
            data["version"] = 2
            for key in ("detached", "attached", "exited", "stopped", "unknown", "residual", "empty"):
                path = self.base / key
                self.paths[key] = path
                self.names[key] = self.manager.workspace_name(str(path))
                data["workspaces"][self.names[key]] = {
                    "path": str(path), "closed": key == "exited"}

    def test_tmux_control_commands_detach_stdin(self):
        app = self.manager.app
        app.tool_command = lambda name: name
        app.terminal_env = lambda: {"TERM": "xterm-ghostty"}
        with patch("renorm_manage.command") as command:
            self.manager.tmux("list-panes", "-a")
        command.assert_called_once_with(
            ["tmux", "-N", "-u", "-S", self.manager.socket, "-f", ROOT / "config/tmux.conf",
             "list-panes", "-a"],
            env={"TERM": "xterm-ghostty"}, stdin=subprocess.DEVNULL)

    @unittest.skipUnless(sys.platform == "linux", "Linux host safety receipt")
    def test_receipt_covers_deployment_and_reaper_safety_sources(self):
        import renorm_maintenance as maintenance
        import renorm_managed as managed

        self.manager.app.editor_env = os.environ.copy
        completed = subprocess.CompletedProcess([], 0, stdout=b"fixture runtime version")
        original_source = inspect.getsource
        safety_functions = (
            maintenance.installed_reclaim_status,
            maintenance._installed_reaper_unit, maintenance._exec_matches,
            maintenance.deployment_reclaim, maintenance.deployment_reclaim_reason,
            maintenance.reaper_quiescence, maintenance._reaper_timer_snapshot,
            maintenance._restore_reaper_timer, maintenance._old_deployment_links_match,
            managed.check_inactive, managed.recover,
        )
        with patch.object(reclaim.subprocess, "run", return_value=completed):
            receipt = self.manager.store / "reclaim-verified"
            receipt.write_text(reclaim.fingerprint(self.manager) + "\n")
            self.assertTrue(reclaim.status(self.manager)[0])
            for function in (*safety_functions, maintenance.print_mason_removal):
                def changed_source(value):
                    return original_source(value) + ("\n# changed source\n" if value is function else "")

                with self.subTest(function=function.__name__), \
                        patch.object(reclaim.inspect, "getsource", side_effect=changed_source):
                    if function in safety_functions:
                        self.assertEqual(reclaim.status(self.manager),
                                         (False, "safety implementation or runtime has changed"))
                    else:
                        self.assertTrue(reclaim.status(self.manager)[0])

    @unittest.skipUnless(sys.platform == "linux", "Linux host safety receipt")
    def test_receipt_reuse_and_failed_forced_verification(self):
        import renorm_reclaim_verify as verify

        app = self.manager.app
        app.host = SimpleNamespace(MANAGED=True)
        app.manager = lambda: self.manager
        app.restore_systemd_runtime = lambda: None
        app.CONFIG = self.base / "config"
        app.manifest = lambda: {"root": str(ROOT), "python": sys.executable}
        app.editor_env = os.environ.copy
        receipt = self.manager.store / "reclaim-verified"
        completed = subprocess.CompletedProcess([], 0, stdout=b"fixture runtime version")
        with patch("renorm_python.select_python", return_value=sys.executable), \
                patch.object(reclaim.subprocess, "run", return_value=completed):
            digest = reclaim.fingerprint(self.manager)
            receipt.write_text(digest + "\n")
            with patch.object(verify, "_query", return_value=(True, "", digest, {})), \
                    patch.object(verify.subprocess, "Popen") as worker:
                self.assertTrue(verify.ensure(app))
                worker.assert_not_called()
            self.assertEqual(receipt.read_text(), digest + "\n")

            def unavailable(*args, **kwargs):
                self.assertFalse(receipt.exists())
                return False, "cc is unavailable", digest, {}

            with patch.object(verify, "_query", side_effect=unavailable):
                self.assertFalse(verify.ensure(app, force=True))
            self.assertFalse(receipt.exists())
            self.assertEqual(reclaim.status(self.manager),
                             (False, "last verification failed: cc is unavailable"))

            tools = {"tmux": "/usr/bin/tmux"}
            with patch.object(verify, "_query", return_value=(False, "", digest, tools)), \
                    patch.object(verify.subprocess, "Popen") as process:
                child = process.return_value.__enter__.return_value
                child.communicate.return_value = ("", None)
                with patch.object(verify, "_stream",
                                  side_effect=subprocess.TimeoutExpired("fixture", 0)):
                    self.assertFalse(verify.ensure(app))
                child.terminate.assert_called_once()
            self.assertFalse(receipt.exists())
            self.assertIn("verification exceeded its 180-second limit", reclaim.status(self.manager)[1])
        app.host.MANAGED = False
        with patch.object(verify, "_query") as query:
            self.assertTrue(verify.ensure(app, force=True))
            query.assert_not_called()

    def rows(self, sessions, panes, clients=None, tasks=None):
        calls = []
        clients = clients or {}
        with patch.object(self.manager, "migrate"), \
                patch.object(self.manager, "discover"), \
                patch.object(self.manager, "live", return_value={}), \
                patch.object(self.manager, "workspace_tasks", return_value=tasks or {}), \
                patch.object(self.manager, "zellij_sessions", return_value=sessions), \
                patch.object(self.manager, "panes", side_effect=lambda name: (calls.append(name), panes.get(name))[1]), \
                patch.object(self.manager, "client_count", side_effect=lambda name: clients.get(name)), \
                patch.object(self.manager, "legacy_panes", return_value=[]):
            rows = self.manager.workspaces(all=True)
        return {row["id"]: row for row in rows}, calls

    def test_live_sessions_are_active_without_tasks_and_stale_panes_are_ignored(self):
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
        self.assertEqual((rows[unknown]["status"], rows[unknown]["active"]), ("Unknown", False))

    def test_residual_tasks_keep_closed_projects_visible(self):
        name = self.names["residual"]
        rows, _ = self.rows({}, {}, tasks={name: ["term BUSY"]})
        self.assertEqual((rows[name]["status"], rows[name]["active"], rows[name]["tasks"]),
                         ("Closed", True, "term BUSY"))

    def test_ls_filters_closed_projects_by_terminal_work(self):
        from renorm_macos import DarwinManager

        names = self.names
        terminals = {str(i) * 32: (name, state) for i, (name, state) in enumerate(
            [("exited", "IDLE"), ("stopped", "Saved"), ("unknown", "UNKNOWN"), ("residual", "BUSY")], 1)}
        with self.manager.locked(write=True) as data:
            for identifier, (name, state) in terminals.items():
                data["terminals"][identifier] = {"workspace": names[name], "name": "term",
                                                 "created": 0, "saved": state == "Saved"}
        live = {identifier: (None, False, 123) for identifier, (_, state) in terminals.items() if state != "Saved"}
        running = {names["detached"]: True, names["attached"]: True}
        for manager in (self.manager, DarwinManager(self.manager.app)):
            with self.subTest(platform=type(manager).__name__), \
                    patch.object(manager, "migrate"), patch.object(manager, "discover"), \
                    patch.object(manager, "live", return_value=live), \
                    patch.object(manager, "scope", side_effect=lambda kind, key: {123} if key in live else set()), \
                    patch.object(manager, "working", side_effect=lambda key, row: terminals[key][1]), \
                    patch.object(manager, "task_state", create=True, side_effect=lambda key, row: terminals[key][1]), \
                    patch.object(manager, "settle_exits", create=True), \
                    patch.object(manager, "can_restore_terminal", create=True, side_effect=lambda key, record, row: record["saved"]), \
                    patch.object(manager, "process_name", return_value="bash"), \
                    patch.object(manager, "zellij_sessions", return_value=running), \
                    patch.object(manager, "panes", return_value=[{"id": 1}]), \
                    patch.object(manager, "legacy_panes", return_value=[]), \
                    patch.object(manager, "client_count", side_effect=lambda name: int(name == names["attached"])):
                for flags, expected, expected_tasks in (
                    ([], {"attached": "Attached", "detached": "Detached", "unknown": "Closed", "residual": "Closed"},
                     {"unknown": "term UNKNOWN", "residual": "term BUSY"}),
                    (["-a"], {name: "Attached" if name == "attached" else "Detached" if name == "detached" else "Closed"
                              for name in names},
                     {"exited": "term IDLE", "stopped": "term Saved",
                      "unknown": "term UNKNOWN", "residual": "term BUSY"}),
                ):
                    with redirect_stdout(StringIO()) as output:
                        manager.cli("ls", ["--format", "tsv", *flags])
                    rows = [line.split("\t") for line in output.getvalue().splitlines()[1:]]
                    self.assertEqual({Path(path).name: status for path, status, _ in rows}, expected)
                    self.assertEqual({Path(path).name: tasks for path, _, tasks in rows if tasks},
                                     expected_tasks)
                for output_format in ("tsv", "table"):
                    listings = []
                    for flag in ("-a", "--all"):
                        with redirect_stdout(StringIO()) as output:
                            manager.cli("ls", ["--format", output_format, flag])
                        listings.append(output.getvalue())
                    self.assertEqual(listings[0], listings[1])

    def test_detach_requires_a_single_verified_client_and_leaves_recovery_untouched(self):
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
                    with self.assertRaisesRegex(RuntimeError, "Ctrl-r w d"):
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

    def test_retired_popup_and_client_queue_cannot_stop_a_project(self):
        name = self.names["attached"]
        with patch.object(self.manager, "identify_client", return_value="client"), \
                patch.object(self.manager, "prepare") as prepare, patch.object(self.manager, "send_client") as send:
            self.manager.menu("stop", "client", name)
            self.manager.queue_action(name, "stop", token="client")
        prepare.assert_not_called()
        send.assert_not_called()


class ReclaimProgressTests(unittest.TestCase):
    """Portable checks for the Ubuntu verification progress channel."""

    def setUp(self):
        import renorm_reclaim_verify as verify

        self.verify = verify
        directory = tempfile.TemporaryDirectory(prefix="rt-progress-")
        self.addCleanup(directory.cleanup)
        self.store = Path(directory.name)

        @contextmanager
        def locked(*_):
            yield {}

        self.manager = SimpleNamespace(
            store=self.store, locked=locked,
            write_file=lambda path, text: Path(path).write_text(text),
            write_json=lambda path, value: Path(path).write_text(json.dumps(value)))

    def run_ensure(self, output, *, error=None):
        import renorm_reclaim_verify as verify

        digest = "fixture-fingerprint"
        child = Mock()
        child.returncode = 0
        child.communicate.return_value = ("", None)
        process = MagicMock()
        process.__enter__.return_value = child
        process.__exit__.return_value = False
        app = SimpleNamespace(
            host=SimpleNamespace(MANAGED=True), CONFIG=self.store / "config",
            restore_systemd_runtime=lambda: None, manager=lambda: self.manager,
            manifest=lambda: {"root": str(ROOT), "python": sys.executable})
        with patch.object(verify, "_query",
                          return_value=(False, "", digest, {"tmux": "/usr/bin/tmux"})), \
                patch.object(verify, "_stream", side_effect=error, return_value=output), \
                patch.object(verify.subprocess, "Popen", return_value=process), \
                patch("renorm_python.select_python", return_value=sys.executable), \
                redirect_stdout(StringIO()):
            result = verify.ensure(app, force=True)
        return result, digest, child, self.store / "reclaim-verified"

    def test_progress_reports_each_stage_in_order_and_never_fails_as_ok(self):
        verify = self.verify
        self.assertEqual([label for _, label in verify.STAGES],
                         ["Input safety", "History safety", "Process safety", "Deployment safety"])
        output = StringIO()
        active = []
        with redirect_stdout(output):
            for index, label in enumerate((label for _, label in verify.STAGES), 1):
                verify._progress(f"{verify.PROGRESS}stage {index}/4 {label}", active)
                verify._progress(f"{verify.PROGRESS}done {index}/4", active)
            verify._progress(f"{verify.PROGRESS}stage 4/4 Deployment safety", active)
            verify._failed(active)
        self.assertEqual(output.getvalue(), (
            "  [1/4] Input safety ... OK\n"
            "  [2/4] History safety ... OK\n"
            "  [3/4] Process safety ... OK\n"
            "  [4/4] Deployment safety ... OK\n"
            "  [4/4] Deployment safety ... FAILED\n"))

    def test_stream_shows_progress_before_the_child_finishes(self):
        verify = self.verify
        release = self.store / "release"
        program = (
            "import os, sys, time\n"
            "p = chr(30)\n"
            "release = sys.argv[1]\n"
            "for index, label in enumerate(('Input safety', 'History safety', "
            "'Process safety', 'Deployment safety'), 1):\n"
            "    sys.stdout.write(f'{p}stage {index}/4 {label}\\n'); sys.stdout.flush()\n"
            "    gate = f'{release}.{index}'\n"
            "    while not os.path.exists(gate): time.sleep(0.01)\n"
            "    sys.stdout.write(f'{p}done {index}/4\\n'); sys.stdout.flush()\n")
        child = subprocess.Popen([sys.executable, "-c", program, str(release)],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            seen = []
            original = verify._progress

            def observe(line, active):
                original(line, active)
                seen.append((line, child.poll()))
                if line.startswith(f"{verify.PROGRESS}stage "):
                    Path(f"{release}.{line.split()[1].split('/')[0]}").touch()

            output = StringIO()
            with patch.object(verify, "_progress", side_effect=observe), \
                    redirect_stdout(output):
                captured = verify._stream(child, time.monotonic() + 20, [])
            self.assertEqual(child.wait(timeout=5), 0)
            labels = [label for _, label in verify.STAGES]
            expected = []
            for index, label in enumerate(labels, 1):
                expected.append(f"{verify.PROGRESS}stage {index}/4 {label}")
                expected.append(f"{verify.PROGRESS}done {index}/4")
            self.assertEqual([line for line, _ in seen], expected)
            # Each stage was reported while its worker was still running.
            self.assertTrue(all(state is None for line, state in seen
                                if line.startswith(f"{verify.PROGRESS}stage ")))
            self.assertEqual(output.getvalue(), (
                "  [1/4] Input safety ... OK\n"
                "  [2/4] History safety ... OK\n"
                "  [3/4] Process safety ... OK\n"
                "  [4/4] Deployment safety ... OK\n"))
            self.assertIn(f"{verify.PROGRESS}done 4/4", captured)
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
            child.stdout.close()

    def test_stream_keeps_failure_diagnostics_and_machine_output_out_of_progress(self):
        verify = self.verify
        child = subprocess.Popen(
            [sys.executable, "-c",
             'import sys; print("DETAIL: boom"); print(\'{"valid": false}\'); sys.exit(3)'],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            output = StringIO()
            with redirect_stdout(output):
                captured = verify._stream(child, time.monotonic() + 10, [])
            self.assertEqual(child.wait(timeout=5), 3)
            self.assertEqual(captured, 'DETAIL: boom\n{"valid": false}\n')
            self.assertEqual(output.getvalue(), "")
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
            child.stdout.close()

    def test_stream_enforces_the_deadline(self):
        verify = self.verify
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; print('working', flush=True); time.sleep(30)"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            with redirect_stdout(StringIO()), self.assertRaises(subprocess.TimeoutExpired):
                verify._stream(child, time.monotonic() + 0.2, [])
        finally:
            child.kill()
            child.wait(timeout=5)
            child.stdout.close()

    def test_stream_propagates_interruption(self):
        verify = self.verify
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        selector = Mock()
        selector.select.side_effect = KeyboardInterrupt
        try:
            with patch.object(verify.selectors, "DefaultSelector", return_value=selector), \
                    self.assertRaises(KeyboardInterrupt):
                verify._stream(child, time.monotonic() + 10, [])
            selector.close.assert_called_once()
        finally:
            child.kill()
            child.wait(timeout=5)
            child.stdout.close()

    def test_receipt_requires_the_verified_fingerprint(self):
        result, digest, _, receipt = self.run_ensure("verified another-fingerprint\n")
        self.assertFalse(result)
        self.assertFalse(receipt.exists())
        result, digest, _, receipt = self.run_ensure(f"verified {digest}\n")
        self.assertTrue(result)
        self.assertEqual(receipt.read_text(), digest + "\n")

    def test_timeout_and_interruption_keep_cleanup_and_diagnostics(self):
        for error, expected in (
                (subprocess.TimeoutExpired("fixture", 0), "180-second limit"),
                (RuntimeError("verification interrupted by SIGINT"), "interrupted by SIGINT")):
            with self.subTest(error=type(error).__name__):
                result, _, child, receipt = self.run_ensure("", error=error)
                self.assertFalse(result)
                child.terminate.assert_called_once()
                self.assertFalse(receipt.exists())
                failure = json.loads(
                    (self.store / "reclaim-verification-error.json").read_text())
                self.assertIn(expected, failure["reason"])


class DarwinExitTests(unittest.TestCase):
    def setUp(self):
        from renorm_macos import DarwinManager

        directory = tempfile.TemporaryDirectory(prefix="rt-exit-", dir="/tmp")
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.project = self.base / "project"
        self.project.mkdir()
        app = SimpleNamespace(ROOT=ROOT, STATE=self.base / "state", CACHE=self.base / "cache",
                              zellij_env=lambda _: {"ZELLIJ_SOCKET_DIR": str(self.base / "runtime")})
        self.manager = DarwinManager(app)
        self.manager.__dict__["boot"] = "boot"
        self.identifier = "a" * 32
        self.name = self.manager.workspace_name(str(self.project))
        with self.manager.locked(write=True) as data:
            data["version"] = 2
            data["workspaces"][self.name] = {"path": str(self.project)}
            data["terminals"][self.identifier] = {
                "workspace": self.name, "name": "Terminal 1", "created": 1,
                "boot": "boot", "shell_pid": 123, "saved": False}
        self.layout = self.manager.path(self.name) / "layout.json"
        self.manager.private(self.layout.parent)
        self.manager.write_json(self.layout, {"version": 3, "tabs": [
            ["leaf", {"id": self.identifier}]], "files": []})
        self.manager.write_file(self.manager.history_path(self.identifier), "previous\n")
        self.manager.write_file(self.manager.history_runtime_path(self.identifier), "1\n1:1\ndigest\n")
        self.live = {self.identifier: (False, True, None, "/dev/ttys001", False)}

    def test_explicit_exit_persists_deletion_before_removing_the_pane(self):
        with self.manager.locked(write=True) as data:
            with patch.object(self.manager, "read_terminal_checkpoint", return_value=None), \
                    patch.object(self.manager, "refresh_editors"), \
                    patch.object(self.manager, "remove_dead_pane", side_effect=RuntimeError("tmux server ended")):
                with self.assertRaisesRegex(RuntimeError, "tmux server ended"):
                    self.manager.settle_exits(data, self.live)
            # A later pass over the already cleaned terminal is harmless.
            self.manager.settle_exits(data, {})
        index = self.manager.read_json(self.manager.index)
        self.assertNotIn(self.identifier, index["terminals"])
        self.assertFalse(self.manager.history_path(self.identifier).exists())
        self.assertFalse(self.manager.history_runtime_path(self.identifier).exists())
        self.assertNotIn(self.identifier,
                         self.manager.layout_terminal_ids(self.manager.read_json(self.layout)))

    def test_managed_release_keeps_the_terminal_when_pane_cleanup_is_interrupted(self):
        with self.manager.locked(write=True) as data:
            data["terminals"][self.identifier].update(exit="released", history_final=True)
        with self.manager.locked(write=True) as data:
            with patch.object(self.manager, "read_terminal_checkpoint", return_value=None), \
                    patch.object(self.manager, "remove_dead_pane", side_effect=RuntimeError("tmux server ended")):
                with self.assertRaisesRegex(RuntimeError, "tmux server ended"):
                    self.manager.settle_exits(data, self.live)
        index = self.manager.read_json(self.manager.index)
        self.assertIn(self.identifier, index["terminals"])
        self.assertEqual(index["terminals"][self.identifier]["exit"], "released")
        self.assertTrue(self.manager.history_path(self.identifier).exists())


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
        result = self.run_cli("manage", "verify-reclaim", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("usage: renorm manage verify-reclaim", result.stdout)
        result = self.run_cli("manage", "test-reap", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("usage: renorm manage test-reap", result.stdout)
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
        loader = importlib.machinery.SourceFileLoader("renorm_entry", str(ROOT / "bin/renorm"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        cls.app = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.app)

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
                              zellij_env=lambda _: {"ZELLIJ_SOCKET_DIR": str(self.base / "runtime")})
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
            with self.assertRaisesRegex(reclaim.TerminalRiskChanged, "scope changed"):
                self.manager.stop_scope("workspace", expected="old")
            systemctl.assert_not_called()

    def test_scope_permission_errors_are_unknown(self):
        with patch.object(self.manager, "scope_info", side_effect=PermissionError):
            self.assertIsNone(self.manager.scope("workspace"))

    def test_legacy_index_is_migrated_without_rebinding_its_terminals(self):
        name = self.manager.workspace_name(self.project)
        terminal = "a" * 32
        original = {"workspaces": {name: {"path": str(self.project)}},
                    "terminals": {terminal: {"workspace": name, "name": "Old terminal", "created": 1}}}
        with self.manager.locked():
            self.manager.write_index(original)
        self.manager.terminal_marker(terminal).write_text("123 idle\n")
        alias = self.base / "alias"
        alias.symlink_to(self.project)
        self.assertEqual(self.manager.project_for(alias, opening=True), name)
        self.manager.migrate()
        self.assertEqual(self.manager.read_json(self.manager.store / "index-v1.json"), original)
        with self.manager.locked() as current:
            self.assertEqual(current["version"], 2)
            self.assertEqual(current["terminals"][terminal], original["terminals"][terminal])
        self.assertEqual(self.manager.terminal_marker(terminal).read_text(), "123 idle\n")

    def test_git_subdirectories_are_separate_projects(self):
        subprocess.run(["git", "init", "-q", self.project], check=True)
        nested = self.project / "sub directory"
        nested.mkdir()
        root = self.manager.project_for(self.project, opening=True)
        child = self.manager.project_for(nested, opening=True)
        self.assertNotEqual(child, root)
        nested.rmdir()
        self.assertEqual(self.manager.project_for(nested), child)

    def test_static_vim_migration_restores_unambiguous_splits(self):
        name = self.manager.workspace_name(self.project)
        first, second = self.project / "one", self.project / "second file"
        first.touch()
        second.touch()
        old = self.manager.legacy_layout(self.project)
        old.parent.mkdir(parents=True)
        escaped = "second" + chr(92) + " file"
        old.write_text(f"badd +1 one\nbadd +2 {escaped}\nedit one\nvsplit\n"
                       f'if bufexists(fnamemodify("{escaped}", ":p")) | buffer {escaped} | else | edit {escaped} | endif\n')
        self.assertEqual(self.manager.project_for(self.project, opening=True), name)
        layout = self.manager.read_json(self.manager.path(name) / "layout.json")
        self.assertEqual(layout["tabs"][0][0], "row")
        self.assertEqual(layout["files"], [str(first), str(second)])
        self.assertTrue(old.exists())

    def test_stop_discards_terminal_leaves_and_retains_file_positions(self):
        file1 = ["leaf", {"file": "/a", "cursor": [2, 1]}, 30, 19]
        file2 = ["leaf", {"file": "/b"}, 40, 19, True]
        terminal = ["leaf", {"id": "a" * 32}]
        layout = {"files": ["/a", "/b"], "tabs": [terminal, ["row", [
            ["col", [file1, terminal]], file2]]], "recent": "a" * 32}
        self.assertEqual(self.manager.file_layout(layout),
                         {"version": 2, "files": ["/a", "/b"], "tabs": [["row", [file1, file2]]]})
        self.assertEqual(self.manager.file_layout({"tabs": None, "files": 7})["tabs"], [])

    def test_partial_stop_keeps_other_terminal_recovery_and_the_tree(self):
        tree = {"visible": False, "width": 33, "expanded": ["/root/sub"]}
        leaf = ["leaf", {"id": "stopped", "members": [{"id": "survived"}, {"file": "/root/file"}]}]
        ordered = [{"id": "survived"}, {"file": "/root/file"}, {"id": "stopped"}]
        snapshot = {"version": 3, "tabs": [leaf], "tree": tree, "tab_order": ordered}
        previews = [{"path": "/project/readme.md", "kind": "markdown", "direction": "right"}]
        snapshot["previews"] = previews
        partial = self.manager.file_layout(snapshot, {"stopped"})
        self.assertEqual(partial["tree"], tree)
        self.assertEqual(partial["tab_order"], ordered[:2])
        self.assertEqual(partial["tabs"][0][1]["id"], "survived")
        final = self.manager.file_layout(partial, {"survived"})
        self.assertEqual(final.pop("previews"), previews)
        self.assertEqual(final["tabs"][0][1]["file"], "/root/file")
        self.assertEqual(final["tab_order"], [ordered[1]])

    def test_terminal_history_survives_a_rebuilt_pane_and_wrapped_capture(self):
        identifier = "a" * 32
        with self.manager.locked():
            self.manager.write_file(self.manager.history_path(identifier), "old\nrecent\n")
            digest = hashlib.sha256(b"old\nrecent\n").hexdigest()
            self.manager.write_file(self.manager.history_runtime_path(identifier), f"1\n100:start\n{digest}\n")
        self.manager.history_identity = lambda _: "100:start"
        self.manager.capture = lambda _: "recent\nnew\n"
        self.assertEqual(self.manager.history(identifier), "old\nrecent\nnew\n")
        self.assertEqual(self.manager.history(identifier, live=False), "old\nrecent\n")

    def test_history_deduplicates_only_with_a_matching_runtime_identity(self):
        identifier = "b" * 32
        with self.manager.locked():
            self.manager.write_file(self.manager.history_path(identifier), "same\n")
        self.manager.history_identity = lambda _: "200:start"
        self.manager.capture = lambda _: "same\nnew\n"
        self.assertEqual(self.manager.history(identifier), "same\nsame\nnew\n")
        with self.manager.locked():
            digest = hashlib.sha256(b"same\n").hexdigest()
            self.manager.write_file(self.manager.history_runtime_path(identifier), f"1\n200:start\n{digest}\n")
        self.assertEqual(self.manager.history(identifier), "same\nnew\n")

    def test_history_text_removes_tmux_death_notice_and_viewport_padding(self):
        text = "one\n\nline\n" + "\n" * 20 + "Pane is dead (signal 9, Sun Dec 06 10:00:00 2026)\n\n"
        self.assertEqual(self.manager.history_text(text, dead=True), "one\n\nline\n")
        self.assertEqual(self.manager.history_text("one\n\nline\n\n"), "one\n\nline\n")

    def test_history_save_survives_sidecar_failure(self):
        identifier = "c" * 32
        with self.manager.locked():
            pass
        self.manager.history_identity = lambda _: "300:start"
        self.manager.capture = lambda _: "one\n"
        original = self.manager.write_file

        def write(path, value):
            if path.name.endswith(".runtime"):
                raise OSError("sidecar unavailable")
            return original(path, value)

        self.manager.write_file = write
        self.manager.save_history(identifier)
        self.assertEqual(self.manager.history_path(identifier).read_text(), "one\n")
        self.assertFalse(self.manager.history_runtime_path(identifier).exists())
        self.manager.capture = lambda _: "one\ntwo\n"
        self.assertEqual(self.manager.history(identifier), "one\none\ntwo\n")

    def test_history_deduplicates_dead_runtime_through_marker_and_sidecar(self):
        identifier = "e" * 32
        with self.manager.locked():
            self.manager.write_file(self.manager.history_path(identifier), "old\n")
            digest = hashlib.sha256(b"old\n").hexdigest()
            self.manager.write_file(self.manager.history_runtime_path(identifier),
                                    f"1\n4242:start\n{digest}\n")
            self.manager.terminal_marker(identifier).write_bytes(
                b"2\0" + b"4242\0idle\0generation\0/tmp\0\0")
        self.manager.history_identity = lambda _: None
        self.manager.capture = lambda _: (
            "old\nnew\nPane is dead (status 0, Sat Dec 05 16:00:00 2026)\n\n\n")
        self.assertEqual(self.manager.history(identifier, dead=True), "old\nnew\n")

    def test_readline_state_requires_version_and_dirty_semantics(self):
        identifier = "f" * 32
        path = self.manager.terminal_input_path(identifier)
        with self.manager.locked():
            self.manager.write_file(path, "3 101 555 5 3 0\n")
        self.assertEqual(reclaim.readline_state(self.manager, identifier),
                         reclaim.ReadlineState(101, "555", 5, 3, False))
        with self.manager.locked():
            self.manager.write_file(path, "3 101 555 0 0 1\n")
        self.assertTrue(reclaim.readline_state(self.manager, identifier).dirty)
        with self.manager.locked():
            self.manager.write_file(path, "2 101 555 0 0 0\n")
        self.assertIsNone(reclaim.readline_state(self.manager, identifier))
        with self.manager.locked():
            self.manager.write_file(path, "3 101 555 1 3 0\n")
        self.assertIsNone(reclaim.readline_state(self.manager, identifier))

    def test_checkpoint_accepts_empty_and_legacy_interpreter_slots(self):
        identifier = "a5" * 16
        with self.manager.locked():
            marker = self.manager.terminal_marker(identifier)
            marker.write_bytes(b"2\0" + b"101\0idle\0generation\0/tmp\0\0")
            self.assertEqual(reclaim.checkpoint(marker),
                             reclaim.Checkpoint(101, "idle", "generation", "/tmp", ()))
            marker.write_bytes(b"2\0" + b"101\0idle\0generation\0/tmp\0/legacy/venv\0")
            self.assertEqual(reclaim.checkpoint(marker),
                             reclaim.Checkpoint(101, "idle", "generation", "/tmp", ()))

    def launch_terminal(self, *, venv=None, identifier=None, legacy_environment="/legacy/venv"):
        manager = self.manager
        name = manager.project_for(self.project, opening=True)
        restore = identifier is not None
        if not restore:
            identifier = "c" * 32
            live = [{}, {identifier: (False, False, 101, "/dev/pts/1", False)}]
        else:
            with manager.locked(write=True) as data:
                data["terminals"][identifier] = {
                    "workspace": name, "name": "Terminal 1", "created": 1,
                    "cwd": str(self.project), "saved": True, "history_final": True,
                    "environment": legacy_environment,
                }
            manager.write_file(manager.history_path(identifier), "old\n")
            live = [{identifier: (False, True, 100, "/dev/pts/1", False)}, {},
                    {identifier: (False, False, 101, "/dev/pts/1", False)}]
        manager.scope = lambda *_: set()
        manager.terminal_started = lambda *_: True
        manager.terminal_shell_baseline = lambda newest: "baseline"
        manager.tidy_backend = Mock()
        manager.remove_pane = Mock()
        manager.save_history = Mock()
        manager.app.SHELL_BASELINE = "RENORM_SHELL_BASELINE"
        result = SimpleNamespace(returncode=0, stderr="", stdout="")
        with patch.object(manager, "scoped", create=True, return_value=[]), \
                patch("renorm_manage.uuid.uuid4", return_value=SimpleNamespace(hex=identifier)), \
                patch.object(manager, "tmux", return_value=result) as tmux, \
                patch.object(manager, "live", side_effect=live):
            self.assertEqual(manager.new_terminal(name, venv, identifier if restore else None), identifier)
        with manager.locked() as data:
            record = data["terminals"][identifier]
        return name, tmux, record

    def test_new_terminal_receives_the_explicit_interpreter(self):
        _, tmux, record = self.launch_terminal(venv="/explicit/venv")
        args = tmux.call_args.args
        self.assertEqual(args[args.index("_terminal_shell") + 3], "/explicit/venv")
        self.assertNotIn("environment", record)
        self.assertEqual(record["name"], record["default_name"])
        self.assertTrue(record["name_auto"])

    def test_restored_terminal_ignores_the_legacy_interpreter(self):
        identifier = "d" * 32
        _, tmux, record = self.launch_terminal(identifier=identifier)
        args = tmux.call_args.args
        self.assertEqual(args[args.index("_terminal_shell") + 3], "")
        self.assertNotIn("environment", record)
        self.assertEqual(record["cwd"], str(self.project))

    def test_terminal_rename_clears_and_restores_automatic_naming(self):
        name = self.manager.project_for(self.project, opening=True)
        identifier = "e" * 32
        with self.manager.locked(True) as data:
            data["terminals"][identifier] = {
                "workspace": name, "name": "My Task", "default_name": "Terminal 1",
                "name_auto": False, "created": 1,
            }
        self.manager.internal("_terminal_rename", [identifier, ""])
        with self.manager.locked() as data:
            record = data["terminals"][identifier]
        self.assertEqual(record["name"], "Terminal 1")
        self.assertTrue(record["name_auto"])
        self.manager.internal("_terminal_rename", [identifier, "Manual"])
        with self.manager.locked() as data:
            record = data["terminals"][identifier]
        self.assertEqual(record["name"], "Manual")
        self.assertFalse(record["name_auto"])

    def test_close_confirms_once_for_live_native_terminals(self):
        name = self.manager.project_for(self.project, opening=True)
        target = {"terminals": [], "ui": True, "editor": True, "legacy": []}
        with patch.object(self.manager, "client_count", return_value=1), \
                patch.object(self.manager, "target", return_value=target), \
                patch.object(self.manager, "pick", return_value="cancel") as pick, \
                patch.object(self.manager, "leave_client") as leave, \
                patch.object(self.manager, "dispatch_commit") as dispatch, \
                patch.object(self.manager, "editor") as editor:
            editor.side_effect = lambda _name, expression: "2" if "native_count" in expression else "[]"
            self.manager.prepare("close", name, token="client")
        self.assertIn("native_count", editor.call_args_list[0].args[1])
        pick.assert_called_once()
        self.assertIn("2 running terminals", pick.call_args.args[0])
        leave.assert_not_called()
        dispatch.assert_not_called()

    def test_close_skips_the_native_prompt_without_live_terminals(self):
        name = self.manager.project_for(self.project, opening=True)
        target = {"terminals": [], "ui": True, "editor": True, "legacy": []}
        with patch.object(self.manager, "client_count", return_value=1), \
                patch.object(self.manager, "target", return_value=target), \
                patch.object(self.manager, "pick") as pick, \
                patch.object(self.manager, "leave_client") as leave, \
                patch.object(self.manager, "editor") as editor:
            editor.side_effect = lambda _name, expression: "0" if "native_count" in expression else "[]"
            self.manager.prepare("close", name, token="client")
        pick.assert_not_called()
        leave.assert_called_once()
        self.assertEqual(leave.call_args.kwargs["payload"]["native_terminals"], 0)

    def test_commit_rejects_terminals_created_after_confirmation(self):
        name = self.manager.project_for(self.project, opening=True)
        target = {"terminals": [], "ui": True, "editor": True, "legacy": []}
        payload = {"operation": "close", "name": name, "target": target, "modified": "[]",
                   "discard": False, "approved": [], "token": None, "native_terminals": 1}
        with patch.object(self.manager, "target", return_value=target), \
                patch.object(self.manager, "close_has_clients", return_value=False), \
                patch.object(self.manager, "native_terminal_count", return_value=2), \
                patch.object(reclaim, "thaw"):
            with self.assertRaisesRegex(reclaim.TerminalRiskChanged, "Live terminals changed"):
                self.manager.commit(payload)

    def test_verify_native_terminals_distinguishes_zero_from_unavailable(self):
        name = self.manager.project_for(self.project, opening=True)
        editor = {"terminals": [], "ui": True, "editor": True, "legacy": []}
        absent = {"terminals": [], "ui": True, "editor": False, "legacy": []}
        with patch.object(self.manager, "native_terminal_count",
                          side_effect=AssertionError("absent editor was queried")):
            self.assertIsNone(self.manager.verify_native_terminals(
                name, absent, {"native_terminals": 3}))
        with patch.object(self.manager, "native_terminal_count", return_value=0):
            self.assertEqual(self.manager.verify_native_terminals(
                name, editor, {"native_terminals": 0}), 0)
        with patch.object(self.manager, "native_terminal_count", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Could not verify live native terminals"):
                self.manager.verify_native_terminals(name, editor, {"native_terminals": 1})
        with patch.object(self.manager, "native_terminal_count", return_value=1):
            self.assertEqual(self.manager.verify_native_terminals(
                name, editor, {"native_terminals": 2}), 2)
            with self.assertRaisesRegex(RuntimeError, "Could not verify live native terminals"):
                self.manager.verify_native_terminals(name, editor, {})
            with self.assertRaisesRegex(reclaim.TerminalRiskChanged, "Live terminals changed"):
                self.manager.verify_native_terminals(name, editor, {"native_terminals": 0})

    def test_prepare_fails_when_native_count_is_unavailable(self):
        name = self.manager.project_for(self.project, opening=True)
        target = {"terminals": [], "ui": True, "editor": True, "legacy": []}
        with patch.object(self.manager, "client_count", return_value=1), \
                patch.object(self.manager, "target", return_value=target), \
                patch.object(self.manager, "native_terminal_count", return_value=None), \
                patch.object(self.manager, "pick") as pick, \
                patch.object(self.manager, "leave_client") as leave, \
                patch.object(self.manager, "dispatch_commit") as dispatch:
            with self.assertRaisesRegex(RuntimeError, "Could not check live native terminals"):
                self.manager.prepare("close", name, token="client")
        pick.assert_not_called()
        leave.assert_not_called()
        dispatch.assert_not_called()

    def test_confirmed_close_payload_carries_verified_native_count(self):
        name = self.manager.project_for(self.project, opening=True)
        target = {"terminals": [], "ui": True, "editor": True, "legacy": []}
        with patch.object(self.manager, "client_count", return_value=1), \
                patch.object(self.manager, "target", return_value=target), \
                patch.object(self.manager, "pick", return_value="confirm") as pick, \
                patch.object(self.manager, "leave_client") as leave, \
                patch.object(self.manager, "editor") as editor:
            editor.side_effect = lambda _name, expression: "2" if "native_count" in expression else "[]"
            self.manager.prepare("close", name, token="client")
        pick.assert_called_once()
        payload = leave.call_args.kwargs["payload"]
        self.assertEqual(payload["native_terminals"], 2)
        self.assertEqual(payload["modified"], "[]")

    def test_macos_commit_revalidates_native_terminals(self):
        import contextlib
        from renorm_macos import DarwinManager
        name = self.manager.project_for(self.project, opening=True)
        manager = DarwinManager(self.manager.app)
        target = {"terminals": [], "ui": True, "editor": True, "legacy": []}
        payload = {"operation": "close", "name": name, "target": target, "modified": "[]",
                   "discard": False, "approved": [], "token": None, "native_terminals": 1}
        with patch.object(manager, "startup_lock",
                          side_effect=lambda _name: contextlib.nullcontext()), \
                patch.object(manager, "close_has_clients", return_value=False), \
                patch.object(manager, "target", return_value=target), \
                patch.object(manager, "verify_native_terminals",
                             side_effect=reclaim.TerminalRiskChanged("Live terminals changed")) as verify, \
                patch.object(manager, "editor") as editor:
            with self.assertRaisesRegex(reclaim.TerminalRiskChanged, "Live terminals changed"):
                manager.commit(payload)
        verify.assert_called_once()
        editor.assert_not_called()

    def test_readline_state_is_bound_to_the_current_prompt_and_runtime(self):
        identifier = "a1" * 16
        with self.manager.locked():
            marker = self.manager.terminal_marker(identifier)
            marker.write_bytes(b"2\0" + b"101\0idle\0generation\0/tmp\0\0")
            state = self.manager.terminal_input_path(identifier)
            self.manager.write_file(state, "3 101 555 0 0 0\n")
        identity = (reclaim.Checkpoint(101, "idle", "generation", "/tmp", ()),
                    "555", frozenset({101}))
        os.utime(state, (marker.stat().st_mtime - 1,) * 2)
        self.assertIn("older", reclaim.input_retention(self.manager, identifier, identity))
        os.utime(state, None)
        self.assertIsNone(reclaim.input_retention(self.manager, identifier, identity))
        with self.manager.locked():
            self.manager.write_file(state, "3 202 555 0 0 0\n")
        self.assertIn("another runtime", reclaim.input_retention(self.manager, identifier, identity))

    def test_reaping_a_dead_pane_preserves_residual_scope_members(self):
        name = self.manager.project_for(self.project, opening=True)
        identifier = "a" * 32
        with self.manager.locked(True) as data:
            data["terminals"][identifier] = {"workspace": name, "name": "Terminal", "created": 1}
        self.manager.live = lambda: {identifier: (False, True, 100, "/dev/pts/9", False)}
        self.manager.scope = lambda *_: {101}
        self.manager.tidy_backend = lambda: None
        self.manager.remove_pane = lambda *_: self.fail("pane with a live scope was removed")
        self.manager.reap()
        with self.manager.locked() as data:
            self.assertIn(identifier, data["terminals"])

    def test_reaping_an_exited_pinned_terminal_deletes_it(self):
        name = self.manager.project_for(self.project, opening=True)
        identifier = "a" * 32
        with self.manager.locked(True) as data:
            data["terminals"][identifier] = {
                "workspace": name, "name": "Terminal", "created": 1, "pinned": True,
            }
        self.manager.live = lambda: {identifier: (False, True, 100, "/dev/pts/9", False)}
        self.manager.scope = lambda *_: set()
        self.manager.save_history = Mock()
        self.manager.refresh_editors = Mock()
        self.manager.tidy_backend = Mock()
        self.manager.tmux = Mock(return_value=SimpleNamespace(returncode=0))
        with self.manager.locked():
            self.manager.write_file(self.manager.terminal_marker(identifier), "2\0")
            self.manager.write_file(self.manager.terminal_input_path(identifier), "3 100 1 0 0 0\n")
            self.manager.write_file(self.manager.history_path(identifier), "history\n")
            self.manager.write_file(self.manager.history_runtime_path(identifier), "1\n100:1\nx\n")
        self.manager.reap()
        with self.manager.locked() as data:
            self.assertNotIn(identifier, data["terminals"])
        for path in (self.manager.terminal_marker(identifier),
                     self.manager.terminal_input_path(identifier),
                     self.manager.history_path(identifier),
                     self.manager.history_runtime_path(identifier)):
            self.assertFalse(path.exists())

    def test_reaping_an_exited_pinned_terminal_with_scope_members_retains_it(self):
        name = self.manager.project_for(self.project, opening=True)
        identifier = "b" * 32
        with self.manager.locked(True) as data:
            data["terminals"][identifier] = {
                "workspace": name, "name": "Terminal", "created": 1, "pinned": True,
            }
        self.manager.live = lambda: {identifier: (False, True, 100, "/dev/pts/9", False)}
        self.manager.scope = lambda *_: {101}
        self.manager.save_history = Mock()
        self.manager.remove_pane = Mock()
        self.manager.refresh_editors = Mock()
        self.manager.tidy_backend = Mock()
        self.manager.reap()
        with self.manager.locked() as data:
            self.assertIn(identifier, data["terminals"])
        self.manager.remove_pane.assert_not_called()

    def test_reaping_a_pinned_dead_pane_in_a_closed_project_keeps_recovery(self):
        name = self.manager.project_for(self.project, opening=True)
        identifier = "c" * 32
        with self.manager.locked(True) as data:
            data["workspaces"][name]["closed"] = True
            data["terminals"][identifier] = {
                "workspace": name, "name": "Terminal", "created": 1, "pinned": True,
            }
        self.manager.live = lambda: {identifier: (False, True, 100, "/dev/pts/9", False)}
        self.manager.scope = lambda *_: set()
        self.manager.save_history = Mock()
        self.manager.remove_pane = Mock()
        self.manager.refresh_editors = Mock()
        self.manager.tidy_backend = Mock()
        self.manager.reap()
        with self.manager.locked() as data:
            self.assertIn(identifier, data["terminals"])
            self.assertTrue(data["terminals"][identifier]["saved"])

    def test_final_released_history_is_not_captured_again(self):
        name = self.manager.project_for(self.project, opening=True)
        identifier = "d" * 32
        with self.manager.locked(True) as data:
            data["terminals"][identifier] = {
                "workspace": name, "name": "Terminal", "created": 1, "pinned": True,
                "exit": "released", "history_final": True,
            }
        with self.manager.locked():
            self.manager.write_file(self.manager.history_path(identifier), "final\n")
        self.manager.live = lambda: {identifier: (False, True, 100, "/dev/pts/9", False)}
        self.manager.scope = lambda *_: set()
        self.manager.save_history = Mock()
        self.manager.remove_pane = Mock()
        self.manager.refresh_editors = Mock()
        self.manager.tidy_backend = Mock()
        self.manager.reap()
        self.manager.reap()
        self.manager.save_history.assert_not_called()
        with self.manager.locked() as data:
            self.assertIn(identifier, data["terminals"])
            self.assertTrue(data["terminals"][identifier]["saved"])

    def test_failed_history_save_never_signals_the_shell(self):
        identifier = "a" * 32
        row = (False, False, 100, "/dev/pts/10", False)
        group = "/not-used-by-the-mock"
        manager = Mock(spec=Manager)
        manager.store = self.manager.store
        manager.scope_info.return_value = group, "instance"
        manager.systemctl.return_value.returncode = 0
        manager.tmux.return_value.returncode = 0
        manager.live.return_value = {identifier: (*row[:4], True)}
        manager.save_history.side_effect = OSError("disk full")
        marker = reclaim.Checkpoint(101, "idle", "generation", str(self.project), ())
        identity = (marker, "start", frozenset({101}))
        with (patch.dict(os.environ, INVOCATION_ID="test"),
              patch.object(reclaim, "evidence", return_value=("IDLE", identity)),
              patch.object(reclaim, "escaped_processes", return_value=False),
              patch.object(reclaim, "pending_input", return_value=False),
              patch.object(reclaim, "input_retention", return_value=None),
              patch.object(reclaim, "frozen", side_effect=(False, True)),
              patch.object(reclaim, "thaw") as thaw,
              patch.object(reclaim.os, "pidfd_open", create=True, return_value=os.open("/dev/null", os.O_RDONLY)),
              patch.object(reclaim.signal, "pidfd_send_signal", create=True) as kill):
            with self.assertRaisesRegex(OSError, "disk full"):
                reclaim.collect(manager, identifier, {}, row, float("inf"))
            kill.assert_not_called()
            thaw.assert_called_once_with(manager)

    def test_terminal_risk_change_requires_a_new_decision(self):
        manager = self.manager
        name = manager.project_for(self.project, opening=True)
        target = {"terminals": ["a" * 32], "editor": False, "legacy": []}
        busy = {"BUSY terminal " + target["terminals"][0]}
        manager.target = Mock(return_value=target)
        manager.live = Mock(return_value={})
        manager.stop_risks = Mock(side_effect=[(set(), target["terminals"]), (busy, []), (busy, [])])
        manager.dispatch_commit = Mock(side_effect=reclaim.TerminalRiskChanged("Became busy"))
        manager.pick = Mock(side_effect=["confirm", "cancel"])
        manager.prepare("stop", name)
        manager.dispatch_commit.assert_called_once()
        self.assertEqual(manager.dispatch_commit.call_args.args[0]["approved"], [])
        self.assertEqual(manager.pick.call_count, 2)
        self.assertIn("busy terminal", manager.pick.call_args.args[0])

    def test_idle_stop_refuses_to_signal_a_shell_if_the_frozen_evidence_changes(self):
        identifier = "a" * 32
        row = (True, False, 100, "/dev/pts/10", False)
        manager = Mock(spec=Manager)
        manager.store = self.base
        manager.scope_info.return_value = self.base / "scope", "session"
        manager.systemctl.return_value.returncode = manager.tmux.return_value.returncode = 0
        manager.live.return_value = {identifier: (False, *row[1:4], True)}
        identity = (reclaim.Checkpoint(101, "idle", "generation", str(self.project), ()),
                    "start", frozenset({101}))
        with (patch.dict(os.environ, INVOCATION_ID="test"),
              patch.object(reclaim, "idle_shell", side_effect=[("IDLE", identity), ("IDLE", identity), ("BUSY", None)]),
              patch.object(reclaim, "frozen", side_effect=[False, True, True]),
              patch.object(reclaim, "thaw_explicit") as thaw,
              patch.object(reclaim.os, "pidfd_open", create=True, return_value=os.open("/dev/null", os.O_RDONLY)),
              patch.object(reclaim.signal, "pidfd_send_signal", create=True) as kill):
            with self.assertRaises(reclaim.TerminalRiskChanged):
                with reclaim.guard_idle(manager, {identifier: row}, [identifier]) as terminate:
                    terminate()
            kill.assert_not_called()
            self.assertEqual(thaw.call_args_list[-1].args, (manager, "test"))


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
                patch.object(github.shutil, "which", return_value="/bin/gh"):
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
        self.assertIn("SSH", output.getvalue())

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
