#!/usr/bin/env python3
"""Shared direct activity evidence classification and workspace listing tests."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

import renorm_activity
import renorm_maintenance as maintenance
import renorm_manage
import renorm_platform
import renorm_process


class ActivityTests(unittest.TestCase):
    def setUp(self):
        parent = "/private/tmp" if renorm_platform.DARWIN else "/tmp"
        self.directory = tempfile.TemporaryDirectory(prefix="rt-act-", dir=parent)
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name).resolve()
        self.home = self.base / "home"
        self.config = self.base / "config/renormterm"
        self.data = self.base / "data/renormterm"
        self.state = self.base / "state/renormterm"
        self.cache = self.base / "cache/renormterm"
        for path in (self.home, self.config, self.data, self.state, self.cache):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.runtime = self.base / "run"
        self.runtime.mkdir(mode=0o700)
        self.sockets = self.runtime / "renormterm"
        self.assertEqual(
            renorm_platform.socket_root(self.runtime, self.cache.parent, False,
                                        namespace=self.state),
            self.sockets)
        self.sockets.mkdir(mode=0o700)

    def app(self, **host):
        values = {"DARWIN": False, "MANAGED": False}
        values.update(host)
        return SimpleNamespace(
            STATE=self.state, CACHE=self.cache, HOME=self.home, RUNTIME=self.runtime,
            ROOT=ROOT, APP="renormterm", host=SimpleNamespace(**values))

    def real_app(self):
        app = self.app()
        app.host = renorm_platform
        return app

    def workspace(self, label):
        path = self.base / "projects" / label
        path.mkdir(parents=True, exist_ok=True)
        name = "renormterm-" + hashlib.sha256(os.fsencode(path)).hexdigest()[:12]
        return name, path

    def write_index(self, workspaces=None, terminals=None):
        store = self.state / "managed"
        store.mkdir(mode=0o700, exist_ok=True)
        (store / "index.json").write_text(json.dumps({
            "version": 3,
            "workspaces": workspaces or {},
            "terminals": terminals or {},
        }))
        return store / "index.json"

    def terminal_record(self, workspace, name="term"):
        return {"workspace": workspace, "name": name, "default_name": name,
                "name_auto": True, "created": 1}

    def bind_socket(self, path):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.path.lexists(path):
            path.unlink()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.listen(16)
        self.addCleanup(listener.close)
        return listener

    def zellij_socket(self, name, *, session=None, filename=None):
        contract = self.sockets / "contract_version_1"
        contract.mkdir(mode=0o700, exist_ok=True)
        path = contract / (filename or name)
        listener = self.bind_socket(path)
        self.sleeper(
            "--server", str(path),
            env=dict(os.environ, ZELLIJ_SESSION_NAME=session or name))
        return listener

    def sleeper(self, *extra, env=None):
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time; time.sleep(60)", *extra],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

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

    def write_client(self, token, record):
        clients = self.sockets / "clients"
        clients.mkdir(mode=0o700, exist_ok=True)
        entry = clients / token
        entry.mkdir(mode=0o700, exist_ok=True)
        path = entry / "client.json"
        path.write_text(json.dumps(record))
        return path

    @staticmethod
    def other_start(identity):
        """Return a syntactically valid start identity from another process."""
        if renorm_platform.DARWIN:
            parsed = time.strptime(" ".join(identity.start.split()),
                                   "%a %b %d %H:%M:%S %Y")
            earlier = time.localtime(time.mktime(parsed) - 86400)
            return time.strftime("%a %b %d %H:%M:%S %Y", earlier)
        return str(int(identity.start) + 1)

    def test_live_zellij_socket_is_active_and_closed_or_stale_socket_is_inactive(self):
        app = self.app()
        live = self.zellij_socket("renormterm-live")
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(str(self.sockets / "contract_version_1/renormterm-stale"))
        stale.close()
        unrelated = self.bind_socket(self.base / "unrelated/renormterm-unrelated")
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.ACTIVE, report)
        self.assertFalse(report["unknown"], report)
        self.assertTrue(renorm_activity.blocks(report))
        self.assertEqual(report["sessions"], ["renormterm-live"])
        self.assertTrue(unrelated)
        live.close()
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertEqual(report["sessions"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.blocks(report))
        self.assertEqual(renorm_activity.activity_message(report), "")

    def test_zellij_uses_server_session_name_and_ignores_non_session_sockets(self):
        app = self.app()
        name, path = self.workspace("mapped")
        self.write_index({name: {"path": str(path)}})
        self.bind_socket(self.sockets / f"nvim-{name.removeprefix('renormterm-')}.sock")
        self.bind_socket(self.sockets / "api")
        contract = self.sockets / "contract_version_1"
        contract.mkdir(mode=0o700, exist_ok=True)
        self.bind_socket(contract / "web_server_bus")
        self.bind_socket(contract / "internal-session-id")
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertEqual(report["sessions"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.blocks(report))

        live = self.zellij_socket(name, session=name, filename="0123456789ab")
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.ACTIVE, report)
        self.assertEqual(report["sessions"], [name])
        self.assertFalse(report["unknown"], report)
        self.assertEqual(report["workspace_states"][name]["state"], renorm_activity.ACTIVE)
        self.assertTrue(renorm_activity.blocks(report))
        live.close()

    def test_unmapped_live_zellij_socket_is_unknown_not_a_workspace(self):
        app = self.app()
        contract = self.sockets / "contract_version_1"
        contract.mkdir(mode=0o700, exist_ok=True)
        path = contract / "0123456789ab"
        listener = self.bind_socket(path)
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertEqual(report["sessions"], [])
        self.assertTrue(report["unknown"])
        self.assertTrue(any(str(path) in item for item in report["evidence"]), report)
        self.assertTrue(renorm_activity.blocks(report))
        listener.close()

    def test_darwin_zellij_session_name_is_read_from_server_process(self):
        root = Path("/tmp/renormterm-zellij")
        path = root / "contract_version_1" / "0123456789ab"
        listing = SimpleNamespace(
            returncode=0, stderr="",
            stdout=f"123 /bin/zellij --server {path}\n")
        environment = SimpleNamespace(
            returncode=0, stderr="",
            stdout=f"/bin/zellij --server {path} ZELLIJ_SESSION_NAME=renormterm-abcdef012345\n")
        with patch.object(renorm_activity.sp, "run", side_effect=[listing, environment]):
            names, errors = renorm_activity._darwin_zellij_server_names(root)
        self.assertEqual(names, {str(path): "renormterm-abcdef012345"})
        self.assertEqual(errors, {})

    def test_live_client_is_attached_and_valid_start_mismatch_or_dead_pid_is_ignored(self):
        app = self.app()
        child = self.sleeper()
        identity = renorm_process.process(child.pid)
        record = {"project": "renormterm-client", "pid": child.pid,
                  "start": identity.start, "opened": time.time_ns()}
        path = self.write_client("a" * 32, record)
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.ACTIVE)
        self.assertEqual(report["sessions"], ["renormterm-client"])
        self.assertFalse(report["unknown"], report)
        self.assertTrue(renorm_activity.blocks(report))

        path.write_text(json.dumps(dict(record, start=self.other_start(identity))))
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.blocks(report))

        child.terminate()
        child.wait(timeout=5)
        path.write_text(json.dumps(record))
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertFalse(report["unknown"], report)

    def test_corrupt_missing_and_permission_denied_client_evidence_is_unknown(self):
        app = self.app()
        path = self.write_client("b" * 32, {})
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(path) in item for item in report["evidence"]), report)
        message = renorm_activity.activity_message(report)
        self.assertIn("unverified process state", message)
        self.assertIn(str(path), message)
        self.assertTrue(renorm_activity.blocks(report))

        path.write_text("{broken")
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(path) in item for item in report["evidence"]), report)

        identity = renorm_process.process(os.getpid())
        path.write_text(json.dumps({"project": "renormterm-client",
                                    "pid": os.getpid(), "start": "not-a-start"}))
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(path) in item and "invalid" in item
                            for item in report["evidence"]), report)

        if os.geteuid() != 0:
            path.write_text(json.dumps({"project": "renormterm-client",
                                        "pid": os.getpid(), "start": identity.start}))
            path.chmod(0)
            try:
                report = renorm_activity.activity(app)
            finally:
                path.chmod(0o600)
            self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
            self.assertTrue(any(str(path) in item and "unreadable" in item
                                for item in report["evidence"]), report)

        path.unlink()
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.blocks(report))

        path.mkdir()
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(path) in item and "not a regular file" in item
                            for item in report["evidence"]), report)
        path.rmdir()
        os.mkfifo(path)
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(path) in item and "not a regular file" in item
                            for item in report["evidence"]), report)
        path.unlink()
        outside = self.base / "outside-clients"
        outside.mkdir()
        path.symlink_to(outside)
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(path) in item and "symlink" in item
                            for item in report["evidence"]), report)
        path.unlink()
        shutil.rmtree(path.parent.parent)
        clients = self.sockets / "clients"
        clients.symlink_to(outside)
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(clients) in item for item in report["evidence"]), report)

    def test_missing_unreadable_and_abnormal_owned_index_are_distinguished(self):
        app = self.app()
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertFalse(report["unknown"], report)
        store = self.state / "managed"
        store.mkdir(mode=0o700)
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        index = store / "index.json"
        outside = self.base / "outside-index.json"
        outside.write_text('{"version": 3, "workspaces": {}, "terminals": {}}')
        index.symlink_to(outside)
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(index) in item and "symlink" in item
                            for item in report["evidence"]), report)
        index.unlink()
        index.mkdir()
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(index) in item and "not a regular file" in item
                            for item in report["evidence"]), report)
        index.rmdir()
        os.mkfifo(index)
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(index) in item and "not a regular file" in item
                            for item in report["evidence"]), report)
        index.unlink()
        index.write_text('{"version": 3, "workspaces": {}, "terminals": {}}')
        if os.geteuid() != 0:
            index.chmod(0)
            try:
                report = renorm_activity.activity(app)
            finally:
                index.chmod(0o600)
            self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
            self.assertTrue(any(str(index) in item and "unreadable" in item
                                for item in report["evidence"]), report)
        index.unlink()
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertFalse(report["unknown"], report)

    def test_unreadable_socket_root_is_unknown_not_exited(self):
        if os.geteuid() == 0:
            self.skipTest("root can read mode-0 directories")
        app = self.app()
        self.sockets.chmod(0)
        try:
            report = renorm_activity.activity(app)
        finally:
            self.sockets.chmod(0o700)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(self.sockets) in item for item in report["evidence"]), report)
        self.assertTrue(renorm_activity.blocks(report))

    def test_closed_workspace_and_operation_or_stale_terminal_records_are_inactive(self):
        app = self.app()
        name, path = self.workspace("closed")
        identifier = "c" * 32
        index = self.write_index(
            {name: {"path": str(path), "closed": True, "operation": "close"}},
            {identifier: self.terminal_record(name)})
        before = index.read_bytes()
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertEqual(report["sessions"], [])
        self.assertEqual(report["terminals"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.blocks(report))
        self.assertEqual(index.read_bytes(), before)

        legacy = '{"version": 2, "workspaces": {}, "terminals": {}}'
        index.write_text(legacy)
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(index) in item for item in report["evidence"]), report)
        self.assertTrue(report["index_legacy"])
        manager_app = self.app()
        manager_app.zellij_env = lambda make=True: {"ZELLIJ_SOCKET_DIR": str(self.sockets)}
        manager_app.tool_command = lambda name: (_ for _ in ()).throw(AssertionError(name))
        with self.assertRaisesRegex(RuntimeError, "cannot be upgraded directly"):
            renorm_manage.Manager(manager_app).workspaces()
        self.assertEqual(index.read_text(), legacy)

    def test_live_terminal_blocks_with_closed_ui_and_exited_or_unrelated_tmux_does_not(self):
        app = self.app(MANAGED=True)
        name, path = self.workspace("closed")
        identifier = "d" * 32
        self.write_index({name: {"path": str(path), "closed": True}},
                         {identifier: self.terminal_record(name)})
        tmux = self.bind_socket(self.sockets / "tmux")
        unrelated = self.bind_socket(self.base / "other-tmux/tmux")
        self.assertTrue(unrelated)
        with patch.object(renorm_activity, "_linux_scopes",
                          return_value=(set(), set(), True, False)):
            report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.ACTIVE, report)
        self.assertEqual(report["sessions"], [])
        self.assertEqual(report["terminals"], ["private backend"])
        self.assertFalse(report["unknown"], report)
        self.assertIn("terminals: private backend", renorm_activity.activity_message(report))
        self.assertEqual(report["workspace_states"][name]["state"], renorm_activity.INACTIVE)
        self.assertFalse(report["workspace_states"][name]["terminals"])
        with patch.object(renorm_activity, "_linux_scopes",
                          return_value=(set(), {identifier}, False, False)):
            report = renorm_activity.activity(app)
        self.assertEqual(report["terminals"], ["term"])
        self.assertEqual(report["workspace_states"][name]["state"], renorm_activity.ACTIVE)
        self.assertTrue(report["workspace_states"][name]["terminals"])
        tmux.close()
        (self.sockets / "tmux").unlink()
        with patch.object(renorm_activity, "_linux_scopes",
                          return_value=(set(), set(), False, False)):
            report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertEqual(report["terminals"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.blocks(report))

    @unittest.skipUnless(renorm_platform.DARWIN, "Darwin private tmux owner records")
    def test_darwin_owner_record_live_stale_reused_pending_and_missing(self):
        app = self.real_app()
        self.write_index()
        owner = self.sockets / "tmux-owner.json"
        boot = renorm_process.boot_id()
        identity = renorm_process.process(os.getpid())
        owner.write_text(json.dumps({"boot": boot, "pid": os.getpid(), "start": identity.start}))
        before = owner.read_bytes()
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.ACTIVE, report)
        self.assertEqual(report["terminals"], ["private backend"])
        self.assertFalse(report["unknown"], report)
        self.assertEqual(owner.read_bytes(), before)

        with patch("renorm_process.boot_id", return_value="not-a-boot-uuid"):
            report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(owner) in item and "invalid" in item
                            for item in report["evidence"]), report)

        owner.write_text(json.dumps({"boot": "different", "pid": os.getpid(),
                                     "start": identity.start}))
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(owner) in item and "invalid" in item
                            for item in report["evidence"]), report)

        other_boot = "11111111-1111-4111-8111-111111111111"
        if boot.lower() == other_boot:
            other_boot = "22222222-2222-4222-8222-222222222222"
        owner.write_text(json.dumps({"boot": other_boot, "pid": os.getpid(),
                                     "start": identity.start}))
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertFalse(report["unknown"], report)

        owner.write_text(json.dumps({"boot": boot.swapcase(), "pid": os.getpid(),
                                     "start": identity.start}))
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.ACTIVE, report)
        self.assertFalse(report["unknown"], report)

        owner.write_text(json.dumps({"boot": boot, "pid": os.getpid(),
                                     "start": self.other_start(identity)}))
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertFalse(report["unknown"], report)

        owner.write_text(json.dumps({"boot": boot, "pid": os.getpid(), "start": "reused"}))
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(owner) in item and "invalid" in item
                            for item in report["evidence"]), report)

        if os.geteuid() != 0:
            owner.write_text(json.dumps({"boot": boot, "pid": os.getpid(),
                                         "start": identity.start}))
            owner.chmod(0)
            try:
                report = renorm_activity.activity(app)
            finally:
                owner.chmod(0o600)
            self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
            self.assertTrue(any(str(owner) in item and "unreadable" in item
                                for item in report["evidence"]), report)

        owner.unlink()
        owner.mkdir()
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(owner) in item and "not a regular file" in item
                            for item in report["evidence"]), report)
        owner.rmdir()
        os.mkfifo(owner)
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(owner) in item and "not a regular file" in item
                            for item in report["evidence"]), report)
        owner.unlink()
        owner.symlink_to(self.base / "missing-owner")
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(owner) in item and "symlink" in item
                            for item in report["evidence"]), report)
        owner.unlink()

        owner.write_text(json.dumps({"boot": boot, "pending": True}))
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(owner) in item and "pending" in item
                            for item in report["evidence"]), report)

        owner.write_text("{broken")
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(owner) in item for item in report["evidence"]), report)

        owner.unlink()
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertFalse(report["unknown"], report)
        self.bind_socket(self.sockets / "tmux")
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.ACTIVE, report)
        self.assertIn("private backend", report["terminals"])
        self.assertTrue(report["unknown"])
        self.assertTrue(any("no owner record" in item for item in report["evidence"]), report)

    def test_unknown_terminal_evidence_blocks_with_concrete_path(self):
        app = self.app()
        name, path = self.workspace("terminal-unknown")
        identifier = "e" * 32
        self.write_index({name: {"path": str(path)}}, {identifier: self.terminal_record(name)})
        tmux = self.sockets / "tmux"
        tmux.write_text("not a socket")
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(tmux) in item for item in report["evidence"]), report)
        self.assertEqual(report["workspace_states"][name]["state"], renorm_activity.UNKNOWN)
        self.assertTrue(report["workspace_states"][name]["terminal_unknown"])
        self.assertTrue(renorm_activity.blocks(report))

        manager_app = self.app()
        manager_app.zellij_env = lambda make=True: {"ZELLIJ_SOCKET_DIR": str(self.sockets)}
        manager_app.zellij = lambda *args, **options: (_ for _ in ()).throw(
            RuntimeError("zellij is unavailable"))
        manager_app.tool_command = lambda name: (_ for _ in ()).throw(
            RuntimeError(name + " is unavailable"))
        rows = {row["id"]: row for row in renorm_manage.Manager(manager_app).workspaces(all=True)}
        self.assertEqual(rows[name]["status"], "Unknown")
        self.assertTrue(rows[name]["active"])
        self.assertEqual(rows[name]["tasks"], "persistent terminal state unverified")

    def test_preview_resources_are_not_independent_activity_and_cleanup_is_process_based(self):
        app = self.app()
        preview_root = self.cache / "preview"
        preview_root.mkdir(mode=0o700, parents=True)
        child = self.sleeper()
        preview = preview_root / str(child.pid)
        preview.mkdir(mode=0o700)
        old = time.time() - 3600
        os.utime(preview, (old, old))
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.blocks(report))
        self.assertEqual([item["path"] for item in maintenance._stale_previews(app)], [])
        child.terminate()
        child.wait(timeout=5)
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertFalse(report["unknown"], report)
        self.assertEqual([item["path"] for item in maintenance._stale_previews(app)], [str(preview)])

        workspace_preview = (self.cache / "workspaces" / "renormterm-abc123def456"
                             / "preview" / "999999")
        workspace_preview.mkdir(mode=0o700, parents=True)
        outside = self.base / "outside"
        outside.mkdir()
        link = preview_root / "888888"
        link.symlink_to(outside)
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertFalse(report["unknown"], report)

        # A preview pane only protects while its workspace session is active.
        live = self.zellij_socket("renormterm-live")
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.ACTIVE, report)
        live.close()

    def test_manager_records_and_manager_process_are_not_activity(self):
        app = self.app()
        store = self.state / "managed"
        store.mkdir(mode=0o700)
        child = self.sleeper("renorm", "_manager")
        identity = renorm_process.process(child.pid)
        (store / "manager.json").write_text(json.dumps({
            "version": 1, "pid": child.pid, "started": time.time(),
            "session": "workspace", "pane": "terminal_1", "revision": "test"}))
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.INACTIVE, report)
        self.assertEqual(report["sessions"], [])
        self.assertEqual(report["terminals"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.blocks(report))
        self.assertTrue(identity.start)
        self.assertEqual(renorm_activity.activity_message(report), "")

    def test_workspace_listing_falls_back_to_direct_evidence_without_tools(self):
        app = self.app()
        app.zellij_env = lambda make=True: {"ZELLIJ_SOCKET_DIR": str(self.sockets)}
        app.zellij = lambda *args, **options: (_ for _ in ()).throw(
            RuntimeError("zellij is unavailable"))
        app.tool_command = lambda name: (_ for _ in ()).throw(
            RuntimeError(name + " is unavailable"))
        app.SHELL_BASELINE = "RENORM_SHELL_BASELINE"
        app.shell_baseline = lambda: "{}"
        app.terminal_env = lambda: {"PATH": os.environ.get("PATH", "")}
        attached, attached_path = self.workspace("attached")
        closed, closed_path = self.workspace("closed")
        self.write_index({attached: {"path": str(attached_path)},
                          closed: {"path": str(closed_path), "closed": True}})
        live = self.zellij_socket(attached)
        child = self.sleeper()
        identity = renorm_process.process(child.pid)
        self.write_client("f" * 32, {"project": attached, "pid": child.pid,
                                     "start": identity.start, "opened": 1})
        manager = renorm_manage.Manager(app)
        rows = {row["id"]: row for row in manager.workspaces(all=True)}
        self.assertEqual((rows[attached]["status"], rows[attached]["active"]),
                         ("Attached", True))
        self.assertEqual((rows[closed]["status"], rows[closed]["active"]),
                         ("Closed", False))
        shutil.rmtree(self.sockets / "clients" / ("f" * 32))
        rows = {row["id"]: row for row in manager.workspaces(all=True)}
        self.assertEqual((rows[attached]["status"], rows[attached]["active"]),
                         ("Detached", True))
        live.close()
        rows = {row["id"]: row for row in manager.workspaces(all=True)}
        self.assertEqual((rows[attached]["status"], rows[attached]["active"]),
                         ("Closed", False))
        self.assertEqual([row for row in manager.workspaces() if row["active"]], [])

    def test_workspace_listing_reports_detached_without_live_clients(self):
        app = self.app()
        app.zellij_env = lambda make=True: {"ZELLIJ_SOCKET_DIR": str(self.sockets)}
        app.zellij = lambda *args, **options: (_ for _ in ()).throw(
            RuntimeError("zellij is unavailable"))
        app.tool_command = lambda name: (_ for _ in ()).throw(
            RuntimeError(name + " is unavailable"))
        name, path = self.workspace("detached")
        self.write_index({name: {"path": str(path)}})
        live = self.zellij_socket(name)
        manager = renorm_manage.Manager(app)
        row = {item["id"]: item for item in manager.workspaces(all=True)}[name]
        self.assertEqual((row["status"], row["active"]), ("Detached", True))
        live.close()
        row = {item["id"]: item for item in manager.workspaces(all=True)}[name]
        self.assertEqual((row["status"], row["active"]), ("Closed", False))

    def test_workspace_listing_fallback_tracks_terminal_backend_and_unknown_state(self):
        app = self.app(MANAGED=True)
        app.zellij_env = lambda make=True: {"ZELLIJ_SOCKET_DIR": str(self.sockets)}
        app.zellij = lambda *args, **options: (_ for _ in ()).throw(
            RuntimeError("zellij is unavailable"))
        app.tool_command = lambda name: (_ for _ in ()).throw(
            RuntimeError(name + " is unavailable"))
        name, path = self.workspace("closed-terminal")
        identifier = "a" * 32
        self.write_index({name: {"path": str(path), "closed": True}},
                         {identifier: self.terminal_record(name)})
        manager = renorm_manage.Manager(app)
        with patch.object(renorm_activity, "_linux_scopes",
                          return_value=(set(), set(), False, False)):
            row = {item["id"]: item for item in manager.workspaces(all=True)}[name]
        self.assertEqual((row["status"], row["active"], row["tasks"]),
                         ("Closed", False, "persistent terminals unavailable"))
        tmux = self.bind_socket(self.sockets / "tmux")
        with patch.object(renorm_activity, "_linux_scopes",
                          return_value=(set(), set(), True, False)):
            row = {item["id"]: item for item in manager.workspaces(all=True)}[name]
        self.assertEqual((row["status"], row["active"], row["tasks"]),
                         ("Closed", True, "persistent terminals unavailable"))
        with patch.object(renorm_activity, "_linux_scopes",
                          return_value=(set(), {identifier}, True, False)):
            row = {item["id"]: item for item in manager.workspaces(all=True)}[name]
        self.assertEqual((row["status"], row["active"], row["tasks"]),
                         ("Closed", True, "persistent terminals unavailable"))
        tmux.close()
        (self.sockets / "tmux").unlink()
        with patch.object(renorm_activity, "_linux_scopes",
                          return_value=(set(), set(), False, False)):
            row = {item["id"]: item for item in manager.workspaces(all=True)}[name]
        self.assertEqual((row["status"], row["active"], row["tasks"]),
                         ("Closed", False, "persistent terminals unavailable"))
        tmux_path = self.sockets / "tmux"
        tmux_path.write_text("not a socket")
        try:
            row = {item["id"]: item for item in manager.workspaces(all=True)}[name]
        finally:
            tmux_path.unlink()
        self.assertEqual((row["status"], row["active"], row["tasks"]),
                         ("Unknown", True, "persistent terminal state unverified"))

    def test_linux_scope_classification_integrates_with_activity(self):
        name, _path = self.workspace("scoped")
        identifier = "b" * 32
        self.write_index({name: {"path": str(self.base / "projects/scoped")}},
                         {identifier: self.terminal_record(name)})
        tag = hashlib.sha256(os.fsencode(self.state)).hexdigest()[:10]
        proc = self.base / "proc"
        entries = {
            "10": f"0::/user.slice/renorm-{tag}-workspace-{name}.scope/child.scope",
            "11": f"0::/user.slice/renorm-{tag}-terminal-{identifier}.scope",
            "12": f"0::/user.slice/renorm-{tag}-backend.scope",
            "13": "0::/user.slice/unrelated.scope",
        }
        for pid, cgroup in entries.items():
            (proc / pid).mkdir(parents=True)
            (proc / pid / "cgroup").write_text(cgroup + "\n")
        app = self.app(MANAGED=True)
        with patch("renorm_linux.Path", lambda value: proc if value == "/proc" else Path(value)):
            report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.ACTIVE, report)
        self.assertEqual(report["sessions"], [name])
        self.assertEqual(report["terminals"], ["term"])
        self.assertFalse(report["unknown"], report)

        unreadable = proc / "20"
        unreadable.mkdir()
        (unreadable / "cgroup").mkdir()
        with patch("renorm_linux.Path", lambda value: proc if value == "/proc" else Path(value)):
            report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.ACTIVE, report)
        self.assertTrue(report["unknown"])
        self.assertTrue(any("/proc" in item for item in report["evidence"]), report)

    def test_activity_does_not_modify_index_or_corrupt_owned_resources(self):
        app = self.app()
        name, path = self.workspace("readonly")
        identifier = "c" * 32
        index = self.write_index({name: {"path": str(path)}},
                                 {identifier: self.terminal_record(name)})
        tmux = self.sockets / "tmux"
        tmux.write_text("not a socket")
        before = (index.read_bytes(), tmux.read_bytes(), stat.S_IMODE(index.stat().st_mode),
                  stat.S_IMODE(tmux.stat().st_mode))
        report = renorm_activity.activity(app)
        self.assertEqual(report["status"], renorm_activity.UNKNOWN, report)
        self.assertTrue(any(str(tmux) in item for item in report["evidence"]), report)
        self.assertEqual(before, (index.read_bytes(), tmux.read_bytes(),
                                  stat.S_IMODE(index.stat().st_mode),
                                  stat.S_IMODE(tmux.stat().st_mode)))


if __name__ == "__main__":
    unittest.main()
