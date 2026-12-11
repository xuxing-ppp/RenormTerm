#!/usr/bin/env python3
"""Isolated real-Zellij check for the Manager pane lifecycle.

This test reuses the installed private Zellij without writing to it.  It is
kept separate from the normal unit suite because it starts real sessions.
"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "bin"))

from renorm_test import Frontend
import renorm_config


def runtime_source():
    if value := os.environ.get("RENORM_DATA"):
        return Path(value)
    return Path.home() / ".local/share/renormterm/runtime"


def zellij_binary(source):
    return source / "tools/zellij/zellij"


@unittest.skipUnless(sys.version_info >= (3, 11), "launcher requires Python 3.11+")
class ManagerZellijTests(unittest.TestCase):
    def setUp(self):
        self.source = runtime_source()
        self.zellij = zellij_binary(self.source)
        if not self.zellij.is_file() or not os.access(self.zellij, os.X_OK):
            self.skipTest("private Zellij is not installed")
        self.directory = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.env = dict(os.environ)
        for key, sub in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                         ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                         ("XDG_CACHE_HOME", "cache"), ("XDG_RUNTIME_DIR", "run"),
                         ("TMPDIR", "tmp")):
            path = self.base / sub
            path.mkdir(parents=True, mode=0o700)
            self.env[key] = str(path)
        self.env["RENORM_PYTHON"] = sys.executable
        self.env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        data = self.base / "data/renormterm"
        data.mkdir(parents=True, mode=0o700)
        (data / "runtime").symlink_to(self.source)
        config_dir = self.base / "config/renormterm"
        config_dir.mkdir(parents=True, mode=0o700)
        config = renorm_config.Catalog(ROOT).default_config()
        (config_dir / "config.json").write_text(json.dumps(config, indent=2) + "\n")
        self.project = self.base / "project"
        self.project.mkdir(mode=0o700)
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        self.session = "renormterm-" + hashlib.sha256(
            os.fsencode(str(self.project))).hexdigest()[:12]
        store = self.base / "state/renormterm/managed"
        store.mkdir(parents=True, mode=0o700)
        (store / "index.json").write_text(json.dumps({
            "version": 2,
            "workspaces": {self.session: {"path": str(self.project)}},
            "terminals": {},
        }))
        self.entry = str(ROOT / "bin/renorm")
        self.client = None
        self.addCleanup(self.cleanup_session)

    def cleanup_session(self):
        if self.client is not None:
            self.client.cleanup()
        subprocess.run([self.entry, "_zellij", "kill-session", self.session],
                       env=self.env, text=True, capture_output=True, timeout=20)
        time.sleep(0.5)

    def cli(self, *args):
        return subprocess.run([self.entry, *args], env=self.env, text=True,
                              capture_output=True, timeout=20)

    def panes(self):
        result = self.cli("_zellij", "--session", self.session, "action",
                          "list-panes", "--all", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def clients(self):
        result = self.cli("_zellij", "--session", self.session, "action", "list-clients")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = []
        for line in result.stdout.splitlines()[1:]:
            fields = line.split()
            if len(fields) >= 2:
                rows.append({"client": fields[0], "pane": fields[1]})
        return rows

    def wait_for(self, predicate, timeout=6):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.1)
        return None

    def _open_manager(self):
        result = self.cli("_zellij", "attach", "--create-background", self.session)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("_zellij", "--session", self.session, "action", "new-pane",
                          "--cwd", str(self.project))
        self.assertEqual(result.returncode, 0, result.stderr)
        origin = self.wait_for(lambda: next(
            (pane for pane in self.panes() if not pane.get("is_plugin")), None))
        self.assertIsNotNone(origin)
        env = dict(self.env, ZELLIJ_SESSION_NAME=self.session,
                   ZELLIJ_PANE_ID=str(origin["id"]),
                   ZELLIJ_ORIGIN_PANE_ID=f"terminal_{origin['id']}")
        result = subprocess.run([self.entry, "_manager-open"], env=env, text=True,
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        manager = self.wait_for(lambda: next(
            (pane for pane in self.panes()
             if "_manager" in (pane.get("terminal_command") or "")), None))
        self.assertIsNotNone(manager)
        return f"terminal_{manager['id']}"

    def _key(self, pane, value):
        result = self.cli("_zellij", "--session", self.session, "action", "write",
                          "--pane-id", pane, str(value))
        self.assertEqual(result.returncode, 0, result.stderr)

    def _screen_text(self, pane):
        result = self.cli("_zellij", "--session", self.session, "action",
                          "dump-screen", "--pane-id", pane, "--full")
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_floating_panes_block_splits_and_hiding_restores_them(self):
        result = self.cli("_zellij", "attach", "--create-background", self.session)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.cli("_zellij", "--session", self.session, "action",
                                  "new-pane", "--cwd", str(self.project)).returncode, 0)
        self.assertEqual(self.cli("_zellij", "--session", self.session, "action",
                                  "new-pane", "--floating",
                                  "--cwd", str(self.project)).returncode, 0)
        time.sleep(0.5)
        floating = next(pane for pane in self.panes()
                        if pane.get("is_floating") and not pane.get("is_plugin"))
        tab = str(floating["tab_id"])
        blocked = self.cli("_zellij", "--session", self.session, "action",
                           "new-pane", "--direction", "right",
                           "--near-current-pane", "--", "/bin/true")
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("Cannot split a pane while floating panes are visible",
                      blocked.stderr)
        self.assertEqual(self.cli("_zellij", "--session", self.session, "action",
                                  "hide-floating-panes", "--tab-id", tab).returncode, 0)
        created = self.cli("_zellij", "--session", self.session, "action",
                           "new-pane", "--direction", "right",
                           "--near-current-pane", "--", "/bin/true")
        self.assertEqual(created.returncode, 0, created.stderr)
        self.assertRegex(created.stdout, r"terminal_\d+")
        self.assertEqual(self.cli("_zellij", "--session", self.session, "action",
                                  "show-floating-panes", "--tab-id", tab).returncode, 0)

    def test_maintenance_navigation_reaches_uninstall_without_timeout(self):
        pane = self._open_manager()
        self.assertTrue(self.wait_for(
            lambda: "RenormTerm Manager" in self._screen_text(pane), timeout=10))
        self._key(pane, ord("4"))
        self.assertTrue(self.wait_for(
            lambda: "Maintenance" in self._screen_text(pane), timeout=10))
        for _ in range(12):
            self._key(pane, 9)
            time.sleep(0.05)

        clean = False
        for _ in range(6):
            if "Review selected cleanup" in self._screen_text(pane):
                clean = True
                break
            self._key(pane, 9)
            time.sleep(0.2)
            self.wait_for(lambda: "Loading…" not in self._screen_text(pane), timeout=5)
        self.assertTrue(clean, self._screen_text(pane))

        self._key(pane, 9)
        self.assertTrue(self.wait_for(
            lambda: "Review uninstall" in self._screen_text(pane), timeout=10),
            self._screen_text(pane))
        screen = self._screen_text(pane)
        self.assertIn("Categories", screen)
        self.assertNotIn("Loading…", screen)
        self.assertNotIn("timed out", screen)

        self._key(pane, 9)
        self.assertTrue(self.wait_for(
            lambda: "Categories" not in self._screen_text(pane), timeout=5),
            self._screen_text(pane))

    def test_manager_pane_focus_duplicate_and_restore(self):
        result = self.cli("_zellij", "attach", "--create-background", self.session)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.client = Frontend([self.entry, "_zellij", "attach", self.session],
                               self.env, cwd=str(self.project))
        time.sleep(0.8)
        self.client.drain()
        self.assertFalse(self.client.exited())
        self.assertEqual(self.cli("_zellij", "--session", self.session, "action", "new-pane",
                                  "--cwd", str(self.project)).returncode, 0)
        origin = self.wait_for(lambda: next(
            (pane for pane in self.panes() if not pane.get("is_plugin")), None))
        self.assertIsNotNone(origin)
        attached = self.wait_for(lambda: self.clients() or None)
        self.assertIsNotNone(attached)
        origin_id = attached[0]["pane"]
        self.assertEqual(self.cli("_zellij", "--session", self.session, "action",
                                  "focus-pane-id", origin_id).returncode, 0)
        time.sleep(0.3)
        env = dict(self.env, ZELLIJ_SESSION_NAME=self.session,
                   ZELLIJ_PANE_ID=origin_id.removeprefix("terminal_"),
                   ZELLIJ_ORIGIN_PANE_ID=origin_id)
        result = subprocess.run([self.entry, "_manager-open"], env=env, text=True,
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        manager = self.wait_for(lambda: next(
            (pane for pane in self.panes()
             if "_manager" in (pane.get("terminal_command") or "")), None))
        self.assertIsNotNone(manager)
        manager_id = f"terminal_{manager['id']}"
        focused = self.wait_for(lambda: next(
            (row for row in self.clients() if row["pane"] == manager_id), None))
        self.assertIsNotNone(focused)
        screen = self.cli("_zellij", "--session", self.session, "action",
                          "dump-screen", "--pane-id", manager_id, "--full")
        self.assertEqual(screen.returncode, 0)
        self.assertIn("RenormTerm Manager", screen.stdout)
        second = subprocess.run([self.entry, "_manager-open"], env=env, text=True,
                                capture_output=True, timeout=20)
        self.assertEqual(second.returncode, 0, second.stderr)
        managers = [pane for pane in self.panes()
                    if "_manager" in (pane.get("terminal_command") or "")]
        self.assertEqual(len(managers), 1)
        index = json.loads((self.base / "state/renormterm/managed/index.json").read_text())
        self.assertEqual(index.get("terminals"), {})
        self.assertEqual(self.cli("_zellij", "--session", self.session, "action",
                                  "close-pane", "--pane-id", manager_id).returncode, 0)
        restored = self.wait_for(lambda: next(
            (row for row in self.clients() if row["pane"] == origin_id), None))
        self.assertIsNotNone(restored)


if __name__ == "__main__":
    unittest.main()
