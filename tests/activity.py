#!/usr/bin/env python3
"""Direct activity evidence classification and runtime protection tests."""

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

    def bind_socket(self, path):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.path.lexists(path):
            path.unlink()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.listen(16)
        self.addCleanup(listener.close)
        return listener

    def sleeper(self, *extra):
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time; time.sleep(60)", *extra],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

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

    def test_live_zellij_socket_blocks_and_stale_or_unrelated_sockets_do_not(self):
        app = self.app()
        contract = self.sockets / "contract_version_1"
        contract.mkdir(mode=0o700)
        live = self.bind_socket(contract / "renormterm-live")
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(str(contract / "renormterm-stale"))
        stale.close()
        unrelated = self.bind_socket(self.base / "unrelated/renormterm-unrelated")
        self.assertTrue(unrelated)
        report = renorm_activity.activity(app)
        self.assertEqual(report["sessions"], ["renormterm-live"])
        self.assertFalse(report["unknown"], report)
        self.assertEqual(report["evidence"], [])
        self.assertTrue(renorm_activity.active(report))
        self.assertIn("renormterm-live", renorm_activity.activity_message(report))
        live.close()
        report = renorm_activity.activity(app)
        self.assertEqual(report["sessions"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.active(report))
        self.assertEqual(renorm_activity.activity_message(report), "")

    def test_live_client_record_uses_real_process_start_and_reused_pid_is_ignored(self):
        app = self.app()
        child = self.sleeper()
        identity = renorm_process.process(child.pid)
        clients = self.sockets / "clients"
        token = "a" * 32
        clients.mkdir(mode=0o700)
        entry = clients / token
        entry.mkdir(mode=0o700)
        record_path = entry / "client.json"
        record = {"project": "renormterm-client", "pid": child.pid,
                  "start": identity.start, "opened": time.time_ns()}
        record_path.write_text(json.dumps(record))
        report = renorm_activity.activity(app)
        self.assertEqual(report["sessions"], ["renormterm-client"])
        self.assertFalse(report["unknown"], report)
        self.assertTrue(renorm_activity.active(report))

        record_path.write_text(json.dumps(dict(record, start="reused")))
        report = renorm_activity.activity(app)
        self.assertEqual(report["sessions"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.active(report))

        child.terminate()
        child.wait(timeout=5)
        record_path.write_text(json.dumps(record))
        report = renorm_activity.activity(app)
        self.assertEqual(report["sessions"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.active(report))

    def test_corrupt_missing_and_symlinked_client_evidence_is_unknown_with_path(self):
        app = self.app()
        clients = self.sockets / "clients"
        token = "b" * 32
        clients.mkdir(mode=0o700)
        entry = clients / token
        entry.mkdir(mode=0o700)
        record_path = entry / "client.json"
        record_path.write_text("{broken")
        report = renorm_activity.activity(app)
        self.assertTrue(report["unknown"])
        self.assertTrue(any(str(record_path) in item for item in report["evidence"]), report)
        message = renorm_activity.activity_message(report)
        self.assertIn("unverified process state", message)
        self.assertIn(str(record_path), message)
        self.assertTrue(renorm_activity.active(report))

        record_path.unlink()
        report = renorm_activity.activity(app)
        self.assertTrue(report["unknown"])
        self.assertTrue(any(str(record_path) in item for item in report["evidence"]), report)

        shutil.rmtree(entry)
        outside = self.base / "outside-clients"
        outside.mkdir()
        clients.rmdir()
        clients.symlink_to(outside)
        report = renorm_activity.activity(app)
        self.assertTrue(report["unknown"])
        self.assertTrue(any(str(clients) in item for item in report["evidence"]), report)
        self.assertIn(str(clients), renorm_activity.activity_message(report))

    def test_index_operations_and_invalid_index_report_without_rewriting(self):
        app = self.app()
        name, path = self.workspace("pending")
        index = self.write_index(
            {name: {"path": str(path), "operation": "close"}},
            {})
        before = index.read_bytes()
        report = renorm_activity.activity(app)
        self.assertEqual(report["operations"], [name])
        self.assertFalse(report["unknown"], report)
        self.assertTrue(renorm_activity.active(report))
        self.assertIn("operations:", renorm_activity.activity_message(report))
        self.assertEqual(index.read_bytes(), before)

        index.write_text(json.dumps({"version": 2, "workspaces": {}, "terminals": {}}))
        legacy = index.read_bytes()
        report = renorm_activity.activity(app)
        self.assertTrue(report["unknown"])
        self.assertTrue(any(str(index) in item for item in report["evidence"]), report)
        self.assertTrue(renorm_activity.active(report))
        self.assertEqual(index.read_bytes(), legacy)

    def test_live_terminal_blocks_with_closed_ui_and_exited_or_unrelated_tmux_does_not(self):
        app = self.app()
        name, path = self.workspace("closed")
        identifier = "c" * 32
        self.write_index(
            {name: {"path": str(path), "closed": True}},
            {identifier: {"workspace": name, "name": "term", "default_name": "term",
                          "name_auto": True, "created": 1}})
        tmux = self.bind_socket(self.sockets / "tmux")
        unrelated = self.bind_socket(self.base / "other-tmux/tmux")
        self.assertTrue(unrelated)
        report = renorm_activity.activity(app)
        self.assertEqual(report["sessions"], [])
        self.assertEqual(report["terminals"], ["term"])
        self.assertFalse(report["unknown"], report)
        self.assertTrue(renorm_activity.active(report))
        message = renorm_activity.activity_message(report)
        self.assertIn("terminals: term", message)
        self.assertNotIn("sessions:", message)
        tmux.close()
        (self.sockets / "tmux").unlink()
        report = renorm_activity.activity(app)
        self.assertEqual(report["sessions"], [])
        self.assertEqual(report["terminals"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.active(report))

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
        self.assertEqual(report["terminals"], ["private backend"])
        self.assertFalse(report["unknown"], report)
        self.assertTrue(renorm_activity.active(report))
        self.assertEqual(owner.read_bytes(), before)

        owner.write_text(json.dumps({"boot": "different", "pid": os.getpid(),
                                     "start": identity.start}))
        report = renorm_activity.activity(app)
        self.assertEqual(report["terminals"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.active(report))

        owner.write_text(json.dumps({"boot": boot, "pid": os.getpid(), "start": "reused"}))
        report = renorm_activity.activity(app)
        self.assertEqual(report["terminals"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.active(report))

        owner.write_text(json.dumps({"boot": boot, "pending": True}))
        report = renorm_activity.activity(app)
        self.assertTrue(report["unknown"])
        self.assertTrue(any(str(owner) in item and "pending" in item
                            for item in report["evidence"]), report)
        self.assertTrue(renorm_activity.active(report))

        owner.write_text("{broken")
        report = renorm_activity.activity(app)
        self.assertTrue(report["unknown"])
        self.assertTrue(any(str(owner) in item for item in report["evidence"]), report)

        owner.unlink()
        live = self.bind_socket(self.sockets / "tmux")
        report = renorm_activity.activity(app)
        self.assertIn("private backend", report["terminals"])
        self.assertTrue(report["unknown"])
        self.assertTrue(any("no owner record" in item for item in report["evidence"]), report)
        live.close()
        report = renorm_activity.activity(app)
        self.assertEqual(report["terminals"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.active(report))

    def test_preview_live_ended_reused_and_workspace_resources(self):
        app = self.app()
        child = self.sleeper()
        preview_root = self.cache / "preview"
        preview_root.mkdir(mode=0o700, parents=True)
        preview = preview_root / str(child.pid)
        preview.mkdir(mode=0o700)
        report = renorm_activity.activity(app)
        self.assertEqual(report["previews"], [str(preview)])
        self.assertFalse(report["unknown"], report)
        self.assertTrue(renorm_activity.active(report))
        self.assertIn("previews: 1", renorm_activity.activity_message(report))

        old = time.time() - 3600
        os.utime(preview, (old, old))
        report = renorm_activity.activity(app)
        self.assertEqual(report["previews"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.active(report))
        os.utime(preview, None)
        report = renorm_activity.activity(app)
        self.assertEqual(report["previews"], [str(preview)])

        workspace_preview = self.cache / "workspaces" / "renormterm-abc123def456" / "preview"
        other = self.sleeper()
        workspace_preview.mkdir(mode=0o700, parents=True)
        nested = workspace_preview / str(other.pid)
        nested.mkdir(mode=0o700)
        report = renorm_activity.activity(app)
        self.assertEqual(set(report["previews"]), {str(preview), str(nested)})
        self.assertFalse(report["unknown"], report)
        child.terminate()
        child.wait(timeout=5)
        report = renorm_activity.activity(app)
        self.assertEqual(report["previews"], [str(nested)])
        self.assertTrue(renorm_activity.active(report))
        other.terminate()
        other.wait(timeout=5)
        report = renorm_activity.activity(app)
        self.assertEqual(report["previews"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.active(report))

    def test_unknown_preview_evidence_blocks_alongside_confirmed_activity(self):
        app = self.app()
        contract = self.sockets / "contract_version_1"
        contract.mkdir(mode=0o700)
        listener = self.bind_socket(contract / "renormterm-live")
        outside = self.base / "outside"
        outside.mkdir()
        workspaces = self.cache / "workspaces"
        workspaces.symlink_to(outside)
        report = renorm_activity.activity(app)
        self.assertEqual(report["sessions"], ["renormterm-live"])
        self.assertTrue(report["unknown"])
        self.assertTrue(any(str(workspaces) in item for item in report["evidence"]), report)
        message = renorm_activity.activity_message(report)
        self.assertIn("renormterm-live", message)
        self.assertIn("unverified process state", message)
        self.assertIn(str(workspaces), message)
        workspaces.unlink()

        preview_root = self.cache / "preview"
        preview_root.mkdir(mode=0o700)
        link = preview_root / "999999"
        link.symlink_to(outside)
        report = renorm_activity.activity(app)
        self.assertEqual(report["sessions"], ["renormterm-live"])
        self.assertTrue(report["unknown"])
        self.assertTrue(any(str(link) in item for item in report["evidence"]), report)
        listener.close()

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
        self.assertEqual(report["sessions"], [])
        self.assertEqual(report["terminals"], [])
        self.assertEqual(report["previews"], [])
        self.assertEqual(report["operations"], [])
        self.assertFalse(report["unknown"], report)
        self.assertFalse(renorm_activity.active(report))
        self.assertTrue(identity.start)
        self.assertEqual(renorm_activity.activity_message(report), "")

    def test_linux_scope_classification_integrates_with_activity(self):
        name, _path = self.workspace("scoped")
        identifier = "d" * 32
        self.write_index(
            {name: {"path": str(self.base / "projects/scoped")}},
            {identifier: {"workspace": name, "name": "term", "default_name": "term",
                          "name_auto": True, "created": 1}})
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
        self.assertEqual(report["sessions"], [name])
        self.assertEqual(report["terminals"], ["private backend", "term"])
        self.assertFalse(report["unknown"], report)
        self.assertTrue(renorm_activity.active(report))

        unreadable = proc / "20"
        unreadable.mkdir()
        (unreadable / "cgroup").mkdir()
        with patch("renorm_linux.Path", lambda value: proc if value == "/proc" else Path(value)):
            report = renorm_activity.activity(app)
        self.assertTrue(report["unknown"])
        self.assertTrue(any("/proc" in item for item in report["evidence"]), report)

    def test_clean_stale_previews_reuses_preview_identity(self):
        app = self.app()
        preview_root = self.cache / "preview"
        preview_root.mkdir(mode=0o700, parents=True)
        live_child = self.sleeper()
        live = preview_root / str(live_child.pid)
        live.mkdir(mode=0o700)
        dead_child = subprocess.Popen([sys.executable, "-B", "-c", "pass"])
        dead_child.wait(timeout=10)
        stale = preview_root / str(dead_child.pid)
        stale.mkdir(mode=0o700)
        items = maintenance._stale_previews(app)
        self.assertEqual([item["path"] for item in items], [str(stale)])
        live_child.terminate()
        live_child.wait(timeout=5)
        self.assertEqual(
            {item["path"] for item in maintenance._stale_previews(app)},
            {str(live), str(stale)})

    def test_activity_does_not_modify_index_owner_or_preview_resources(self):
        app = self.app()
        name, path = self.workspace("readonly")
        identifier = "e" * 32
        index = self.write_index(
            {name: {"path": str(path)}},
            {identifier: {"workspace": name, "name": "term", "default_name": "term",
                          "name_auto": True, "created": 1}})
        owner = self.sockets / "tmux-owner.json"
        owner.write_text("{broken")
        before = (index.read_bytes(), owner.read_bytes(), stat.S_IMODE(index.stat().st_mode),
                  stat.S_IMODE(owner.stat().st_mode))
        renorm_activity.activity(app)
        self.assertEqual(before, (index.read_bytes(), owner.read_bytes(),
                                  stat.S_IMODE(index.stat().st_mode),
                                  stat.S_IMODE(owner.stat().st_mode)))


if __name__ == "__main__":
    unittest.main()
