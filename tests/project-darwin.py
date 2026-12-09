#!/usr/bin/env python3
"""Exercise the deployed macOS workspace with its own sockets, PTYs and projects."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stdout
import errno
import fcntl
import importlib.machinery
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
import shlex
import shutil
import struct
import subprocess
import sys
import termios
import time
from unittest.mock import patch

from runtime_copy import copy_runtime

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import renorm_config
from renorm_test import Frontend, isolated_directory
from preview_session import preview_rapid, preview_recovery, preview_shortcuts, preview_sync


def load_app():
    loader = importlib.machinery.SourceFileLoader("renorm_fixture", str(ROOT / "bin/renorm"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    app = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = app
    loader.exec_module(app)
    return app


def smoke(base, runtime, stack, ssh_config=None, preview_only=False, sync_only=False):
    env = {key: value for key, value in os.environ.items() if not key.startswith(("XDG_", "ZELLIJ", "TMUX", "RENORM_"))}
    env.update({f"XDG_{key}_HOME": str(base / key.lower()) for key in ("CONFIG", "DATA", "STATE", "CACHE")})
    env.update(XDG_RUNTIME_DIR=str(base / "run"), TMPDIR=str(base), TERM="xterm-256color",
               RENORM_PYTHON=sys.executable, HOME=str(base / "home"), ZDOTDIR=str(base / "home"))
    (base / "home").mkdir()
    (base / "home/.zshrc").write_text(
        'HISTFILE="$HOME/.zsh_history"\n'
        'RENORM_TEST_ZSH_MARKER=user-zshrc-loaded\n')
    os.environ.clear()
    os.environ.update(env)
    app = load_app()
    copy_runtime(runtime, app.RUNTIME_DATA)
    app.RUNTIME.mkdir(mode=0o700)
    if preview_only or sync_only:
        catalog = renorm_config.Catalog(app.ROOT)
        config = catalog.default_config()
        for feature in ("pdf_preview", "image_preview", "typst_static_preview",
                        "typst_preview", "document_preview"):
            config["features"][feature] = True
        config["languages"]["typst"]["lsp"] = False
        config["languages"]["typst"]["formatter"] = False
        renorm_config.save(app, config)
    fixtures = [base / "project-a", base / "project-b"]
    for folder in fixtures:
        folder.mkdir()
    first_name, second_name = (app.manager().workspace_name(folder) for folder in fixtures)
    manager = app.manager()
    clients = []

    def command(*args):
        return subprocess.check_output([str(ROOT / "bin/renorm"), *args], text=True, timeout=15).strip()

    def project_status(directory):
        for line in command("ls", "-a", "--format", "tsv").splitlines():
            path, status = line.split("\t", 2)[:2]
            if path == str(directory):
                return status

    def connect(directory):
        argv = [str(ROOT / "bin/renorm"), str(directory)]
        if ssh_config:
            keys = ("HOME", "PATH", "TERM", "TMPDIR", "RENORM_PYTHON", "ZDOTDIR",
                    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR")
            remote = shlex.join(["env", *(f"{key}={env[key]}" for key in keys), *argv])
            argv = ["/usr/bin/ssh", "-tt", "-F", str(ssh_config), "renorm-test", remote]
        client = Frontend(argv, env, base)
        clients.append(client)
        stack.callback(client.cleanup)
        return client

    def wait(message, check, timeout=18):
        deadline = time.monotonic() + timeout
        if preview_only or sync_only:
            # Viewer redraws can fill the client PTY while Neovim's RPC is running.
            with ThreadPoolExecutor(max_workers=1) as executor:
                while time.monotonic() < deadline:
                    pending = executor.submit(check)
                    while not pending.done() and time.monotonic() < deadline:
                        for client in clients:
                            client.drain()
                        time.sleep(.02)
                    if not pending.done():
                        break
                    if value := pending.result():
                        return value
                    time.sleep(.1)
        else:
            while time.monotonic() < deadline:
                for client in clients:
                    client.drain()
                if value := check():
                    return value
                time.sleep(.1)
        for client in clients:
            client.exited()
            print(f"Client status {client.status}: {client.output[-800:]!r}", file=sys.stderr)
        print(f"Panes: {manager.panes(first_name)}", file=sys.stderr)
        raise AssertionError(message)

    def clean():
        for name in (first_name, second_name):
            manager.zellij("kill-session", name)
            manager.zellij("delete-session", name)
        if manager.socket.is_socket():
            manager.tmux("kill-server")

    stack.callback(clean)
    first = connect(fixtures[0])
    if preview_only or sync_only:
        wait("Preview fixture workspace started", lambda: manager.client_count(first_name) == 1
             and manager.editor(first_name, "exists(':IdePreview')") == "2"
             and not any(manager.bootstrap_pane(pane) for pane in manager.panes(first_name) or []))
        if sync_only:
            preview_sync(manager, first_name, fixtures[0], lambda keys: os.write(first.fd, keys), wait)
            preview_rapid(manager, first_name, fixtures[0], wait)
            return
        preview_shortcuts(manager, first_name, fixtures[0], lambda keys: os.write(first.fd, keys),
                          lambda rows, cols: fcntl.ioctl(first.fd, termios.TIOCSWINSZ,
                                                         struct.pack("HHHH", rows, cols, 0, 0)), wait,
                          attach_second=lambda: connect(fixtures[0]))

        def connect_preview():
            client = connect(fixtures[0])
            wait("The recovery client is attached", lambda: manager.client_count(first_name) == 1)
            fcntl.ioctl(client.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 42, 160, 0, 0))
            return client

        fcntl.ioctl(first.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 42, 160, 0, 0))
        def detach_preview():
            # Zellij can take 10-20s to tear down a client with several preview
            # panes, so this waits for the client process rather than the session.
            os.write(first.fd, b"\x12wd")
            if os.environ.get("RENORM_PREVIEW_DEBUG"):
                time.sleep(5)
                import subprocess as _sp
                print("DETACH DEBUG first", first.pid, "status", first.status,
                      "clients", manager.client_count(first_name),
                      "records", manager.client_records(first_name), flush=True)
                print(_sp.run(["ps", "-o", "pid,ppid,stat,command", "-p", str(first.pid)],
                              capture_output=True, text=True).stdout, flush=True)
                print(_sp.run(["pgrep", "-P", str(first.pid)], capture_output=True, text=True).stdout, flush=True)
                print("OUTPUT", first.output[-2000:], flush=True)
                raise RuntimeError("detach debug")
            wait("The preview client did not detach cleanly", first.exited, timeout=60)
            assert first.status == 0

        with patch.object(manager, "pick", return_value="confirm"):
            preview_recovery(manager, first_name, fixtures[0], connect_preview, detach_preview, wait)
        return
    second = connect(fixtures[0])
    wait("Two concurrent clients did not attach", lambda: manager.client_count(first_name) == 2
         and manager.editor(first_name, "1") == "1" and not any(
             manager.bootstrap_pane(pane) for pane in manager.panes(first_name) or []))
    identifier = command("_terminal_new", first_name)
    pid = manager.live()[identifier][2]
    manager.tmux("send-keys", "-t", "=" + identifier + ":", "printf 'renorm-darwin-history\n'", "Enter")
    wait("Shell command did not run", lambda: "renorm-darwin-history" in command("_terminal_history", identifier))
    manager.tmux("send-keys", "-t", "=" + identifier + ":",
                 "printf 'CHECK zsh=%s marker=%s root=%s\\n' \"${ZSH_VERSION:-}\" "
                 "\"${RENORM_TEST_ZSH_MARKER:-}\" \"${RENORM_ROOT:-}\"", "Enter")
    def zsh_ready():
        history = command("_terminal_history", identifier).replace("\n", "")
        return ("CHECK zsh=" in history and "marker=user-zshrc-loaded" in history
                and f"root={ROOT}" in history)
    wait("Persistent terminal did not initialize native Zsh and user rc", zsh_ready)

    # Close the current client and reconnect: the persistent session must keep
    # its PID and history.
    token = min(manager.client_records(first_name),
                key=lambda key: manager.client_records(first_name)[key]["opened"])
    manager.prepare("close", first_name, token=token)
    wait("Close did not detach one client", lambda: manager.client_count(first_name) == 1)
    assert manager.live()[identifier][2] == pid
    first.disconnect()
    second.disconnect()
    wait("Clients did not detach", lambda: first.exited() and second.exited()
         and manager.client_count(first_name) == 0 and not manager.client_records(first_name))
    assert manager.live()[identifier][2] == pid
    reconnected = connect(fixtures[0])
    wait("Workspace did not reconnect", lambda: manager.client_count(first_name) == 1)
    assert manager.live()[identifier][2] == pid
    assert "renorm-darwin-history" in command("_terminal_history", identifier)

    # Explicit persistent closure requires confirmation; cancellation retains it.
    token = next(iter(manager.client_records(first_name)))
    with patch.object(manager, "pick", return_value="cancel") as pick:
        manager.close_terminal(identifier, first_name, token=token)
    assert pick.called
    assert identifier in (manager.live() or {})
    with patch.object(manager, "pick", return_value="confirm") as pick:
        manager.close_terminal(identifier, first_name, token=token)
    assert pick.called
    wait("Confirmed persistent terminal close did not remove the session",
         lambda: identifier not in (manager.live() or {})
         and command("_terminal_list", first_name) == "[]")

    # Explicit shell exit removes a persistent terminal without confirmation.
    exited = command("_terminal_new", first_name)
    wait("Exit fixture did not start", lambda: exited in (manager.live() or {}))
    manager.tmux("send-keys", "-t", "=" + exited + ":", "exit", "Enter")
    wait("Explicit shell exit did not remove the terminal",
         lambda: command("_terminal_list", first_name) == "[]" and not manager.live())

    # Stop requires confirmation, retains the session on cancel, then removes it.
    keep = command("_terminal_new", first_name)
    wait("Stop fixture did not start", lambda: keep in (manager.live() or {}))
    with patch.object(manager, "pick", return_value="cancel") as pick:
        manager.prepare("stop", first_name)
    assert pick.called and keep in (manager.live() or {})
    with patch.object(manager, "pick", return_value="confirm") as pick:
        manager.prepare("stop", first_name)
    assert pick.called
    wait("Stop did not terminate the persistent terminal", lambda: command("_terminal_list", first_name) == "[]")
    assert project_status(fixtures[0]) == "Closed"
    wait("Stop did not detach the final client", reconnected.exited)
    wait("Stop left client records", lambda: not manager.client_records(first_name))

    # Forget removes project records after confirmation.
    with patch.object(manager, "pick", return_value="confirm"):
        manager.prepare("forget", first_name)
    assert project_status(fixtures[0]) is None
    print("Darwin persistent terminal Close/reconnect, explicit close, shell exit, Stop and Forget passed.")


def fixture_runtime(source, destination):
    """Copy a runtime, repairing unrelated dangling fixture links in isolation."""
    shutil.copytree(source, destination, symlinks=True)
    for path in destination.rglob("*"):
        if path.is_symlink() and not path.exists():
            path.unlink()
            path.write_text("{}\n")
    return destination


if __name__ == "__main__":
    if sys.platform != "darwin":
        raise SystemExit("This test requires macOS")
    if sys.version_info < (3, 11):
        raise SystemExit(
            "project-darwin.py requires Python 3.11+ because it sets RENORM_PYTHON "
            "to the interpreter running the test; select a supported Python")
    deployed = load_app()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path, nargs="?", default=deployed.RUNTIME_DATA)
    parser.add_argument("--ssh-config", type=Path, help="use the renorm-test host in this isolated SSH config")
    parser.add_argument("--preview-only", action="store_true", help="run only the preview pane regression")
    parser.add_argument("--sync-only", action="store_true", help="run only the Typst synchronization regression")
    options = parser.parse_args()
    with ExitStack() as stack:
        directory = isolated_directory()

        def cleanup_directory():
            # Closing Zellij can race late shutdown subprocesses writing their
            # private config or logs into the fixture directory.
            for attempt in range(5):
                try:
                    directory.cleanup()
                    return
                except OSError as error:
                    if error.errno != errno.ENOTEMPTY or attempt == 4:
                        raise
                    time.sleep(.2)

        stack.callback(cleanup_directory)
        base = Path(directory.name)
        runtime = fixture_runtime(options.runtime, base / "runtime-fixture")
        smoke(base, runtime, stack, options.ssh_config, options.preview_only, options.sync_only)
