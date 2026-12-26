#!/usr/bin/env python3
"""Startup and maintenance share the existing exclusive maintenance lock."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "bin"))

import refactor_isolation as isolation
import refactor_lock as fixture
import renorm_activity
import renorm_config
import renorm_maintenance
from renorm_manage import Manager


class StartupLockTests(unittest.TestCase):
    def setUp(self):
        self.layout_context = isolation.isolated_environment(prefix="rt-startup-lock-")
        self.layout = self.layout_context.__enter__()
        self.addCleanup(self.layout_context.__exit__, None, None, None)
        self.tools = fixture.make_tools(self.layout.root / "tools")
        self.addCleanup(fixture.stop_tool_servers, self.layout,
                       kill=True, unlink=True)
        self.app = fixture.make_app(self.layout, self.tools)
        self.manager = fixture.manager_for(self.app)
        self.project = self.layout.home / "project"
        self.project.mkdir(parents=True)
        self.name = Manager.workspace_name(str(self.project))

    def write_index(self, terminals=None):
        store = self.layout.state / "renormterm/managed"
        store.mkdir(mode=0o700, parents=True, exist_ok=True)
        (store / "index.json").write_text(json.dumps({
            "version": 3,
            "workspaces": {self.name: {"path": str(self.project)}},
            "terminals": terminals or {},
        }))

    def child(self, body, *, timeout=15, **extra):
        return fixture.run_child(
            fixture.CHILD_PRELUDE + body, self.layout, self.tools,
            timeout=timeout, **extra)

    def test_startup_waits_for_maintenance_and_reads_new_state(self):
        state_file = self.layout.root / "state.txt"
        state_file.write_text("old")
        acquired = self.layout.root / "acquired"
        release = self.layout.root / "release"
        observed = self.layout.root / "observed.txt"
        maintenance_script = fixture.CHILD_PRELUDE + """
import time
import renorm_maintenance

app = fixture.make_app(layout, tools)
with renorm_maintenance.locked(app):
    (layout.root / "acquired").write_text("1")
    (layout.root / "state.txt").write_text("new")
    deadline = time.time() + 10
    while not (layout.root / "release").exists() and time.time() < deadline:
        time.sleep(0.01)
"""
        startup_script = fixture.CHILD_PRELUDE + """
import renorm_manage

def validate(command):
    (layout.root / "observed.txt").write_text((layout.root / "state.txt").read_text())

app = fixture.make_app(layout, tools, startup_validation=validate)
manager = fixture.manager_for(app)
manager.frontend = lambda name: 0
os.environ.pop("ZELLIJ", None)
os.environ.pop("TMUX", None)
(layout.root / "startup-started").write_text("1")
manager.open(str(layout.home / "project"))
"""
        env = fixture.child_env(self.layout, self.tools)
        with isolation.owned_process(
                [sys.executable, "-B", "-c", maintenance_script], env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE) as maintenance:
            self.assertTrue(isolation.wait_until(acquired.exists))
            with isolation.owned_process(
                    [sys.executable, "-B", "-c", startup_script], env,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE) as startup:
                try:
                    self.assertTrue(isolation.wait_until(
                        (self.layout.root / "startup-started").exists))
                    time.sleep(0.25)
                    self.assertIsNone(startup.poll())
                    self.assertFalse(observed.exists(),
                                     "startup planned before maintenance released the lock")
                    self.assertFalse(
                        (self.layout.state / "renormterm/managed/index.json").exists())
                    self.assertFalse(
                        (self.layout.state / "renormterm/fake-tools/attach-started").exists())
                    release.write_text("1")
                    _, maintenance_error = maintenance.communicate(timeout=10)
                    self.assertEqual(maintenance.returncode, 0,
                                     maintenance_error.decode("utf-8", "replace"))
                    _, startup_error = startup.communicate(timeout=10)
                    self.assertEqual(startup.returncode, 0,
                                     startup_error.decode("utf-8", "replace"))
                finally:
                    release.write_text("1")
        self.assertEqual(observed.read_text(), "new")
        index = json.loads(
            (self.layout.state / "renormterm/managed/index.json").read_text())
        self.assertIn(self.name, index["workspaces"])

    def test_workspace_startup_holds_lock_until_evidence_is_visible(self):
        self.write_index()
        startup_script = fixture.CHILD_PRELUDE + """
def validate(command):
    (layout.root / "validation").write_text("1")

app = fixture.make_app(layout, tools, startup_validation=validate)
manager = fixture.manager_for(app)
manager.ensure_ui(os.environ["WORKSPACE_NAME"])
"""
        maintenance_script = fixture.CHILD_PRELUDE + """
import renorm_activity
import renorm_maintenance

