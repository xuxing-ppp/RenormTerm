#!/usr/bin/env python3
"""Check the Lazygit publication prompt with a mocked publish command."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]


def lazygit():
    candidates = [os.environ.get("LAZYGIT")]
    runtime = os.environ.get("RENORM_DATA")
    if runtime:
        candidates.append(Path(runtime) / "commands/lazygit")
    candidates.extend([Path.home() / ".local/share/renormterm/runtime/commands/lazygit",
                       shutil.which("lazygit")])
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if not path.is_file() or not os.access(path, os.X_OK):
            continue
        result = subprocess.run([str(path), "--version"], text=True, capture_output=True)
        match = re.search(r"version='?([0-9]+)\.([0-9]+)\.([0-9]+)", result.stdout)
        if match and tuple(map(int, match.groups())) >= (0, 66, 3):
            return str(path)
    return None


@unittest.skipUnless(shutil.which("tmux"), "tmux is required")
class LazygitPublishTests(unittest.TestCase):
    def setUp(self):
        binary = lazygit()
        if not binary:
            self.skipTest("Lazygit 0.66.3 or newer is not available")
        self.lazygit = binary
        self.directory = tempfile.TemporaryDirectory(prefix="rt-lazygit-", dir="/tmp")
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.repo = self.base / "repo"
        self.home = self.base / "home"
        self.config = self.base / "config"
        self.bin = self.base / "bin"
        for path in (self.repo, self.home, self.config, self.bin):
            path.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.name", "Test"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "--allow-empty", "-qm", "init"], check=True)
        self.log = self.base / "publish.log"
        fake = self.bin / "renorm"
        fake.write_text(f'''#!/bin/sh
case "$1 $2" in
  "_github default-name") echo temp-repo ;;
  "_github protocols") printf 'ssh\\tSSH\\nhttps\\tHTTPS\\n' ;;
  "_github review") printf 'SPEC\\tPublish example/temp-repo · Private · SSH · master\\n' ;;
  "_github publish") printf '%s\\n' "$*" >> {self.log} ;;
esac
''')
        fake.chmod(0o755)
        (self.base / "extra.yml").write_text(
            "disableStartupPopups: true\ngui:\n  showRandomTip: false\n")
        self.socket = f"rt-lazygit-{os.getpid()}"
        self.path = f"{self.bin}:/usr/local/bin:/usr/bin:/bin"

    def tmux(self, *args):
        return subprocess.run(["tmux", "-L", self.socket, *args], text=True,
                              capture_output=True, timeout=10)

    def send(self, *keys):
        self.tmux("send-keys", "-t", "0", *keys)

    def screen(self):
        return self.tmux("capture-pane", "-p", "-t", "0").stdout

    def open_review(self):
        self.send("X"); time.sleep(.6)
        self.send("p"); time.sleep(.8)
        self.send("Enter"); time.sleep(.6)    # name
        self.send("Enter"); time.sleep(.6)    # visibility
        self.send("Enter"); time.sleep(.8)    # transport

    def test_confirmation_is_required_and_cancel_is_inert(self):
        self.tmux("new-session", "-d", "-x", "110", "-y", "32", "-c", str(self.repo),
                  f"env HOME={self.home} XDG_CONFIG_HOME={self.config} PATH={self.path} "
                  f"TERM=xterm-256color {self.lazygit} "
                  f"--use-config-file {ROOT}/config/lazygit/config.yml,{self.base}/extra.yml "
                  f"--use-config-dir {self.base}/lazygit")
        try:
            time.sleep(2.5)
            self.open_review()
            self.send("Enter"); time.sleep(.8)  # reviewed publication
            confirm = self.screen()
            self.assertIn("Confirm GitHub publication", confirm)
            self.assertFalse(self.log.exists(), "publish ran before confirmation")
            self.send("Escape"); time.sleep(1)
            self.assertFalse(self.log.exists(), "cancelled confirmation published")
            self.assertNotIn("Confirm GitHub publication", self.screen())

            self.open_review()
            review = self.screen()
            self.assertIn("Publish example/temp-repo · Private · SSH · master", review)
            entries = [line for line in review.splitlines()
                       if "Cancel" in line and "Close/Cancel" not in line]
            self.assertEqual(len(entries), 1, review)
            self.send("Enter"); time.sleep(.8)
            self.assertIn("Confirm GitHub publication", self.screen())
            self.assertFalse(self.log.exists())
            self.send("Enter"); time.sleep(1.5)
            self.assertTrue(self.log.exists())
            self.assertEqual(self.log.read_text().strip(), "_github publish SPEC")
        finally:
            self.tmux("kill-server")


if __name__ == "__main__":
    unittest.main()
