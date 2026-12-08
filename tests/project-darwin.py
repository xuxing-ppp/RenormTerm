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
    (base / "home/.zshrc").write_text('HISTFILE="$HOME/.zsh_history"\n')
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
            wait("The preview client did not detach cleanly", first.exited, timeout=60)
            assert first.status == 0

        with patch.object(manager, "pick", return_value="confirm"):
            preview_recovery(manager, first_name, fixtures[0], connect_preview, detach_preview, wait)
        return
    second = connect(fixtures[0])
    wait("Two concurrent clients did not attach", lambda: manager.client_count(first_name) == 2
         and manager.editor(first_name, "1") == "1" and not any(
             manager.bootstrap_pane(pane) for pane in manager.panes(first_name) or []))
    panes = manager.panes(first_name)
    assert len({pane["tab_id"] for pane in panes}) == 1, panes
    editor = next(pane for pane in panes if manager.is_editor(pane))
    assert editor.get("title") == "Workspace", panes
    assert sum(manager.is_editor(pane) for pane in panes) == 1, panes
    identifier = command("_terminal_new", first_name)
    pid = manager.live()[identifier][2]
    manager.tmux("send-keys", "-t", "=" + identifier + ":", "printf 'renorm-darwin-history\\n'", "Enter")
    wait("Shell command did not run", lambda: "\nrenorm-darwin-history\n" in command("_terminal_history", identifier))
    # Force a runtime swap using the verified copy while the editor and shell
    # are live. The CLI's clean-checkout gate is independent of this transaction.
    (app.RUNTIME_DATA / ".locks").unlink()
    with (base / "update.log").open("w") as log, redirect_stdout(log):
        app.install(SimpleNamespace(update=True, local=True, mode=None, dep=[],
                                    archives=None, pilot=True, dry_run=False))
    assert manager.live()[identifier][2] == pid
    assert manager.editor(first_name, "1") == "1"
    assert "\nrenorm-darwin-history\n" in command("_terminal_history", identifier)
    assert (app.RUNTIME_DATA / ".locks").read_text() == app.lock_hash()
    print("Darwin live editor and persistent terminal survived a runtime swap.")
    tokens = manager.client_records(first_name)
    token = min(tokens, key=lambda key: tokens[key]["opened"])
    manager.prepare("close", first_name, token=token)
    wait("Close did not detach exactly one client", lambda: manager.client_count(first_name) == 1)
    first.disconnect()
    second.disconnect()
    wait("Clients did not detach", lambda: first.exited() and second.exited()
         and manager.client_count(first_name) == 0 and not manager.client_records(first_name))
    reconnected = connect(fixtures[0])
    wait("Workspace did not reconnect", lambda: manager.client_count(first_name) == 1)
    assert manager.live()[identifier][2] == pid
    manager.project_for(fixtures[1], opening=True)
    wait("Reconnected client token was not registered", lambda: bool(manager.client_records(first_name)))
    token = next(iter(manager.client_records(first_name)))
    with manager.locked(write=True) as index:
        index["terminals"][identifier]["pinned"] = True
    manager.switch(first_name, second_name, token)
    wait("Client did not switch projects", lambda: manager.client_count(second_name) == 1
         and manager.editor(second_name, "1") == "1" and manager.editor(first_name, "1") is None)
    assert not reconnected.exited()
    assert manager.live()[identifier][2] == pid
    assert project_status(fixtures[0]) == "Closed"
    def state(value):
        return any(str(fixtures[0]) in line and value in line for line in command("ls", "-a").splitlines())

    wait("The initial shell prompt was not recognized", lambda: state("IDLE"))
    assert str(fixtures[0]) not in command("ls")
    with patch.object(manager, "read_terminal_checkpoint", return_value=None):
        assert manager.task_state(identifier, manager.live()[identifier]) == "UNKNOWN"
    target = "=" + identifier + ":"
    manager.tmux("send-keys", "-t", target, "sleep 8", "Enter")
    wait("Foreground task was not observed", lambda: state("BUSY"))
    manager.tmux("send-keys", "-t", target, "C-c")
    wait("Interrupted task did not return to IDLE", lambda: state("IDLE"))
    manager.tmux("send-keys", "-t", target, "read stage4_answer", "Enter")
    wait("A foreground shell builtin was not recognized", lambda: state("BUSY"))
    with patch.object(manager, "pick", return_value="confirm"), patch.object(manager, "pane_targets", return_value={}):
        assert manager.prepare("stop", first_name) == 1
        assert project_status(fixtures[0]) == "Closed"
        assert manager.prepare("forget", first_name) == 1
        assert project_status(fixtures[0]) == "Closed"
    assert manager.is_workspace(first_name) and manager.live()[identifier][2] == pid
    manager.tmux("send-keys", "-t", target, "C-c")
    wait("Interrupted builtin did not return to IDLE", lambda: state("IDLE"))
    manager.tmux("send-keys", "-t", target, "sleep 4 &", "Enter")
    wait("Background task was not observed", lambda: state("BUSY"))
    assert "BUSY" in command("ls")
    manager.tmux("send-keys", "-t", target, "wait", "Enter")
    wait("Completed background task did not return to IDLE", lambda: state("IDLE"))
    script = base / "detached.py"
    script.write_text("""import os, time
from pathlib import Path
from types import SimpleNamespace

base = Path(__file__).parent
deadline = time.monotonic() + 35
branch = os.fork()
if branch:
    os.waitpid(branch, 0)
else:
    os.setsid()
    with open(os.devnull, 'r+b') as null:
        for fd in (0, 1, 2):
            os.dup2(null.fileno(), fd)
    if os.fork():
        while time.monotonic() < deadline and not (base / 'reparent').exists():
            time.sleep(.05)
    else:
        (base / 'detached-ready').touch()
        while time.monotonic() < deadline and not (base / 'finish-detached').exists():
            if os.getppid() == 1:
                (base / 'reparented').touch()
            time.sleep(.05)
        (base / 'detached-finished').touch()
""")

    def release_detached():
        (base / "finish-detached").touch()
        (base / "reparent").touch()
        deadline = time.monotonic() + 3
        while (base / "detached-ready").exists() and not (base / "detached-finished").exists():
            if time.monotonic() >= deadline:
                raise AssertionError("Detached fixture did not exit")
            time.sleep(.05)

    stack.callback(release_detached)
    manager.tmux("send-keys", "-t", target, shlex.join([sys.executable, "-B", str(script)]) + " & disown", "Enter")
    wait("Detached fixture did not start", lambda: (base / "detached-ready").exists())

    (base / "reparent").touch()
    wait("Detached fixture did not reparent", lambda: (base / "reparented").exists())
    manager.tmux("send-keys", "-t", target, "exit", "Enter")
    def exited():
        return (command("_terminal_list", first_name) == "[]"
                and manager.live() == {} and not manager.terminal_marker(identifier).exists()
                and not manager.release_pipe(identifier).exists()
                and not manager.history_path(identifier).exists())
    wait("Exited terminal still had recovery", exited)
    assert str(fixtures[0]) not in command("ls")
    assert not (base / "detached-finished").exists()
    with patch.object(manager, "pick", return_value="confirm"):
        assert not manager.prepare("stop", first_name)
        assert not manager.prepare("forget", first_name)
    assert not (base / "detached-finished").exists()
    (base / "finish-detached").touch()
    assert not manager.is_workspace(first_name) and fixtures[0].is_dir()
    assert project_status(fixtures[0]) is None
    assert not (manager.path(first_name) / "layout.json").exists()
    fresh = base / "never-started"
    fresh.mkdir()
    fresh_name = manager.project_for(fresh, opening=True)
    with patch.object(manager, "pick", return_value="confirm"):
        manager.prepare("forget", fresh_name)
    assert fresh.is_dir() and not manager.is_workspace(fresh_name)
    print("Darwin Forget removed recovery without stopping the detached test process.")

    expression = """luaeval("vim.b.renorm_terminal_id or ''")"""
    manager.editor(second_name, """luaeval("require('renorm.terminals').action('terminal_persistent')")""")
    wait("The editor terminal did not open", lambda: manager.editor(second_name, expression))
    visible = manager.editor(second_name, expression)
    def pinned():
        with manager.locked() as index:
            return bool(index["terminals"][visible].get("pinned"))

    os.write(reconnected.fd, b"\x12tp")
    wait("Ctrl-r t p did not pin the terminal", pinned)
    os.write(reconnected.fd, b"\x1c\x0e tp")
    wait("Space t p did not unpin the terminal", lambda: not pinned())
    os.write(reconnected.fd, b"\x12tp")
    wait("Ctrl-r t p did not re-pin the terminal", pinned)
    manager.editor(second_name, """luaeval("require('renorm.terminals').save_layout()")""")
    assert visible in manager.layout_terminal_ids(manager.read_json(manager.path(second_name) / "layout.json"))
    manager.tmux("send-keys", "-t", "=" + visible + ":", "exit", "Enter")
    def visible_exited():
        return (manager.editor(second_name, expression) == ""
                and command("_terminal_list", second_name) == "[]")
    wait("Exited terminal tab was retained", visible_exited)
    wait("Exited terminal remained in the layout",
         lambda: visible not in manager.layout_terminal_ids(manager.read_json(manager.path(second_name) / "layout.json")))
    manager.editor(second_name, """luaeval("require('renorm.terminals').action('terminal_persistent')")""")
    wait("Second editor terminal did not open", lambda: manager.editor(second_name, expression))
    saved_id = manager.editor(second_name, expression)
    wait("Saved terminal never became idle", lambda: "IDLE" in command("ls", "-a"))
    prior_pid = manager.live()[saved_id][2]
    saved_cwd = base / "saved-cwd"
    saved_venv = base / "saved-venv"
    saved_cwd.mkdir()
    (saved_venv / "bin").mkdir(parents=True)
    (saved_venv / "bin/activate").write_text(
        f"export VIRTUAL_ENV={shlex.quote(str(saved_venv))}\n"
        f"export PATH={shlex.quote(str(saved_venv / 'bin'))}:$PATH\n")
    manager.tmux("send-keys", "-t", "=" + saved_id + ":",
                 f"cd {shlex.quote(str(saved_cwd))} && source {shlex.quote(str(saved_venv / 'bin/activate'))}"
                 " && export RENORM_TEST_ZSH_SENTINEL=retained", "Enter")
    wait("Saved terminal did not record cwd",
         lambda: (checkpoint := manager.read_terminal_checkpoint(saved_id)) is not None
         and checkpoint.cwd == str(saved_cwd))
    target = "=" + saved_id + ":"
    manager.tmux("send-keys", "-l", "-t", target, "unsubmitted draft")
    wait("Draft was not displayed", lambda: "unsubmitted draft" in manager.capture(saved_id))
    token = next(iter(manager.client_records(second_name)))
    manager.prepare("close", second_name, token=token)
    wait("Close with pending input did not finish", reconnected.exited)
    assert manager.live()[saved_id][2] == prior_pid
    reconnected = connect(fixtures[1])
    wait("The retained terminal did not reopen", lambda: manager.editor(second_name, expression) == saved_id)
    manager.tmux("send-keys", "-t", target, "C-u")
    wait("Draft was not cleared", lambda: "unsubmitted draft" not in manager.capture(saved_id))
    manager.tmux("send-keys", "-t", target, "printf 'renorm-saved-history\\n'", "Enter")
    wait("Saved terminal output was not captured", lambda: "renorm-saved-history" in manager.capture(saved_id))
    token = next(iter(manager.client_records(second_name)))
    manager.prepare("close", second_name, token=token)
    wait("Close did not release the idle shell", lambda: reconnected.exited()
         and saved_id not in (manager.live() or {}) and "Saved" in command("ls", "-a"))
    reconnected = connect(fixtures[1])
    wait("The saved terminal layout did not reopen", lambda: manager.editor(second_name, expression) == saved_id
         and saved_id in (manager.live() or {}) and manager.live()[saved_id][2] != prior_pid)
    wait("The restored terminal did not recover cwd",
         lambda: (checkpoint := manager.read_terminal_checkpoint(saved_id)) is not None
         and checkpoint.cwd == str(saved_cwd))
    manager.tmux("send-keys", "-t", target,
                 "printf 'CHECK sentinel=%s venv=%s\\n' \"${RENORM_TEST_ZSH_SENTINEL-}\" \"${VIRTUAL_ENV-}\"", "Enter")
    wait("Restored shell replayed activation state",
         lambda: "CHECK sentinel= venv=" in manager.capture(saved_id).splitlines())
    assert manager.history_path(saved_id).exists()
    assert "renorm-saved-history" in command("_terminal_history", saved_id)
    assert "renorm-saved-history" not in manager.capture(saved_id)
    manager.tmux("send-keys", "-t", "=" + saved_id + ":", "exit", "Enter")
    def shell_exited():
        return manager.editor(second_name, expression) == ""
    wait("The restored shell did not exit", shell_exited)
    assert command("_terminal_list", second_name) == "[]"

    # Explicit interpreter selection still applies when creating a new terminal.
    explicit_id = command("_terminal_new", second_name, str(saved_venv))
    wait("Explicit interpreter terminal did not become idle",
         lambda: (row := (manager.live() or {}).get(explicit_id)) is not None
         and manager.task_state(explicit_id, row) == "IDLE")
    manager.tmux("send-keys", "-t", "=" + explicit_id + ":",
                 "printf 'CHECK explicit=%s\\n' \"$VIRTUAL_ENV\"", "Enter")
    wait("Explicit interpreter was not activated",
         lambda: f"CHECK explicit={saved_venv}" in manager.capture(explicit_id))
    manager.tmux("send-keys", "-t", "=" + explicit_id + ":", "exit", "Enter")
    wait("Explicit interpreter terminal did not exit",
         lambda: command("_terminal_list", second_name) == "[]")

    # Closing a busy terminal uses the verified pane, including when the shell
    # itself is executing a builtin and has no foreground child.
    manager.editor(second_name, """luaeval("require('renorm.terminals').action('terminal_persistent')")""")
    busy_id = wait("Terminal did not open for explicit close", lambda: manager.editor(second_name, expression))
    manager.tmux("send-keys", "-t", "=" + busy_id + ":", "read batch_answer", "Enter")
    wait("Terminal did not become busy", lambda: manager.task_state(busy_id, manager.live()[busy_id]) == "BUSY")
    with patch.object(manager, "pick", return_value="confirm") as confirm:
        manager.close_terminal(busy_id, second_name)
    assert confirm.called
    wait("The confirmed busy terminal did not close", lambda: command("_terminal_list", second_name) == "[]")
    manager.editor(second_name, """luaeval("require('renorm.terminals').action('terminal_persistent')")""")
    stop_id = wait("Terminal did not open for Stop", lambda: manager.editor(second_name, expression))
    manager.tmux("send-keys", "-t", "=" + stop_id + ":", "read batch_answer", "Enter")
    wait("Stop fixture did not become busy", lambda: manager.task_state(stop_id, manager.live()[stop_id]) == "BUSY")

    draft = fixtures[1] / "draft.txt"
    draft.write_text("original\n")
    assert manager.editor(second_name, "execute('edit ' .. fnameescape(" + repr(str(draft)) + "))") == ""
    assert manager.editor(second_name, "setline(1, 'saved from Close')") == "0"

    another = connect(fixtures[1])
    wait("Detach fixture did not gain a second client", lambda: manager.client_count(second_name) == 2
         and len(manager.client_records(second_name)) == 2)
    os.write(another.fd, b" wd")
    wait("Shared Space Detach did not offer a client-specific prefix", lambda: b"Use Ctrl-r w d" in another.output)
    assert manager.client_count(second_name) == 2 and not another.exited() and not reconnected.exited()
    os.write(another.fd, b"\x12wd")
    wait("Detach did not leave exactly one client", lambda: another.exited()
         and manager.client_count(second_name) == 1 and len(manager.client_records(second_name)) == 1)
    assert another.status == 0 and not reconnected.exited()
    terminal_pid = manager.live()[stop_id][2]
    editor_pid = manager.editor(second_name, "getpid()")
    os.write(reconnected.fd, b" wd")
    wait("Space Detach did not leave the workspace running", lambda: reconnected.exited()
         and manager.client_count(second_name) == 0 and project_status(fixtures[1]) == "Detached")
    assert reconnected.status == 0 and manager.editor(second_name, "getpid()") == editor_pid
    assert manager.live()[stop_id][2] == terminal_pid
    assert manager.task_state(stop_id, manager.live()[stop_id]) == "BUSY"
    assert draft.read_text() == "original\n"
    reconnected = connect(fixtures[1])
    wait("Reattach did not preserve the modified buffer", lambda: manager.client_count(second_name) == 1
         and manager.editor(second_name, "getline(1) . ':' . &modified") == "saved from Close:1")

    def confirm_close(client, keys):
        client.output = b""
        os.write(client.fd, keys)
        wait("Close did not offer Save, Discard, and Cancel", lambda: b"Save all" in client.output
             and b"Discard changes" in client.output and b"Cancel" in client.output)

    confirm_close(reconnected, b"\x12wc")
    os.write(reconnected.fd, b"\r")  # Default is Cancel.
    wait("Cancel did not restore the editor", lambda: b"draft.txt" in reconnected.output
         and not manager.legacy_panes(manager.panes(second_name) or []))
    assert manager.editor(second_name, "&modified") == "1"
    assert draft.read_text() == "original\n"

    confirm_close(reconnected, b" wc")
    os.write(reconnected.fd, b"s")
    wait("Save did not close the worktree", lambda: reconnected.exited() and manager.editor(second_name, "1") is None)
    assert reconnected.status == 0 and draft.read_text() == "saved from Close\n"
    reopened = connect(fixtures[1])
    wait("The saved file layout did not reopen", lambda: manager.editor(second_name, "expand('%:t')") == "draft.txt")
    assert manager.editor(second_name, "setline(1, 'discard from Close')") == "0"
    confirm_close(reopened, b"\x12wc")
    os.write(reopened.fd, b"d")
    wait("Discard did not close the worktree", lambda: reopened.exited() and manager.editor(second_name, "1") is None)
    assert reopened.status == 0 and draft.read_text() == "saved from Close\n"
    assert manager.live()[stop_id][2] == terminal_pid

    def lifecycle_cli(action, answer):
        client = Frontend([str(ROOT / "bin/renorm"), action, str(fixtures[1])], env, base)
        clients.append(client)
        stack.callback(client.cleanup)
        wait(f"{action} did not ask for confirmation", lambda: b"[y/N]" in client.output)
        os.write(client.fd, answer)
        wait(f"{action} did not return", client.exited)
        assert client.status == 0

    lifecycle_cli("stop", b"\r")
    assert manager.live()[stop_id][2] == terminal_pid
    lifecycle_cli("stop", b"y\r")
    assert command("_terminal_list", second_name) == "[]"
    assert project_status(fixtures[1]) == "Closed"
    layout = manager.read_json(manager.path(second_name) / "layout.json")
    assert str(draft) in layout["files"] and not manager.layout_terminal_ids(layout)
    lifecycle_cli("forget", b"\r")
    assert project_status(fixtures[1]) == "Closed"
    lifecycle_cli("forget", b"y\r")
    assert project_status(fixtures[1]) is None and draft.read_text() == "saved from Close\n"

    # Confirmed Close with a live native terminal and no unsaved files, on a
    # fresh workspace so no earlier flow is disturbed. qa must exit with the
    # PTY job still running, and the native tab must not be restored.
    native_client = connect(fixtures[1])
    native_count = """luaeval("require('renorm.terminals').native_count()")"""
    wait("The native Close workspace did not open", lambda: manager.editor(second_name, "1") == "1")
    wait("Editor modules were not ready", lambda: manager.editor(
        second_name, """luaeval("type(require('renorm.terminals').native_count)")""") == "function")
    manager.editor(second_name, """luaeval("require('renorm.terminals').action('terminal')")""")
    wait("The native terminal did not open", lambda: manager.editor(second_name, native_count) == "1")
    wait("The native terminal did not enter Terminal mode",
         lambda: manager.editor(second_name, "mode()") == "t")
    token = next(iter(manager.client_records(second_name)))
    with patch.object(manager, "pick", return_value="confirm") as confirm:
        manager.prepare("close", second_name, token=token)
    wait("Confirmed Close did not exit the editor with a live native terminal",
         lambda: native_client.exited() and manager.editor(second_name, "1") is None)
    assert confirm.called
    reopening = connect(fixtures[1])
    wait("Reopen after the native Close did not restore the editor",
         lambda: manager.editor(second_name, "1") == "1"
         and manager.editor(second_name, native_count) == "0")
    with patch.object(manager, "pick", return_value="confirm"):
        manager.prepare("close", second_name, token=next(iter(manager.client_records(second_name))))
    wait("Closing the reopened native workspace did not finish", reopening.exited)
    print("Darwin Close Save, Discard, and Cancel passed.")
    print("Darwin workspace concurrency, reconnect, Close and exit history passed.")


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
