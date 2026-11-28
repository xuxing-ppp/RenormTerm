#!/usr/bin/env python3
"""Contracts shared by local and CI platform checks."""

from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

import renorm_platform as host
from renorm_python import select_python
from runtime_copy import copy_runtime


class PlatformTests(unittest.TestCase):
    def test_release_assets_match_operating_system(self):
        release = json.loads((ROOT / "deps/tools.json").read_text())[host.release_target()]
        marker = "linux" if host.LINUX else "darwin"
        zellij = next(item for item in release if item["name"] == "zellij")
        self.assertIn(marker, zellij["url"])
        self.assertTrue(all(len(item["sha256"]) == 64 for item in release))

    def test_invalid_record_falls_back_to_running_python(self):
        with patch.dict(os.environ, {"RENORM_PYTHON": ""}):
            self.assertEqual(select_python("/nonexistent/python"), sys.executable)

    def test_socket_root_rejects_symlinks_and_long_darwin_paths(self):
        with TemporaryDirectory(dir="/private/tmp" if host.DARWIN else "/tmp") as folder:
            base = Path(folder)
            root = base / "renormterm"
            root.symlink_to(base, target_is_directory=True)
            with self.assertRaisesRegex(RuntimeError, "Unsafe runtime directory"):
                host.socket_root(base, base)
            if host.DARWIN:
                with patch.object(host, "runtime_base", return_value=base / "short"):
                    self.assertEqual(host.socket_root(base / ("x" * 90), base), base / "short/renormterm")

    def test_runtime_copy_rebases_links_and_keeps_installed_files_independent(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / "deployed"
            target = Path(folder) / "copy"
            source.mkdir()
            original = source / "tool"
            original.write_text("installed")
            (source / "absolute").symlink_to(original)
            (source / "relative").symlink_to("absolute")
            copy_runtime(source, target)
            (target / "relative").write_text("test")
            self.assertEqual(original.read_text(), "installed")
            self.assertEqual((target / "absolute").read_text(), "test")
            self.assertEqual((target / "relative").resolve(), (target / "tool").resolve())

    def test_runtime_copy_rejects_links_escaping_the_runtime(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / "deployed"
            target = Path(folder) / "copy"
            source.mkdir()
            outside = Path(folder) / "outside"
            outside.mkdir()
            (source / "external").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(RuntimeError, "symlink escapes"):
                copy_runtime(source, target)
            self.assertFalse(target.exists())

    def test_runtime_copy_rejects_a_wrapper_pointing_to_the_original(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / "deployed"
            commands = source / "commands"
            commands.mkdir(parents=True)
            (commands / "tool").write_text(f"exec '{source}/bin/tool' ")
            with self.assertRaisesRegex(RuntimeError, "Command wrapper refers to the installed runtime"):
                copy_runtime(source, Path(folder) / "copy")

    @unittest.skipUnless(host.DARWIN, "Darwin deployment plan")
    def test_dry_run_does_not_create_deployment_paths(self):
        with TemporaryDirectory() as folder, TemporaryDirectory() as tools:
            base = Path(folder)
            gh = Path(tools) / "gh"
            gh.write_text(
                '#!/bin/sh\n'
                'if [ "$GH_TELEMETRY" != 0 ]; then\n'
                '    mkdir -p "$XDG_STATE_HOME/gh"\n'
                '    printf "fixture\\n" > "$XDG_STATE_HOME/gh/device-id"\n'
                'fi\n'
                'printf "gh version 2.105.0\\n"\n'
            )
            gh.chmod(0o755)
            env = dict(os.environ, HOME=folder, RENORM_PYTHON=sys.executable,
                       PATH=os.pathsep.join((tools, os.environ["PATH"])), GH_TELEMETRY="1",
                       **{f"XDG_{key}_HOME": str(base / key.lower())
                          for key in ("CONFIG", "DATA", "STATE", "CACHE")})
            result = subprocess.run([sys.executable, "-B", ROOT / "bin/renorm", "install", "--dry-run"],
                                    env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"gh: {gh} -> {gh.resolve()} | gh version 2.105.0 | existing shared | compatible",
                          result.stdout)
            self.assertIn("Plan zellij: private release", result.stdout)
            self.assertEqual(list(base.iterdir()), [])

    @unittest.skipUnless(host.DARWIN, "Darwin deployment guard")
    def test_unknown_tasks_are_retained(self):
        with TemporaryDirectory(dir="/private/tmp", prefix="rt-contract.") as folder:
            base = Path(folder)
            tools = base / "bin"
            tools.mkdir()
            env = {"HOME": str(base / "home"), "PATH": str(tools), "RENORM_PYTHON": sys.executable,
                   "XDG_RUNTIME_DIR": str(base / "run"),
                   **{f"XDG_{key}_HOME": str(base / key.lower()) for key in ("CONFIG", "DATA", "STATE", "CACHE")}}
            managed = base / "state/renormterm/managed"
            managed.mkdir(mode=0o700, parents=True)
            workspace = "renormterm-" + hashlib.sha256(os.fsencode(base)).hexdigest()[:12]
            index = json.dumps({"version": 2, "workspaces": {workspace: {"path": str(base)}},
                                "terminals": {"f" * 32: {"workspace": workspace, "name": "Unknown", "created": 0}}})
            (managed / "index.json").write_text(index)
            (managed.parent / "deployment.json").write_text(json.dumps({"root": str(ROOT), "links": {}}))

            def renorm(*args):
                return subprocess.run([sys.executable, "-B", ROOT / "bin/renorm", *args],
                                      env=env, text=True, capture_output=True, stdin=subprocess.DEVNULL)

            missing = renorm("stop", str(base))
            self.assertEqual(missing.returncode, 1)
            self.assertIn("Zellij is unavailable", missing.stderr)
            self.assertEqual((managed / "index.json").read_text(), index)

            zellij = tools / "zellij"
            zellij.write_text(
                "#!/bin/sh\n"
                "case \" $* \" in\n"
                "  *' list-sessions --no-formatting '*) printf 'no active zellij sessions found\\n' ;;\n"
                "  *' action list-panes --all --json '*) printf '[]\\n' ;;\n"
                "  *) exit 99 ;;\n"
                "esac\n"
            )
            zellij.chmod(0o700)
            env["ZELLIJ_SESSION_NAME"] = workspace
            for args, message in (
                (("stop", str(base)), "interactive confirmation"),
                (("_terminal_close", "f" * 32), "Could not verify that the managed pane closed; terminal retained"),
                (("uninstall",), "task state is unverified"),
            ):
                result = renorm(*args)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertEqual((managed / "index.json").read_text(), index)

            saved = json.loads(index)
            saved["terminals"]["f" * 32].update(saved=True, exit="released")
            (managed / "index.json").write_text(json.dumps(saved))
            preview = renorm("uninstall", "--dry-run")
            self.assertEqual(preview.returncode, 0, preview.stderr)
            self.assertIn("Remove saved RenormTerm data", preview.stdout)
            self.assertTrue((managed / "index.json").is_file())
            unconfirmed = renorm("uninstall")
            self.assertEqual(unconfirmed.returncode, 1)
            self.assertIn("--confirm-remove-recovery", unconfirmed.stderr)
            result = renorm("uninstall", "--confirm-remove-recovery")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(managed.exists())

    @unittest.skipUnless(host.DARWIN, "Darwin capability status")
    def test_unsupported_is_not_a_missing_systemd_dependency(self):
        with redirect_stdout(io.StringIO()) as output:
            result = host.diagnose_processes({}, lambda: type("Fixture", (), {"machine_epoch": None})(), None)
        self.assertEqual(result, set())
        self.assertIn("Automatic terminal reclamation: unsupported", output.getvalue())


if __name__ == "__main__":
    unittest.main()
