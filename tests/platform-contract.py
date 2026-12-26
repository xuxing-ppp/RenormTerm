#!/usr/bin/env python3
"""Contracts shared by local and CI platform checks."""

import base64
from contextlib import redirect_stdout
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import struct
import sys
import termios
from tempfile import TemporaryDirectory
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

import renorm_image
import renorm_platform as host
import renorm_python
from renorm_test import Frontend
from runtime_copy import copy_runtime


class PlatformTests(unittest.TestCase):
    def test_image_preview_reads_timg_png_and_source_size(self):
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP438AAAAQBAYDFKhhdAAAAAElFTkSuQmCC"
        )
        output = (
            b"RenormTerm:5000x5000\n\x1b_Ga=T,f=100,m=1;" + base64.b64encode(png[:36])
            + b"\x1b\\\x1b_Gm=0;" + base64.b64encode(png[36:]) + b"\x1b\\\n"
        )
        result = subprocess.CompletedProcess(["timg"], 0, stdout=output, stderr=b"")
        with patch.object(renorm_image.sp, "run", return_value=result) as run:
            self.assertEqual(renorm_image.load_image("fixture.png", None), (png, (1, 1), (5000, 5000)))
        self.assertTrue(run.call_args.kwargs["capture_output"])
        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_image_preview_pty_controls(self):
        script = """
import sys, termios
sys.path.insert(0, sys.argv[1])
import renorm_image
renorm_image.load_image = lambda *_: (b"fixture", (1600, 800), (1600, 800))
previous = termios.tcgetattr(0)
renorm_image.view("fixture", None)
assert termios.tcgetattr(0) == previous
"""

        def wait(client, expected):
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                client.drain()
                if expected in client.output:
                    client.output = b""
                    return
                if client.exited():
                    break
                time.sleep(0.01)
            self.fail(f"Expected {expected!r} in preview output {client.output!r}")

        for close in (b"q", b"\x1b"):
            with self.subTest(close=close):
                client = Frontend([sys.executable, "-B", "-c", script, str(ROOT / "bin")], os.environ)
                try:
                    wait(client, b"x=0,y=0,w=1600,h=800,c=98,r=25")
                    os.write(client.fd, b"\x1b[")
                    time.sleep(0.2)
                    os.write(client.fd, b"Ax\x03\x1b[<64;3;5M")
                    wait(client, b"x=160,y=34,w=1280,h=731,c=98,r=28")
                    os.write(client.fd, b"\x1bOC")
                    wait(client, b"x=320,y=34,w=1280,h=731")
                    os.write(client.fd, b"\x1b[<65;3;5M")
                    wait(client, b"x=0,y=0,w=1600,h=800,c=98,r=25")
                    os.write(client.fd, b"+")
                    wait(client, b"x=160,y=34,w=1280,h=731")
                    os.write(client.fd, b"-")
                    wait(client, b"x=0,y=0,w=1600,h=800,c=98,r=25")
                    os.write(client.fd, b"=")
                    wait(client, b"x=160,y=34,w=1280,h=731")
                    os.write(client.fd, b"1")
                    wait(client, b"x=408,y=176,w=784,h=448;")
                    os.write(client.fd, b"0")
                    wait(client, b"x=0,y=0,w=1600,h=800,c=98,r=25")
                    fcntl.ioctl(client.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 20, 70, 0, 0))
                    wait(client, b"x=0,y=0,w=1600,h=800,c=68,r=17")
                    fcntl.ioctl(client.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 13, 100, 0, 0))
                    wait(client, b"x=0,y=0,w=1600,h=800,c=44,r=11")
                    os.write(client.fd, b"+")
                    wait(client, b"x=0,y=80,w=1600,h=640,c=55,r=11")
                    os.write(client.fd, b"\x1b[<65;3;5M")
                    wait(client, b"x=0,y=0,w=1600,h=800,c=44,r=11")
                    os.write(client.fd, close)
                    wait(client, b"\x1b[?1006l\x1b[?1000l\x1b[?1049l")
                    deadline = time.monotonic() + 4
                    while not client.exited() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertEqual(client.status, 0)
                finally:
                    client.cleanup()

    def test_lua_launcher_redirects_logs_outside_the_installation(self):
        with TemporaryDirectory() as folder:
            runtime = Path(folder) / "runtime"
            package = runtime / "mason/packages/lua-language-server"
            binary = package / "libexec/bin/lua-language-server"
            binary.parent.mkdir(parents=True)
            binary.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            binary.chmod(0o755)
            launcher = host.lua_launcher(runtime)
            launcher.write_text("old\n")
            launcher.chmod(0o755)
            host.repair_lua_launcher(runtime)
            self.assertFalse(host.needs_lua_launcher_repair(runtime))
            env = dict(os.environ, XDG_CACHE_HOME=str(Path(folder) / "cache"))
            env.pop("RENORM_CACHE", None)
            result = subprocess.run([launcher, "--version"], env=env,
                                    capture_output=True, text=True, check=True)
            cache = Path(folder) / "cache/renormterm/lua-language-server"
            self.assertEqual(result.stdout.splitlines(), [
                "--logpath=" + str(cache),
                "--metapath=" + str(cache / "meta"),
                "--version",
            ])

    def test_release_assets_match_operating_system(self):
        release = json.loads((ROOT / "deps/tools.json").read_text())[host.release_target()]
        marker = "linux" if host.LINUX else "darwin"
        zellij = next(item for item in release if item["name"] == "zellij")
        self.assertIn(marker, zellij["url"])
        self.assertTrue(all(len(item["sha256"]) == 64 for item in release))

    def test_invalid_explicit_selection_uses_maintenance_fallback_without_rewriting(self):
        with TemporaryDirectory(prefix="rt-python-contract-") as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps({"python": {
                "mode": "explicit", "path": "/nonexistent/python"}}))
            before = path.read_bytes()
            with patch.dict(os.environ, {"RENORM_PYTHON": ""}):
                resolved = renorm_python.resolve_python(config_path=path)
            self.assertTrue(resolved["fallback"])
            self.assertIn("/nonexistent/python", resolved["configured_error"])
            self.assertTrue(resolved["path"])
            self.assertEqual(path.read_bytes(), before)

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

    def test_runtime_copy_accepts_symlinked_destination_ancestors(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            real = base / "real"
            real.mkdir()
            linked = base / "linked"
            linked.symlink_to(real, target_is_directory=True)
            source = base / "deployed"
            source.mkdir()
            (source / "tool").write_text("installed")
            (source / "absolute").symlink_to(source / "tool")
            copy_runtime(source, linked / "copy")
            self.assertEqual((linked / "copy/absolute").read_text(), "installed")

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
            alias = base / "shared tools"
            alias.symlink_to(tools, target_is_directory=True)
            env = dict(os.environ, HOME=folder, RENORM_PYTHON=sys.executable,
                       PATH=str(alias), GH_TELEMETRY="1",
                       **{f"XDG_{key}_HOME": str(base / key.lower())
                          for key in ("CONFIG", "DATA", "STATE", "CACHE")})
            result = subprocess.run([sys.executable, "-B", ROOT / "bin/renorm", "manage", "install",
                                     "--dry-run", "--preset", "full", "--dep", "gh=shared",
                                     "--dep", "zellij=private"],
                                    env=env, text=True, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = [line for line in result.stdout.splitlines()
                    if line.strip().startswith("gh@gh version 2.105.0: verify Shared installation |")]
            self.assertEqual(len(rows), 1, result.stdout)
            target = Path(rows[0].partition(" | target=")[2])
            self.assertTrue(target.is_absolute(), rows[0])
            self.assertTrue(target.samefile(gh), rows[0])
            self.assertIn("zellij@", result.stdout)
            self.assertIn(": install |", result.stdout)
            self.assertIn("provider=private", result.stdout)
            self.assertIn("Additional Installations:", result.stdout)
            self.assertFalse((base / "data/renormterm").exists())
            self.assertFalse((base / "state/renormterm/deployment.json").exists())
            self.assertFalse((base / ".local/bin/renorm").exists())

    def test_legacy_recovery_index_is_rejected_without_rewriting(self):
        with TemporaryDirectory(prefix="rt-contract.") as folder:
            base = Path(folder)
            tools = base / "bin"
            tools.mkdir()
            env = {"HOME": str(base / "home"), "PATH": str(tools), "RENORM_PYTHON": sys.executable,
                   "XDG_RUNTIME_DIR": str(base / "run"),
                   **{f"XDG_{key}_HOME": str(base / key.lower()) for key in ("CONFIG", "DATA", "STATE", "CACHE")}}
            managed = base / "state/renormterm/managed"
            managed.mkdir(mode=0o700, parents=True)
            workspace = "renormterm-" + hashlib.sha256(os.fsencode(base)).hexdigest()[:12]
            terminal = "f" * 32
            index = managed / "index.json"
            index.write_text(json.dumps({
                "version": 2, "workspaces": {workspace: {"path": str(base)}},
                "terminals": {terminal: {"workspace": workspace, "name": "Unknown", "created": 0}}}))
            layout = managed / workspace / "layout.json"
            layout.parent.mkdir(mode=0o700)
            layout.write_text(json.dumps({
                "version": 3, "tabs": [["leaf", {"id": terminal}]], "files": []}))
            (managed.parent / "deployment.json").write_text(json.dumps({"root": str(ROOT), "links": {}}))
            before = (index.read_bytes(), layout.read_bytes())

            result = subprocess.run([sys.executable, "-B", ROOT / "bin/renorm", "_terminal_list"],
                                    env=env, text=True, capture_output=True, stdin=subprocess.DEVNULL,
                                    timeout=30)
            self.assertEqual(result.returncode, 1)
            self.assertIn("cannot be upgraded directly", result.stderr)
            self.assertIn("release notes", result.stderr.lower())
            self.assertEqual((index.read_bytes(), layout.read_bytes()), before)

    def test_persistent_terminal_states(self):
        def fixture(probe):
            return type("Fixture", (), {
                "machine_epoch": None,
                "app": SimpleNamespace(tool_command=probe)})()

        def status(output):
            return next(line for line in output.getvalue().splitlines()
                        if line.startswith("Persistent terminals:"))

        def workspace(output):
            return next(line for line in output.getvalue().splitlines()
                        if line.startswith("Managed workspaces:"))

        def no_probe(_name):
            raise AssertionError("tmux was probed while disabled")

        disabled = {"version": 2, "features": {"persistent_terminals": False}}
        with patch.object(host, "MANAGED", False), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(host.diagnose_processes({}, fixture(no_probe), config=disabled), set())
        self.assertEqual(status(output), "Persistent terminals: disabled")
        self.assertEqual(workspace(output), "Managed workspaces: available (normal Close)")

        enabled = {"version": 2, "features": {"persistent_terminals": True}}
        available = {"features": {"persistent_terminals": True}, "tools": {}}
        with patch.object(host, "MANAGED", False), redirect_stdout(io.StringIO()) as output:
            host.diagnose_processes({}, fixture(no_probe), config=enabled, validation=available)
        self.assertEqual(status(output), "Persistent terminals: available")
        self.assertEqual(workspace(output),
                         "Managed workspaces: available (normal Close, persistent terminals)")

        unavailable = {"features": {"persistent_terminals": False},
                       "tools": {"tmux": {"error": "tmux 3.0 is incompatible; requires >= 3.4"}}}
        with patch.object(host, "MANAGED", False), redirect_stdout(io.StringIO()) as output:
            host.diagnose_processes({}, fixture(no_probe), config=enabled, validation=unavailable)
        self.assertEqual(status(output),
                         "Persistent terminals: unavailable "
                         "(tmux 3.0 is incompatible; requires >= 3.4)")
        self.assertEqual(workspace(output), "Managed workspaces: available (normal Close)")
        self.assertNotIn("not installed", status(output))

    @unittest.skipUnless(host.DARWIN, "Darwin capability status")
    def test_unsupported_is_not_a_missing_systemd_dependency(self):
        with redirect_stdout(io.StringIO()) as output:
            fixture = type("Fixture", (), {
                "machine_epoch": None, "app": SimpleNamespace(tool_command=lambda name: name)})()
            result = host.diagnose_processes({}, fixture)
        self.assertEqual(result, set())
        self.assertIn("Persistent terminals:", output.getvalue())


if __name__ == "__main__":
    unittest.main()
