#!/usr/bin/env python3
"""Project state and keyboard checks without sockets or a user systemd manager."""

import curses
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
from renorm_manage import Manager
from renorm_prompt import ESCAPE, PASTE_END, PASTE_START, Prompt
import renorm_reclaim as reclaim
import renorm_github as github
import renorm_keys


class ShortcutTests(unittest.TestCase):
    def test_generated_workspace_shortcuts(self):
        data = renorm_keys.registry(ROOT)
        self.assertNotIn("r", data["groups"])
        self.assertEqual(data["groups"]["l"], "Layout")
        self.assertEqual(data["groups"]["b"], "Tabs")
        keys = renorm_keys.bindings(data, "renorm", "workspace", "client", f8=True)
        for binding in ('bind "Ctrl r" { SwitchToMode "Pane";',
                        'bind "F8" { SwitchToMode "Pane";',
                        'bind "l" { SwitchToMode "Resize";',
                        'bind "b" { SwitchToMode "RenameTab";'):
            self.assertIn(binding, keys)
        self.assertNotIn('bind "r" { SwitchToMode "Resize";', keys)
        hints = renorm_keys.hints(data)
        self.assertIn("s  Save current file", hints["RenameTab"])
        self.assertIn("l/Right  Focus right", hints["Resize"])
        sequences = [key for seq, _, _, *extra in data["actions"]
                     for key in (seq, *(extra[1] if len(extra) > 1 else []))]
        self.assertEqual(len(sequences), len(set(sequences)))
        documented = (ROOT / "README.md").read_text().split("<!-- shortcuts:start -->")[1]
        self.assertEqual(documented.split("<!-- shortcuts:end -->")[0].strip(), renorm_keys.readme_table(data))


class ProjectPickerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="rt-picker-", dir="/tmp")
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        app = SimpleNamespace(ROOT=ROOT, STATE=self.base / "state", CACHE=self.base / "cache",
                              zellij_env=lambda _: {"ZELLIJ_SOCKET_DIR": str(self.base / "runtime")})
        self.manager = Manager(app)
        self.rows = [dict(id=f"p{index}", path=str(self.base / f"project-{index}"),
                          status="Stopped", tasks="", opened=index, active=False)
                     for index in range(15)]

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
                                  capture_output=True, text=True, env=env, timeout=60, cwd=cwd)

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
        result = self.run_cli("la", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("usage: renorm ls", result.stdout)
        self.assertIn("transitional", result.stderr)
        result = self.run_cli("manage", "bogus")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Unknown management command", result.stderr)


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
            for shortcut in ("preview_pdf", "preview_markdown"):
                self.manager.menu("shortcut:" + shortcut, origin="project")
                expression = editor.call_args.args[1]
                self.assertIn(shortcut, expression)
                self.assertIn("source_pane", expression)
                self.assertIn("terminal_8", expression)
                self.assertNotIn("terminal_4", expression)
            self.assertEqual(editor.call_count, 2)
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
        self.manager.capture = lambda _: "recent\nnew\n"
        self.assertEqual(self.manager.history(identifier), "old\nrecent\nnew\n")
        self.assertEqual(self.manager.history(identifier, live=False), "old\nrecent\n")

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
        marker = reclaim.Checkpoint(101, "idle", "generation", str(self.project), "", ())
        identity = (marker, "start", frozenset({101}))
        with (patch.dict(os.environ, INVOCATION_ID="test"),
              patch.object(reclaim, "evidence", return_value=("IDLE", identity)),
              patch.object(reclaim, "escaped_processes", return_value=False),
              patch.object(reclaim, "pending_input", return_value=False),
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
        identity = (reclaim.Checkpoint(101, "idle", "generation", str(self.project), "", ()),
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
