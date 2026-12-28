#!/usr/bin/env python3
"""Release reproducibility and isolated application registration."""

from contextlib import nullcontext, redirect_stderr, redirect_stdout
import gzip
import importlib.machinery
import importlib.util
import array
import fcntl
import io
import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import termios
import time
from tempfile import TemporaryDirectory, mkdtemp
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import renorm_deployment as deployment
import renorm_maintenance as maintenance
import renorm_manage as manage
import renorm_managed as managed


def run_in_pty(argv, env, cwd, commands, timeout=20):
    binary = shutil.which(argv[0], path=env.get("PATH")) or argv[0]
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.chdir(cwd)
            os.execve(binary, argv, env)
        finally:
            os._exit(127)
    output = bytearray()
    status = None
    try:
        os.write(fd, commands.encode())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready = select.select([fd], [], [], 0.05)[0]
            if ready:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    chunk = b""
                if chunk:
                    output.extend(chunk[-8192:])
            done, value = os.waitpid(pid, os.WNOHANG)
            if done:
                status = value
                break
        if status is None:
            os.kill(pid, signal.SIGKILL)
            _, status = os.waitpid(pid, 0)
    finally:
        os.close(fd)
    return os.waitstatus_to_exitcode(status), bytes(output)


class DistributionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory(prefix="rtd-", dir="/var/tmp")
        cls.addClassCleanup(temp.cleanup)
        cls.base = Path(temp.name)
        cls.checkout = cls.base / "src"
        cls.checkout.mkdir()
        extra = ["scripts/release-files.txt", "scripts/package_release.py"]
        allowed = (ROOT / extra[0]).read_text().splitlines()
        for name in allowed + extra:
            destination = cls.checkout / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, destination)
        subprocess.run(["git", "init", "-q", str(cls.checkout)], check=True)
        deployment.git(cls.checkout, "add", "--", ".")
        deployment.git(cls.checkout, "-c", "user.name=Test", "-c", "user.email=test@example.org",
                       "-c", "commit.gpgsign=false", "commit", "-qm", "Distribution fixture")
        cls.revision = deployment.git(cls.checkout, "rev-parse", "HEAD").decode().strip()
        cls.archive = cls.build("official", "release")
        with tarfile.open(cls.archive) as tar:
            tar.extractall(cls.base / "relocated", filter="data")
        cls.root = (cls.base / "relocated/renormterm").resolve()

    @classmethod
    def build(cls, mode, folder):
        args = ["--version", "0.1.0", "--revision", cls.revision] if mode == "official" else []
        result = cls.package("build", "--" + mode, "--output-dir", cls.base / folder, *args)
        return Path(result.stdout.strip())

    @classmethod
    def package(cls, *args, check=True):
        return subprocess.run(
            [sys.executable, "-B", cls.checkout / "scripts/package_release.py", *args],
            check=check, capture_output=True, text=True, cwd=cls.base,
        )

    def test_release_passes_v030_upgrade_preflight(self):
        # These are read by the installed 0.3.0 launcher before target code runs.
        # Keep this baseline independent of the candidate's current constants.
        artifact = json.loads((self.root / "artifact.json").read_bytes())
        self.assertEqual(artifact["schema"], 1)
        self.assertEqual(set(artifact), {"schema", "version", "revision", "provenance",
                                         "dirty", "files", "artifact_id"})
        self.assertIn("bin/renorm_upgrade_v1.py", artifact["files"])
        for module, field, value in (
            ("managed", "INDEX_VERSION", 3),
            ("config", "CONFIG_VERSION", 3),
            ("deps", "DEPENDENCY_SCHEMA_VERSION", 6),
            ("private", "SCHEMA_VERSION", 5),
            ("install", "JOURNAL_VERSION", 1),
        ):
            with self.subTest(field=field):
                path = f"bin/renorm_{module}.py"
                self.assertEqual(managed._artifact_constant(self.root, path, field), value)

    def test_release_files_include_every_renorm_lua_module(self):
        allowed = set((ROOT / "scripts/release-files.txt").read_text().splitlines())
        modules = {
            path.relative_to(ROOT).as_posix()
            for path in (ROOT / "config/nvim/lua/renorm").rglob("*.lua")
        }
        self.assertEqual(modules - allowed, set())
        with tarfile.open(self.archive) as tar:
            self.assertIn("renormterm/config/nvim/lua/renorm/clipboard.lua", tar.getnames())
            self.assertIn("renormterm/bin/renorm_process.py", tar.getnames())
            self.assertNotIn("renormterm/config/shell/readline_state.c", tar.getnames())

    def test_official_ignores_worktree_and_local_records_dirty_payload(self):
        clean = self.build("local", "clean")
        overlay = self.checkout / "config/tmux.conf"
        original = overlay.read_bytes()
        secret = self.checkout / "bin/not-for-release.py"
        try:
            secret.write_text("test sentinel")
            self.assertEqual(clean.read_bytes(), self.build("local", "ignored").read_bytes())
            overlay.write_bytes(original + b"\n# Local change\n")
            dirty = self.build("local", "dirty")
            self.assertNotEqual(clean.name, dirty.name)
            self.assertEqual(self.archive.read_bytes(), self.build("official", "repeat").read_bytes())
            for archive, expected in ((clean, False), (dirty, True)):
                with tarfile.open(archive) as tar:
                    meta = deployment.artifact_metadata(json.load(tar.extractfile("renormterm/artifact.json")))
                    self.assertIs(meta["dirty"], expected)
                    self.assertEqual(meta["revision"], self.revision)
                    self.assertNotIn("renormterm/bin/not-for-release.py", tar.getnames())
            allowlist = self.checkout / "scripts/release-files.txt"
            original_allowlist = allowlist.read_bytes()
            try:
                allowlist.write_text("invalid local allowlist\n")
                self.assertEqual(self.archive.read_bytes(), self.build("official", "pinned").read_bytes())
            finally:
                allowlist.write_bytes(original_allowlist)
        finally:
            overlay.write_bytes(original)
            secret.unlink(missing_ok=True)

    def test_build_rejects_application_source_above_minimum_python_syntax(self):
        path = self.checkout / "bin/renorm_config.py"
        original = path.read_bytes()
        try:
            path.write_bytes(original + b"\ntype _FutureAlias = int\n")
            result = self.package("build", "--local", "--output-dir",
                                  str(self.base / "syntax-reject"), check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("not compatible with Python 3.11+", result.stderr)
        finally:
            path.write_bytes(original)

    def test_verify_rejects_invalid_archive_and_payload(self):
        self.package("verify", self.archive)
        bad = self.base / "bad.tar.gz"
        with tarfile.open(bad, "w:gz") as target, tarfile.open(self.archive) as source:
            for member in source:
                data = source.extractfile(member).read()
                if member.name.endswith("/config/tmux.conf"):
                    data = b"x" + data[1:]
                target.addfile(member, io.BytesIO(data))
        checksum = bad.with_suffix(".gz.sha256")
        checksum.write_text(f"{deployment.sha256(bad.read_bytes())}  {bad.name}\n")
        result = self.package("verify", bad, check=False)
        self.assertIn("failed verification", result.stderr)
        bad.write_bytes(gzip.compress(b"failure"))
        result = self.package("verify", bad, check=False)
        self.assertIn("SHA-256 does not match", result.stderr)

    def isolated(self):
        temp = TemporaryDirectory(prefix="env-", dir=self.base)
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        runtime_root = root / "r"
        if sys.platform == "darwin":
            runtime = TemporaryDirectory(prefix="rr-", dir="/private/tmp")
            self.addCleanup(runtime.cleanup)
            runtime_root = Path(runtime.name).resolve() / "r"
        values = {"HOME": root / "h", "TMPDIR": root / "t",
                  "XDG_CONFIG_HOME": root / "conf", "XDG_DATA_HOME": root / "d",
                  "XDG_STATE_HOME": root / "s", "XDG_CACHE_HOME": root / "c",
                  "XDG_RUNTIME_DIR": runtime_root}
        for path in values.values():
            path.mkdir(mode=0o700)
        return dict({key: str(path) for key, path in values.items()},
                    PATH=os.defpath, RENORM_PYTHON=sys.executable, TERM="xterm-256color")


    def load_app(self, env, root=None, name="distribution_fixture"):
        path = str((Path(root) if root is not None else self.root) / "bin/renorm_app.py")
        loader = importlib.machinery.SourceFileLoader(name, path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        app = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, env, clear=True):
            sys.modules[loader.name] = app
            loader.exec_module(app)
        self.addCleanup(sys.modules.pop, loader.name, None)
        return app

    def build_edited_artifact(self, label, edits):
        originals = {}
        try:
            for name, content in edits.items():
                path = self.checkout / name
                originals[name] = (path.read_bytes(), path.stat().st_mode)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content if isinstance(content, bytes) else content.encode())
                path.chmod(0o755 if name == "bin/renorm" else 0o644)
            return self.build("local", label)
        finally:
            for name, (data, mode) in originals.items():
                path = self.checkout / name
                path.write_bytes(data)
                path.chmod(mode)





    def extract_artifact(self, archive, prefix="extracted-"):
        target = Path(mkdtemp(prefix=prefix, dir=self.base))
        with tarfile.open(archive) as tar:
            tar.extractall(target, filter="data")
        return target / "renormterm"

    def artifact_metadata(self, archive):
        with tarfile.open(archive) as tar:
            return deployment.artifact_metadata(
                json.load(tar.extractfile("renormterm/artifact.json")))






    def test_checkout_legacy_manifest_and_external_ownership(self):
        current = {"root": str(self.checkout.resolve()), "revision": self.revision, "links": {}}
        app = SimpleNamespace(ROOT=self.checkout.resolve(), manifest=lambda: current)
        source = deployment.inspect(app)
        self.assertEqual(source["owner"], "checkout")
        self.assertTrue(source["registered"])
        self.assertEqual(deployment.revision_info(app, source)["revision"], self.revision)
        marker = app.ROOT / deployment.OWNER
        try:
            marker.write_text('{"owner":"external"}')
            external = deployment.inspect(app)
            self.assertEqual(external["owner"], "external")
            with self.assertRaisesRegex(RuntimeError, "externally managed"):
                deployment.check_install(app, current, external)
        finally:
            marker.unlink(missing_ok=True)


    def managed_options(self, **overrides):
        return SimpleNamespace(**({
            "dry_run": False, "yes": True, "local": False, "archives": None,
            "pilot": True, "preset": None, "mode": None, "dep": [], "feature": [],
            "language": [], "component": [], "update": False,
        } | overrides))




    def test_legacy_gate_rejects_before_state_creation(self):
        env = self.isolated()
        app = self.load_app(env)
        app.CONFIG.mkdir(parents=True)
        (app.CONFIG / "config.json").write_text(json.dumps({
            "version": 1, "preset": "minimal", "features": {},
            "languages": {}, "dependencies": {"default": "auto", "overrides": {}},
            "retain": [], "python": {"mode": "auto", "path": None}}))
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(RuntimeError, "cannot be upgraded directly"):
                managed.deploy(app, self.managed_options())
            self.assertFalse(app.STATE.exists())


    def test_installer_help_does_not_advertise_removed_migration_option(self):
        for installer in (ROOT / "install.sh", self.root / "install.sh"):
            with self.subTest(installer=str(installer)):
                result = subprocess.run(["/bin/sh", str(installer), "--help"],
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("--migrate-legacy", result.stdout)
                self.assertIn("--pilot", result.stdout)





    def test_managed_refuses_unowned_links_and_version_directories(self):
        env = self.isolated()
        app = self.load_app(env)
        with patch.dict(os.environ, env, clear=True):
            app.ENTRY.parent.mkdir(parents=True)
            app.ENTRY.write_text("user executable")
            with self.assertRaisesRegex(RuntimeError, "Conflicting unowned path"):
                managed.deploy(app, self.managed_options())
            self.assertEqual(app.ENTRY.read_text(), "user executable")
            app.ENTRY.unlink()
            artifact = deployment.inspect(app)["artifact"]
            target = managed.version_path(app, artifact["artifact_id"])
            managed.private_directory(managed.store(app), create=True)
            managed.private_directory(target.parent, create=True)
            target.mkdir(mode=0o700)
            sentinel = target / "user data"
            sentinel.touch()
            with self.assertRaisesRegex(RuntimeError, "Conflicting unowned application directory"):
                managed.deploy(app, self.managed_options())
            self.assertTrue(sentinel.is_file())
            self.assertFalse(app.MANIFEST.exists())








    def altered_artifact(self, label, member, *, edit=None):
        path = self.checkout / member
        original = path.read_bytes()
        try:
            if edit is not None:
                content = edit(original)
            else:
                suffix = b"\n" if member.endswith(".json") else f"\n# {label}\n".encode()
                content = original + suffix
            path.write_bytes(content)
            archive = self.build("local", label)
        finally:
            path.write_bytes(original)
        with tarfile.open(archive) as tar:
            tar.extractall(self.base / label, filter="data")
        return (self.base / label / "renormterm").resolve()

















































    def local_deploy_checkout(self):
        target = Path(mkdtemp(prefix="deploy-", dir=self.base)) / "src"
        shutil.copytree(self.checkout, target)
        script = target / "scripts/deploy-local.sh"
        script.write_bytes((ROOT / "scripts/deploy-local.sh").read_bytes())
        script.chmod(0o755)
        return target


    def test_local_deploy_selects_first_migration_and_active_upgrade_entry(self):
        checkout = self.local_deploy_checkout()
        overlay = checkout / "config/tmux.conf"
        overlay.write_text(overlay.read_text() + "\n# local deploy\n")
        (checkout / "install.sh").write_text("""#!/bin/sh
set -eu
: "${DEPLOY_LOG:?}"; : "${DEPLOY_ARCHIVE:?}"
archive=; previous=no
for arg in "$@"; do
    if [ "$previous" = yes ]; then archive=$arg; previous=no
    elif [ "$arg" = --archive ]; then previous=yes
    fi
done
[ -f "$archive" ] || exit 9
cp -- "$archive" "$DEPLOY_ARCHIVE"
printf '%s\\n' "$@" > "$DEPLOY_LOG"
""")
        env = self.isolated()
        env.update(DEPLOY_LOG=str(Path(env["TMPDIR"]) / "install-args"),
                   ACTIVE_LOG=str(Path(env["TMPDIR"]) / "active-args"),
                   DEPLOY_ARCHIVE=str(Path(env["TMPDIR"]) / "artifact.tar.gz"))
        script = checkout / "scripts/deploy-local.sh"
        state = Path(env["XDG_STATE_HOME"]) / "renormterm/deployment.json"
        entry = Path(env["HOME"]) / ".local/bin/renorm"
        entry.parent.mkdir(parents=True)
        probe = checkout / "bin/renorm"
        probe.write_text("""import os, shutil, sys
args = sys.argv[1:]
archive = args[args.index("--archive") + 1]
shutil.copyfile(archive, os.environ["DEPLOY_ARCHIVE"])
open(os.environ["ACTIVE_LOG"], "w").write("\\n".join(args))
""")
        probe.chmod(0o755)
        install_log = Path(env["DEPLOY_LOG"])
        active_log = Path(env["ACTIVE_LOG"])
        copied = Path(env["DEPLOY_ARCHIVE"])

        def run(*args, expect=0):
            install_log.unlink(missing_ok=True)
            active_log.unlink(missing_ok=True)
            copied.unlink(missing_ok=True)
            result = subprocess.run(
                ["/bin/sh", script, *args], env=env, cwd=checkout,
                capture_output=True, text=True, timeout=90,
            )
            self.assertEqual(result.returncode, expect, result.stdout + result.stderr)
            self.assertEqual(list(Path(env["TMPDIR"]).glob("renorm-local.*")), [])
            return (install_log.read_text().splitlines() if install_log.exists() else None,
                    active_log.read_text().splitlines() if active_log.exists() else None,
                    result)

        # No deployment: the checked-out installer remains the first-install entry.
        installed, active, _ = run("--dry-run", "--pilot")
        self.assertIsNone(active)
        self.assertEqual(installed[:3], ["--archive", installed[1], "--dry-run"])
        built = Path(installed[1])
        self.assertFalse(built.exists())
        self.assertNotIn("--upgrade", installed)
        self.assertTrue(copied.is_file())
        with tarfile.open(copied) as tar:
            metadata = json.load(tar.extractfile("renormterm/artifact.json"))
            self.assertTrue(metadata["dirty"])
            self.assertIn("# local deploy",
                          tar.extractfile("renormterm/config/tmux.conf").read().decode())
        app = self.load_app(env)
        same = managed.stage(app, self.extract_artifact(copied), metadata, dry_run=False)
        other = self.build_edited_artifact("other-entry", {"bin/renorm": probe.read_bytes()})
        different = managed.stage(app, self.extract_artifact(other),
                                  self.artifact_metadata(other), dry_run=False)
        self.assertNotEqual(same, different)

        def register(path, version):
            path.write_text(json.dumps({"application_owner": "renormterm",
                                        "root": str(version), "artifact_id": version.name}))
            path.chmod(0o600)
            entry.unlink(missing_ok=True)
            entry.symlink_to(version / "bin/renorm")

        # Existing managed deployments always use the active Application's
        # formal upgrade entry: no checkout delegation and no identity branch.
        state.parent.mkdir(parents=True)
        for version, extra in (
            (same, ("--dry-run", "--pilot")),
            (different, ("--dry-run", "--pilot")),
            (different, ("--yes", "--pilot")),
            (different, ("--yes", "--non-interactive", "--pilot",
                        "--archives", "/private/archives", "--dry-run")),
        ):
            with self.subTest(version=version, extra=extra):
                register(state, version)
                installed, active, _ = run(*extra)
                self.assertIsNone(installed)
                self.assertEqual(active[:4], ["manage", "upgrade", "--archive", active[3]])
                self.assertNotIn("--upgrade", active)
                self.assertNotIn("--pilot", active)
                self.assertTrue(copied.is_file())
                if "--yes" in extra or "--non-interactive" in extra:
                    self.assertIn("--yes", active)
                if "--non-interactive" in extra:
                    self.assertNotIn("--non-interactive", active)
                if "--archives" in extra:
                    self.assertEqual(active[active.index("--archives") + 1], "/private/archives")
                if "--dry-run" in extra:
                    self.assertIn("--dry-run", active)

        # Installer-only provisioning overrides remain rejected for a managed
        # change, as before; invalid compatibility values also fail clearly.
        register(state, different)
        for extra in (("--preset", "minimal"), ("--feature", "git=on"),
                      ("--language", "python=lsp=on"), ("--dep", "typst=private"),
                      ("--component", "python:lsp=on")):
            with self.subTest(rejected=extra):
                installed, active, result = run(*extra, expect=2)
                self.assertIsNone(installed)
                self.assertIsNone(active)
                self.assertIn("deploy-local:", result.stderr)

        # A registered checkout still uses the existing migration bootstrap.
        state.write_text(json.dumps({"root": str(checkout.resolve())}))
        state.chmod(0o600)
        installed, active, _ = run("--dry-run", "--pilot")
        self.assertIsNone(active)
        self.assertEqual(installed[:2], ["--archive", installed[1]])
        self.assertNotIn("--upgrade", installed)

        original = Path(env["TMPDIR"]) / "original-state/renormterm"
        original.mkdir(parents=True)
        register(original / "deployment.json", same)
        env["RENORM_ORIGINAL_XDG_STATE_HOME"] = str(original.parent)
        env["XDG_STATE_HOME"] = str(Path(env["TMPDIR"]) / "unused-state")
        installed, active, _ = run("--dry-run", "--pilot")
        self.assertIsNone(installed)
        self.assertEqual(active[:3], ["manage", "upgrade", "--archive"])
        register(original / "deployment.json", different)
        installed, active, _ = run("--dry-run", "--pilot")
        self.assertIsNone(installed)
        self.assertEqual(active[:3], ["manage", "upgrade", "--archive"])

        runtime_input = checkout / "config/nvim/lazy-lock.json"
        original_lock = runtime_input.read_bytes()
        try:
            runtime_input.write_bytes(original_lock + b"\n")
            installed, active, _ = run("--dry-run")
            self.assertIsNone(installed)
            self.assertEqual(active[:3], ["manage", "upgrade", "--archive"])
            with tarfile.open(copied) as tar:
                self.assertIn("renormterm/config/nvim/lazy-lock.json", tar.getnames())
                self.assertEqual(tar.extractfile(
                    "renormterm/config/nvim/lazy-lock.json").read(),
                    original_lock + b"\n")
        finally:
            runtime_input.write_bytes(original_lock)

        # Neither an unrelated executable nor a different owned version may
        # intercept the archive, even when only requesting a preview.
        for replacement in (probe, same / "bin/renorm"):
            entry.unlink()
            entry.symlink_to(replacement)
            installed, active, _ = run("--dry-run", expect=1)
            self.assertIsNone(installed)
            self.assertIsNone(active)
        register(original / "deployment.json", different)
        (different / "bin/renorm").write_text(probe.read_text() + "\n# replaced\n")
        installed, active, _ = run("--dry-run", expect=1)
        self.assertIsNone(installed)
        self.assertIsNone(active)

    def test_bash_sessions_and_shell_command_leave_the_application_artifact_unchanged(self):
        env = self.isolated()
        root = self.altered_artifact("stable-shell-history", "config/tmux.conf")
        metadata = deployment.artifact_metadata(deployment.read_json(root, deployment.ARTIFACT))
        home = Path(env["HOME"])
        run_env = {key: value for key, value in os.environ.items()
                   if key not in ("HISTFILE", "ZDOTDIR")}
        run_env.update(env)
        run_env.update(SHELL="/bin/bash", PATH=os.environ["PATH"])
        with patch.dict(os.environ, {"HOME": str(home)}, clear=False):
            os.environ.pop("HISTFILE", None)
            argv, extra = manage.shell_command(root, "zsh")
            self.assertEqual(extra["HISTFILE"], str(home / ".zsh_history"))
            self.assertEqual(extra["RENORM_ZSH_HISTORY"], str(home / ".zsh_history"))
            custom = str(home / "custom-zsh-history")
            with patch.dict(os.environ, {"HISTFILE": custom}):
                command = manage.shell_command(root, "zsh")[1]
            self.assertEqual(command["HISTFILE"], custom)
            self.assertEqual(command["RENORM_ZSH_HISTORY"], custom)

            bash_argv, bash_extra = manage.shell_command(root, "bash")
            self.assertEqual(bash_extra, {})
            code, output = run_in_pty(
                bash_argv, dict(run_env, SHELL="/bin/bash", RENORM_ROOT=str(root)), home,
                "printf '%s\\n' bash-session-ok >/dev/null\nexit 0\n")
            self.assertEqual(code, 0, output.decode(errors="replace"))
            self.assertNotIn(b"command not found", output)
            self.assertFalse(managed.verify_version_contents(root, metadata))

    @unittest.skipUnless(shutil.which("zsh"), "zsh is required for interactive history checks")
    def test_zsh_sessions_leave_the_application_artifact_unchanged(self):
        env = self.isolated()
        root = self.altered_artifact("stable-zsh-history", "config/tmux.conf")
        metadata = deployment.artifact_metadata(deployment.read_json(root, deployment.ARTIFACT))
        home = Path(env["HOME"])
        run_env = {key: value for key, value in os.environ.items()
                   if key not in ("HISTFILE", "ZDOTDIR")}
        run_env.update(env)
        run_env.update(SHELL="/bin/zsh", PATH=os.environ["PATH"])
        with patch.dict(os.environ, {"HOME": str(home)}, clear=False):
            os.environ.pop("HISTFILE", None)
            argv, extra = manage.shell_command(root, "zsh")
            zsh_env = dict(run_env, RENORM_ROOT=str(root), HISTSIZE="100",
                           SAVEHIST="100", **extra)
            code, output = run_in_pty(
                argv, zsh_env, home, "print -r -- history-survives-upgrade\nfalse\nexit 0\n")
            self.assertEqual(code, 0, output.decode(errors="replace"))
            history = (home / ".zsh_history").read_bytes()
            self.assertIn(b"history-survives-upgrade", history)
            self.assertFalse((root / managed.LEGACY_ZSH_HISTORY).exists())
            self.assertFalse(managed.verify_version_contents(root, metadata))
            custom = str(home / "custom-zsh-history")
            with patch.dict(os.environ, {"HISTFILE": custom}):
                command = manage.shell_command(root, "zsh")[1]
            code, output = run_in_pty(
                argv, dict(zsh_env, **command), home,
                "print -r -- custom-history-works\nexit 0\n")
            self.assertEqual(code, 0, output.decode(errors="replace"))
            self.assertIn(b"custom-history-works", (home / "custom-zsh-history").read_bytes())








if __name__ == "__main__":
    unittest.main()
