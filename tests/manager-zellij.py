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
import shutil
import sys
import time
from tempfile import TemporaryDirectory
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "bin"))

import renorm_test
from renorm_test import Frontend
from renorm_test_linux import copy_runtime
import renorm_config
import renorm_deps
import renorm_managed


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
        # Accept the established execution target so a shared Zellij is tested
        # through the same contract as the installed Private runtime.
        self.zellij = (renorm_deps.command_target(self.source, "zellij")
                       or zellij_binary(self.source))
        if not self.zellij.is_file() or not os.access(self.zellij, os.X_OK):
            self.skipTest("Zellij is not installed")
        # Keep the path short enough for Zellij's IPC socket. Under the test
        # supervisor, the run directory owns the tree, so interruption and
        # external timeout cleanup happen after the slice stops.
        owner = renorm_test.current()
        self.directory = TemporaryDirectory(
            prefix="m" if owner is not None else "rt-manager-zellij-",
            dir=str(owner) if owner is not None
            else "/private/tmp" if sys.platform == "darwin" else "/var/tmp")
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.env = dict(os.environ)
        for key, sub in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                         ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                         ("XDG_CACHE_HOME", "cache"), ("TMPDIR", "t")):
            path = self.base / sub
            path.mkdir(parents=True, mode=0o700)
            self.env[key] = str(path)
        # Keep the login's user manager reachable for systemctl while
        # RenormTerm's own sockets stay inside the disposable directory.
        run = self.base / "run"
        run.mkdir(mode=0o700)
        self.env["RENORM_ORIGINAL_XDG_RUNTIME_DIR"] = str(run)
        self.env["XDG_RUNTIME_DIR"] = os.environ.get(
            "XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        self.env["RENORM_PYTHON"] = sys.executable
        data = self.base / "data/renormterm"
        data.mkdir(parents=True, mode=0o700)
        # Copy the writable metadata and wrappers, sharing only the binaries,
        # so a startup reconciliation can never touch the real installation.
        runtime = self.base / "runtime"
        runtime.mkdir(mode=0o700)
        for entry in self.source.iterdir():
            if entry.name in ("commands", "dependencies.json"):
                continue
            (runtime / entry.name).symlink_to(entry)
        (runtime / "dependencies.json").write_text(
            (self.source / "dependencies.json").read_text())
        shutil.copytree(self.source / "commands", runtime / "commands")
        (data / "runtime").symlink_to(runtime)
        config_dir = self.base / "config/renormterm"
        config_dir.mkdir(parents=True, mode=0o700)
        config = renorm_config.Catalog(ROOT).default_config()
        real = Path.home() / ".config/renormterm/config.json"
        if real.is_file():
            overrides = (json.loads(real.read_text()).get("dependencies") or {}).get("overrides")
            config["dependencies"]["overrides"].update(overrides or {})
        # Expose only the installed Zellij wrapper target so the isolated
        # configuration agrees with the shared runtime metadata.
        self.bin = self.base / "path"
        self.bin.mkdir(mode=0o700)
        target = (renorm_deps.command_target(runtime, "zellij")
                  or zellij_binary(self.source))
        (self.bin / "zellij").symlink_to(target)
        config["dependencies"]["overrides"]["zellij"] = (
            "private" if target.is_relative_to(self.source) else "shared")
        self.env["PATH"] = f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin"
        (config_dir / "config.json").write_text(json.dumps(config, indent=2) + "\n")
        self.project = self.base / "project"
        self.project.mkdir(mode=0o700)
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        self.session = "renormterm-" + hashlib.sha256(
            os.fsencode(str(self.project))).hexdigest()[:12]
        store = self.base / "state/renormterm/managed"
        store.mkdir(parents=True, mode=0o700)
        (store / "index.json").write_text(json.dumps({
            "version": renorm_managed.INDEX_VERSION,
            "workspaces": {self.session: {"path": str(self.project)}},
            "terminals": {},
        }))
        self.entry = str(ROOT / "bin/renorm")
        self.client = None
        self.addCleanup(self.cleanup_session)

    def cleanup_session(self):
        if self.client is not None:
            self.client.cleanup()
            self.client = None
        result = subprocess.run([self.entry, "_zellij", "kill-session", self.session],
                                env=self.env, text=True, capture_output=True, timeout=20)
        kill_error = result.stderr.strip() if result.returncode else ""
        deadline = time.monotonic() + 10
        confirmed = False
        list_error = ""
        while time.monotonic() < deadline:
            listing = self.cli("_zellij", "list-sessions")
            combined = (listing.stdout + "\n" + listing.stderr).lower()
            if "no active zellij sessions found" in combined:
                confirmed = True
                break
            if listing.returncode:
                list_error = listing.stderr.strip()
            elif self.session not in listing.stdout:
                confirmed = True
                break
            time.sleep(0.1)
        if not confirmed:
            raise RuntimeError(
                f"Could not verify that test session {self.session} closed: "
                + (kill_error or list_error or "deadline expired"))

    def cli(self, *args):
        return subprocess.run([self.entry, *args], env=self.env, text=True,
                              capture_output=True, timeout=20)

    def materialize_runtime(self):
        """Replace the shared runtime alias with an isolated verified copy."""
        runtime = self.base / "data/renormterm/runtime"
        if runtime.is_symlink() or runtime.is_file():
            runtime.unlink()
        elif runtime.exists():
            shutil.rmtree(runtime)
        copy_runtime(self.source, runtime)
        return runtime

    def shared_editor(self):
        """Return a distinct, compatible test-owned Shared Neovim candidate."""
        private = renorm_deps.command_target(self.source, "nvim")
        if not private or not (self.source / "tools/nvim").is_dir():
            self.skipTest("Private Neovim is required for the Shared fixture")
        directory = self.base / "shared-nvim"
        directory.mkdir(mode=0o700, exist_ok=True)
        wrapper = directory / "nvim"
        wrapper.write_text(f'#!/bin/sh\nexec "{private}" "$@"\n')
        wrapper.chmod(0o755)
        return wrapper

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

    def wait_for_page(self, pane, text, timeout=45):
        """Wait for a page, retrying the inventory query after a UI timeout."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            screen = self._screen_text(pane)
            if text in screen:
                return True
            if "Manager operation timed out" in screen:
                self._key(pane, ord("r"))
                time.sleep(0.3)
            else:
                time.sleep(0.2)
        return False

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

    def _chars(self, pane, value):
        result = self.cli("_zellij", "--session", self.session, "action",
                          "write-chars", "--pane-id", pane, value)
        self.assertEqual(result.returncode, 0, result.stderr)

    @staticmethod
    def _selected(screen):
        lines = screen.splitlines()
        for index, line in enumerate(lines):
            if not line.lstrip().startswith("›"):
                continue
            row = [line]
            if index + 1 < len(lines):
                following = lines[index + 1]
                if following.strip() and not following.lstrip().startswith("›"):
                    row.append(following)
            return "\n".join(row)
        return ""

    def test_find_duplicates_navigation_and_provider_validation(self):
        shared = self.bin / "nvim"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text("#!/bin/sh\ncase \"$1\" in --version) printf 'NVIM v0.13.0\\n';; "
                          "*) exit 0;; esac\n")
        shared.chmod(0o755)
        pane = self._open_manager()
        self.assertTrue(self.wait_for(
            lambda: "RenormTerm Manager" in self._screen_text(pane), timeout=10))
        self._key(pane, ord("4"))
        self.assertTrue(self.wait_for(
            lambda: "Diagnostics" in self._screen_text(pane), timeout=10))
        self._key(pane, 9)
        time.sleep(0.2)
        self.assertTrue(self.wait_for_page(pane, "Find Duplicates"))
        self.assertTrue(self.wait_for_page(pane, "Validate candidates"))
        first = self._selected(self._screen_text(pane))
        self.assertIn("nvim", first)
        self._key(pane, 106)  # j
        time.sleep(0.2)
        second = self._selected(self._screen_text(pane))
        self.assertNotEqual(second, first)
        self._chars(pane, "\x1b[F")  # End reaches the Validate action
        time.sleep(0.2)
        self.assertIn("Validate candidates", self._selected(self._screen_text(pane)))
        self._chars(pane, "\x1b[H")  # Home
        time.sleep(0.2)
        self.assertEqual(self._selected(self._screen_text(pane)), first)
        self._chars(pane, "\x1b[<65;10;10M")  # wheel down
        time.sleep(0.2)
        self.assertNotEqual(self._selected(self._screen_text(pane)), first)
        self._chars(pane, "\x1b[<64;10;10M")  # wheel up
        time.sleep(0.2)
        self.assertEqual(self._selected(self._screen_text(pane)), first)
        self._chars(pane, "\x1b[F")
        time.sleep(0.2)
        self.assertIn("Validate candidates", self._selected(self._screen_text(pane)))
        self._key(pane, 13)  # Enter validates
        self.assertTrue(self.wait_for(
            lambda: "Candidate validation finished" in self._screen_text(pane),
            timeout=10))
        self.assertIn("Compatible", self._screen_text(pane))
        # Select a candidate row, open its details, and verify returning preserves rows.
        self._chars(pane, "\x1b[H")
        time.sleep(0.2)
        selected = self._selected(self._screen_text(pane))
        self.assertIn("nvim", selected)
        self._key(pane, 13)
        self.assertTrue(self.wait_for(
            lambda: "Installed Providers" in self._screen_text(pane), timeout=10))
        self._key(pane, 27)
        self.assertTrue(self.wait_for(
            lambda: "Validate candidates" in self._screen_text(pane), timeout=10))
        self.assertEqual(self._selected(self._screen_text(pane)), selected)

    def test_package_details_validate_providers_starts_and_finishes(self):
        pane = self._open_manager()
        self.assertTrue(self.wait_for(
            lambda: "RenormTerm Manager" in self._screen_text(pane), timeout=10))
        self._key(pane, ord("3"))
        self.assertTrue(self.wait_for_page(pane, "Package"))
        self._key(pane, ord("/"))
        time.sleep(0.2)
        self._chars(pane, "zellij")
        time.sleep(0.2)
        self._key(pane, 13)
        time.sleep(0.4)
        self._key(pane, 13)
        self.assertTrue(self.wait_for_page(pane, "Provider Validation"))
        for _ in range(40):
            if "Validate providers" in self._selected(self._screen_text(pane)):
                break
            self._key(pane, ord("j"))
            time.sleep(0.1)
        else:
            self.fail("Package Details did not expose Validate providers")
        self._key(pane, 13)
        self.assertTrue(self.wait_for(
            lambda: "Validating " in self._screen_text(pane)
            or "Candidate validation finished" in self._screen_text(pane), timeout=10))
        self.assertTrue(self.wait_for(
            lambda: "Candidate validation finished" in self._screen_text(pane), timeout=20))
        self.assertIn("Compatible", self._screen_text(pane))
        self.assertNotIn("Validating 0/", self._screen_text(pane))

    def test_workspace_launches_across_private_and_shared_switches(self):
        runtime = self.materialize_runtime()
        shared = self.shared_editor().resolve()
        private = (runtime / "tools/nvim").resolve()
        self.assertFalse(shared.is_relative_to(private))
        env = dict(self.env, PATH=f"{self.bin}:{os.environ.get('PATH', '')}")
        config_path = self.base / "config/renormterm/config.json"

        def policy(value):
            config = json.loads(config_path.read_text())
            config["dependencies"]["overrides"]["nvim"] = value
            config_path.write_text(json.dumps(config, indent=2) + "\n")

        def stop():
            self.cli("_zellij", "kill-session", self.session)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if self.session not in self.cli("_zellij", "list-sessions").stdout:
                    return
                time.sleep(0.2)
            self.fail("project session did not close")

        def launch(label):
            client = Frontend([self.entry, str(self.project)], env, cwd=str(self.project))
            try:
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    client.drain()
                    self.assertFalse(client.exited(), f"{label}: launcher exited: {client.output[-2000:]!r}")
                    try:
                        panes = self.panes()
                    except (AssertionError, ValueError):
                        panes = []
                    if any("_edit" in (pane.get("terminal_command") or "")
                           for pane in panes if not pane.get("is_plugin")):
                        return
                    time.sleep(0.2)
                self.fail(f"{label}: workspace did not initialize: {client.output[-2000:]!r}")
            finally:
                client.cleanup()
                stop()

        def launch_blocked(label, marker):
            client = Frontend([self.entry, str(self.project)], env, cwd=str(self.project))
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    client.drain()
                    if marker in client.output:
                        return
                    if client.exited():
                        self.fail(f"{label}: unexpected exit: {client.output[-2000:]!r}")
                    time.sleep(0.2)
                self.fail(f"{label}: workspace was not blocked: {client.output[-2000:]!r}")
            finally:
                client.cleanup()
                stop()

        target = lambda: Path(renorm_deps.command_target(runtime, "nvim")).resolve()
        policy("private")
        launch("private")
        self.assertTrue(target().is_relative_to(private))
        (self.bin / "nvim").symlink_to(shared)
        policy("shared")
        launch_blocked("unactivated shared",
                       b"activation is pending for the configured provider")
        self.assertTrue(target().is_relative_to(private))
        switch = self.cli("manage", "install", "--local", "--dep", "nvim=shared",
                          "--pilot")
        self.assertEqual(switch.returncode, 0, switch.stdout + switch.stderr)
        launch("shared")
        self.assertEqual(target(), shared)
        self.assertFalse(target().is_relative_to(private))
        before = (runtime / "tools/nvim").stat().st_mtime_ns
        (self.bin / "nvim").unlink()
        (self.bin / "nvim").write_text(
            "#!/bin/sh\ncase \"$*\" in *--headless*) exit 1;; "
            "--version) printf 'NVIM v0.12.6\\n';; *) exit 0;; esac\n")
        (self.bin / "nvim").chmod(0o755)
        launch_blocked("incompatible shared", b"nvim:")
        self.assertEqual(json.loads(config_path.read_text())["dependencies"]
                         ["overrides"]["nvim"], "shared")
        self.assertEqual(Path(renorm_deps.command_target(runtime, "nvim")).resolve(),
                         (self.bin / "nvim").resolve())
        (self.bin / "nvim").unlink()
        (self.bin / "nvim").symlink_to(shared)
        launch("restored")
        self.assertEqual(target(), shared)
        switch = self.cli("manage", "install", "--local", "--dep", "nvim=private",
                          "--pilot")
        self.assertEqual(switch.returncode, 0, switch.stdout + switch.stderr)
        policy("private")
        launch("private")
        self.assertTrue(target().is_relative_to(private))
        self.assertEqual((runtime / "tools/nvim").stat().st_mtime_ns, before)

    def test_isolated_operations_do_not_modify_real_runtime(self):
        real = self.source
        files = [real / "dependencies.json"] + sorted(
            path for path in (real / "commands").iterdir()
            if path.is_file() and not path.is_symlink())
        before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
        pane = self._open_manager()
        self.assertTrue(self.wait_for(
            lambda: "RenormTerm Manager" in self._screen_text(pane), timeout=10))
        self.cli("_zellij", "kill-session", self.session)
        after = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
        self.assertEqual(before, after)

    def test_unrecoverable_shared_dependency_opens_manager_before_session(self):
        from renorm_test import Frontend
        runtime = self.materialize_runtime()
        if not (runtime / "tools/nvim").is_dir():
            self.skipTest("private Neovim is required")
        (self.bin / "nvim").write_text(
            "#!/bin/sh\ncase \"$*\" in *--headless*) exit 1;; "
            "--version) printf 'NVIM v0.12.6\\n';; *) exit 0;; esac\n")
        (self.bin / "nvim").chmod(0o755)
        config_path = self.base / "config/renormterm/config.json"
        config = json.loads(config_path.read_text())
        config["dependencies"]["overrides"]["nvim"] = "shared"
        config_path.write_text(json.dumps(config, indent=2) + "\n")
        env = dict(self.env, PATH=f"{self.bin}:{os.environ.get('PATH', '')}")
        client = Frontend([self.entry, str(self.project)], env, cwd=str(self.project))
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                client.drain()
                if b"RenormTerm Manager" in client.output:
                    break
                self.assertFalse(client.exited(), client.output[-2000:])
                time.sleep(0.2)
            else:
                self.fail(client.output[-2000:])
        finally:
            client.cleanup()
        self.assertNotIn(self.session, self.cli("_zellij", "list-sessions").stdout)

    def test_optional_dependency_unavailable_degrades_without_blocking_workspace(self):
        from renorm_test import Frontend
        runtime = self.materialize_runtime()
        if not (runtime / "tools/termpdf").is_dir():
            self.skipTest("private termpdf is required")
        shutil.rmtree(runtime / "tools/termpdf")
        config_path = self.base / "config/renormterm/config.json"
        config = json.loads(config_path.read_text())
        config["features"]["pdf_preview"] = True
        config["preset"] = "custom"
        config["dependencies"]["overrides"]["termpdf"] = "private"
        config_path.write_text(json.dumps(config, indent=2) + "\n")
        env = dict(self.env, PATH=f"{self.bin}:{os.environ.get('PATH', '')}")
        client = Frontend([self.entry, str(self.project)], env, cwd=str(self.project))
        try:
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                client.drain()
                self.assertFalse(client.exited(), client.output[-2000:])
                try:
                    panes = self.panes()
                except (AssertionError, ValueError):
                    panes = []
                if any("_edit" in (pane.get("terminal_command") or "")
                       for pane in panes if not pane.get("is_plugin")):
                    break
                time.sleep(0.2)
            else:
                self.fail(client.output[-2000:])
        finally:
            client.cleanup()
            self.cli("_zellij", "kill-session", self.session)
        records = [json.loads(path.read_text()) for path in
                   (self.base / "state/renormterm/validation").glob("*.json")]
        status = next(item for item in records if item.get("command") == "workspace")
        self.assertEqual(status["status"], "ok")
        self.assertFalse(status["features"]["pdf_preview"])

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

    def test_maintenance_navigation_reaches_installation_without_timeout(self):
        pane = self._open_manager()
        self.assertTrue(self.wait_for(
            lambda: "RenormTerm Manager" in self._screen_text(pane), timeout=10))
        self._key(pane, ord("4"))
        self.assertTrue(self.wait_for(
            lambda: "Diagnostics" in self._screen_text(pane), timeout=10))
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
            lambda: "Application Lifecycle" in self._screen_text(pane), timeout=10),
            self._screen_text(pane))
        screen = self._screen_text(pane)
        # Installation is a static information page pointing at the authoritative
        # external-terminal commands instead of running them inside a workspace.
        self.assertIn("renorm manage upgrade --version VERSION", screen)
        self.assertIn("renorm manage uninstall --keep-config", screen)
        self.assertNotIn("Loading…", screen)
        self.assertNotIn("timed out", screen)

        self._key(pane, 9)
        self.assertTrue(self.wait_for(
            lambda: "Application Lifecycle" not in self._screen_text(pane), timeout=5),
            self._screen_text(pane))

    def test_settings_pane_focus_duplicate_and_close(self):
        result = self.cli("_zellij", "attach", "--create-background", self.session)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.client = Frontend([self.entry, "_zellij", "attach", self.session],
                               self.env, cwd=str(self.project))
        time.sleep(0.8)
        self.client.drain()
        self.assertEqual(self.cli("_zellij", "--session", self.session, "action", "new-pane",
                                  "--cwd", str(self.project)).returncode, 0)
        origin = self.wait_for(lambda: next(
            (pane for pane in self.panes() if not pane.get("is_plugin")), None))
        self.assertIsNotNone(origin)
        attached = self.wait_for(lambda: self.clients() or None)
        self.assertIsNotNone(attached)
        origin_id = attached[0]["pane"]
        env = dict(self.env, ZELLIJ_SESSION_NAME=self.session,
                   ZELLIJ_PANE_ID=origin_id.removeprefix("terminal_"),
                   ZELLIJ_ORIGIN_PANE_ID=origin_id)
        result = subprocess.run([self.entry, "_settings-open"], env=env, text=True,
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        settings = self.wait_for(lambda: next(
            (pane for pane in self.panes()
             if "_settings" in (pane.get("terminal_command") or "")), None))
        self.assertIsNotNone(settings)
        settings_id = f"terminal_{settings['id']}"
        time.sleep(0.8)
        screen = self.cli("_zellij", "--session", self.session, "action",
                          "dump-screen", "--pane-id", settings_id, "--full")
        self.assertEqual(screen.returncode, 0)
        self.assertIn("RenormTerm Settings", screen.stdout)
        second = subprocess.run([self.entry, "_settings-open"], env=env, text=True,
                                capture_output=True, timeout=20)
        self.assertEqual(second.returncode, 0, second.stderr)
        panes = [pane for pane in self.panes()
                 if "_settings" in (pane.get("terminal_command") or "")]
        self.assertEqual(len(panes), 1)
        result = subprocess.run([self.entry, "_manager-open"], env=env, text=True,
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        manager = self.wait_for(lambda: next(
            (pane for pane in self.panes()
             if "_manager" in (pane.get("terminal_command") or "")), None))
        self.assertIsNotNone(manager)
        manager_id = f"terminal_{manager['id']}"
        self.assertEqual(self.cli("_zellij", "--session", self.session, "action",
                                  "close-pane", "--pane-id", settings_id).returncode, 0)
        self.assertTrue(self.wait_for(lambda: any(
            pane.get("id") == manager["id"] for pane in self.panes())))
        result = subprocess.run([self.entry, "_settings-open"], env=env, text=True,
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        settings = self.wait_for(lambda: next(
            (pane for pane in self.panes()
             if "_settings" in (pane.get("terminal_command") or "")), None))
        self.assertIsNotNone(settings)
        self.assertEqual(self.cli("_zellij", "--session", self.session, "action",
                                  "close-pane", "--pane-id", manager_id).returncode, 0)
        self.assertTrue(self.wait_for(lambda: any(
            pane.get("id") == settings["id"] for pane in self.panes())))
        settings_id = f"terminal_{settings['id']}"
        for key in (27, 106, 13, 27, 113):
            self.assertEqual(self.cli("_zellij", "--session", self.session, "action",
                                      "write", "--pane-id", settings_id, str(key)).returncode, 0)
            time.sleep(0.2)
            if key == 27:
                self.assertTrue(any(pane.get("id") == settings["id"]
                                    for pane in self.panes()))
        self.assertTrue(self.wait_for(lambda: not any(
            pane.get("id") == settings["id"] for pane in self.panes())))
        restored = self.wait_for(lambda: next(
            (row for row in self.clients() if row["pane"] == origin_id), None))
        self.assertIsNotNone(restored)
        self.assertEqual([pane for pane in self.panes()
                          if "_settings" in (pane.get("terminal_command") or "")], [])
        store = self.base / "state/renormterm/managed"
        self.assertEqual(list(store.glob("settings*.json")), [])

    def test_manager_pane_focus_duplicate_and_restore(self):
        result = self.cli("_zellij", "attach", "--create-background", self.session)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.client = Frontend([self.entry, "_zellij", "attach", self.session],
                               self.env, cwd=str(self.project))
        self.assertTrue(self.wait_for(lambda: self.clients() or None))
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
        self.assertTrue(self.wait_for(
            lambda: "RenormTerm Manager" in self._screen_text(manager_id), timeout=10))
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


def main():
    # Reuse the existing supervisor so interruption also stops test-owned
    # Zellij servers and pane processes on Linux.
    if sys.platform.startswith("linux") and renorm_test.current() is None:
        raise SystemExit(renorm_test.supervise(
            sys.executable, "-B", str(Path(__file__).resolve())))
    unittest.main()


if __name__ == "__main__":
    main()