app = fixture.make_app(layout, tools)
with renorm_maintenance.locked(app):
    report = renorm_activity.activity(app)
    (layout.root / "maintenance.json").write_text(json.dumps({
        "status": report["status"], "sessions": report["sessions"],
        "terminals": report["terminals"], "blocks": renorm_activity.blocks(report),
    }))
"""
        env = fixture.child_env(
            self.layout, self.tools, WORKSPACE_NAME=self.name, FAKE_SERVER_DELAY="0.5")
        with isolation.owned_process(
                [sys.executable, "-B", "-c", startup_script], env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE) as startup:
            attach = self.layout.state / "renormterm/fake-tools/attach-started"
            self.assertTrue(isolation.wait_until(attach.exists))
            with isolation.owned_process(
                    [sys.executable, "-B", "-c", maintenance_script], env) as maintenance:
                result = self.layout.root / "maintenance.json"
                time.sleep(0.15)
                self.assertIsNone(maintenance.poll(),
                                  "maintenance passed the startup lock before release")
                self.assertFalse(result.exists())
                _, startup_error = startup.communicate(timeout=10)
                self.assertEqual(startup.returncode, 0,
                                 startup_error.decode("utf-8", "replace"))
                self.assertEqual(maintenance.wait(timeout=10), 0)
        report = json.loads(result.read_text())
        self.assertEqual(report["status"], "active", report)
        self.assertIn(self.name, report["sessions"])
        self.assertTrue(report["blocks"])

    def test_standalone_browse_waits_for_maintenance_and_registers_until_exit(self):
        config = renorm_config.Catalog(ROOT).default_config()
        config["dependencies"]["providers"]["nvim"] = "shared"
        renorm_config.save(self.app, config)
        nvim = self.layout.bin / "nvim"
        nvim.write_text("""#!/bin/sh
case "$1" in
    --version) echo 'NVIM v0.13.0' ;;
    --headless) exit 0 ;;
    -u) echo ready > "$HOME/ready"
        while [ ! -e "$HOME/release" ]; do /bin/sleep 0.05; done ;;
    *) exit 1 ;;
esac
""")
        nvim.chmod(0o755)
        ready = self.layout.home / "ready"
        plan = self.app.STATE / "execution-plan.json"
        env = dict(self.layout.env, PATH=str(self.layout.bin) + os.pathsep + os.defpath)
        argv = [ROOT / "bin/renorm", "_browse", self.layout.home / "selection", self.project]
        from contextlib import ExitStack
        with ExitStack() as lifetime:
            with renorm_maintenance.locked(self.app):
                process = lifetime.enter_context(isolation.owned_process(
                    argv, env, stderr=subprocess.PIPE))
                time.sleep(0.4)
                self.assertFalse(plan.exists())
                self.assertIsNone(process.poll())
            self.assertTrue(isolation.wait_until(
                lambda: ready.exists() or process.poll() is not None, timeout=15))
            if process.poll() is not None:
                self.fail(process.stderr.read().decode())
            with renorm_maintenance.locked(self.app):
                self.assertTrue(plan.is_file())
                self.assertEqual(renorm_activity.activity(self.app)["status"], "active")
            (self.layout.home / "release").touch()
            self.assertEqual(process.wait(timeout=5), 0)
            process.stderr.close()
        self.assertEqual(renorm_activity.activity(self.app)["status"], "inactive")
        self.assertFalse(list((self.app.sockets / "clients").iterdir()))

    def test_new_terminal_uses_the_same_startup_lock(self):
        self.write_index()
        startup_script = fixture.CHILD_PRELUDE + """
app = fixture.make_app(layout, tools)
manager = fixture.manager_for(app)
print(manager.new_terminal(os.environ["WORKSPACE_NAME"], "", "/bin/sh"))
"""
        maintenance_script = fixture.CHILD_PRELUDE + """
import renorm_activity
import renorm_maintenance

app = fixture.make_app(layout, tools)
with renorm_maintenance.locked(app):
    report = renorm_activity.activity(app)
    (layout.root / "maintenance.json").write_text(json.dumps({
        "status": report["status"], "terminals": report["terminals"],
        "blocks": renorm_activity.blocks(report),
    }))
"""
        env = fixture.child_env(
            self.layout, self.tools, WORKSPACE_NAME=self.name, FAKE_SERVER_DELAY="0.4")
        with isolation.owned_process(
                [sys.executable, "-B", "-c", startup_script], env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE) as startup:
            marker = self.layout.state / "renormterm/fake-tools/tmux-started"
            self.assertTrue(isolation.wait_until(marker.exists))
            with isolation.owned_process(
                    [sys.executable, "-B", "-c", maintenance_script], env) as maintenance:
                result = self.layout.root / "maintenance.json"
                time.sleep(0.15)
                self.assertIsNone(maintenance.poll(),
                                  "terminal creation released the shared lock early")
                self.assertFalse(result.exists())
                output, startup_error = startup.communicate(timeout=10)
                self.assertEqual(startup.returncode, 0,
                                 startup_error.decode("utf-8", "replace"))
                self.assertRegex(output.strip().decode(), r"^[0-9a-f]{32}$")
                self.assertEqual(maintenance.wait(timeout=10), 0)
        report = json.loads(result.read_text())
        self.assertEqual(report["status"], "active", report)
        self.assertTrue(report["blocks"])
        identifier = output.strip().decode()
        index = json.loads(
            (self.layout.state / "renormterm/managed/index.json").read_text())
        self.assertIn(identifier, index["terminals"])
        fixture.stop_tool_servers(self.layout, kill=True, unlink=False)
        self.assertFalse(renorm_activity.blocks(renorm_activity.activity(self.app)))

    def test_startup_helpers_do_not_reacquire_the_maintenance_lock(self):
        self.write_index()
        script = fixture.CHILD_PRELUDE + """
import renorm_manage
import renorm_maintenance

def forbidden(*args, **kwargs):
    raise AssertionError("startup reacquired the maintenance lock")

renorm_maintenance.locked = forbidden
app = fixture.make_app(layout, tools)
manager = fixture.manager_for(app)
manager.ensure_ui(os.environ["WORKSPACE_NAME"])
manager.new_terminal(os.environ["WORKSPACE_NAME"], "", "/bin/sh")
manager.frontend = lambda name: 0
os.environ.pop("ZELLIJ", None)
os.environ.pop("TMUX", None)
second = layout.home / "second"
second.mkdir()
manager.open(str(second))
print("ok")
"""
        result = self.child(script, timeout=10, WORKSPACE_NAME=self.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_crash_after_workspace_child_creation_blocks_until_evidence_ends(self):
        script = fixture.CHILD_PRELUDE + """
app = fixture.make_app(layout, tools)
manager = fixture.manager_for(app)
name = manager.project_for(str(layout.home / "project"), opening=True)

manager.print_startup_summary = lambda: os._exit(91)
manager.ensure_ui(name)
"""
        result = self.child(script, timeout=10)
        self.assertEqual(result.returncode, 91, result.stderr)
        self.assertTrue(isolation.wait_until(
            lambda: renorm_activity.activity(self.app)["status"] == "active"))
        with renorm_maintenance.locked(self.app):
            report = renorm_activity.activity(self.app)
            self.assertEqual(report["status"], "active", report)
            self.assertIn(self.name, report["sessions"])
            self.assertTrue(renorm_activity.blocks(report))
        fixture.stop_tool_servers(self.layout, kill=True, unlink=False)
        report = renorm_activity.activity(self.app)
        self.assertEqual(report["status"], "inactive", report)
        self.assertFalse(renorm_activity.blocks(report))

    def test_crash_after_terminal_child_creation_blocks_until_evidence_ends(self):
        self.write_index()
        script = fixture.CHILD_PRELUDE + """
app = fixture.make_app(layout, tools)
manager = fixture.manager_for(app)

def crash(data):
    os._exit(92)

manager.write_index = crash
manager.new_terminal(os.environ["WORKSPACE_NAME"], "", "/bin/sh")
"""
        result = self.child(script, timeout=10, WORKSPACE_NAME=self.name)
        self.assertEqual(result.returncode, 92, result.stderr)
        index = json.loads(
            (self.layout.state / "renormterm/managed/index.json").read_text())
        self.assertEqual(index["terminals"], {})
        self.assertTrue(isolation.wait_until(
            lambda: renorm_activity.activity(self.app)["status"] == "active"))
        with renorm_maintenance.locked(self.app):
            report = renorm_activity.activity(self.app)
            self.assertEqual(report["status"], "active", report)
            self.assertTrue(renorm_activity.blocks(report))
        fixture.stop_tool_servers(self.layout, kill=True, unlink=False)
        report = renorm_activity.activity(self.app)
        self.assertEqual(report["status"], "inactive", report)
        self.assertFalse(renorm_activity.blocks(report))

    def test_terminal_and_workspace_evidence_release_locks_after_process_exit(self):
        self.write_index()
        # Startup itself must not leave a persistent marker blocking maintenance.
        self.manager.ensure_ui(self.name)
        self.assertTrue(renorm_activity.blocks(renorm_activity.activity(self.app)))
        fixture.stop_tool_servers(self.layout, kill=True, unlink=False)
        self.assertFalse(renorm_activity.blocks(renorm_activity.activity(self.app)))
        with renorm_maintenance.locked(self.app):
            self.assertEqual(renorm_activity.activity(self.app)["status"], "inactive")


if __name__ == "__main__":
    unittest.main()
