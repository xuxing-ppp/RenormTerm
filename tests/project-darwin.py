#!/usr/bin/env python3
"""Exercise the deployed macOS workspace with its own sockets, PTYs and projects."""

from contextlib import ExitStack
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import time

from runtime_copy import copy_runtime

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
from renorm_test import Frontend, isolated_directory


def load_app():
    loader = importlib.machinery.SourceFileLoader("renorm_fixture", str(ROOT / "bin/renorm"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    app = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = app
    loader.exec_module(app)
    return app


def smoke(base, runtime, stack):
    env = {key: value for key, value in os.environ.items() if not key.startswith(("XDG_", "ZELLIJ", "TMUX", "RENORM_"))}
    env.update({f"XDG_{key}_HOME": str(base / key.lower()) for key in ("CONFIG", "DATA", "STATE", "CACHE")})
    env.update(XDG_RUNTIME_DIR=str(base / "run"), TMPDIR=str(base), TERM="xterm-256color",
               RENORM_PYTHON=sys.executable, ZDOTDIR=str(base / "zsh"))
    os.environ.clear()
    os.environ.update(env)
    app = load_app()
    copy_runtime(runtime, app.RUNTIME_DATA)
    app.RUNTIME.mkdir(mode=0o700)
    fixtures = [base / "project-a", base / "project-b"]
    for folder in fixtures:
        folder.mkdir()
    first_name, second_name = (app.manager().workspace_name(folder) for folder in fixtures)
    manager = app.manager()
    clients = []

    def command(*args):
        return subprocess.check_output([str(ROOT / "bin/renorm"), *args], text=True, timeout=15).strip()

    def connect(directory):
        client = Frontend([str(ROOT / "bin/renorm"), str(directory)], env, base)
        clients.append(client)
        stack.callback(client.cleanup)
        return client

    def wait(message, check):
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            for client in clients:
                client.drain()
            if check():
                return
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
    second = connect(fixtures[0])
    wait("Two concurrent clients did not attach", lambda: manager.client_count(first_name) == 2
         and manager.editor(first_name, "1") == "1" and not any(
             manager.bootstrap_pane(pane) for pane in manager.panes(first_name) or []))
    panes = manager.panes(first_name)
    assert len({pane["tab_id"] for pane in panes}) == 1, panes
    assert sum(manager.is_editor(pane) for pane in panes) == 1, panes
    identifier = command("_terminal_new", first_name)
    pid = manager.live()[identifier][2]
    manager.tmux("send-keys", "-t", "=" + identifier + ":", "printf 'renorm-darwin-history\\n'", "Enter")
    wait("Shell command did not run", lambda: "\nrenorm-darwin-history\n" in command("_terminal_history", identifier))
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
    manager.switch(first_name, second_name, token)
    wait("Client did not switch projects", lambda: manager.client_count(second_name) == 1
         and manager.editor(second_name, "1") == "1" and manager.editor(first_name, "1") is None)
    assert not reconnected.exited()
    assert manager.live()[identifier][2] == pid
    manager.tmux("send-keys", "-t", "=" + identifier + ":", "exit", "Enter")

    def archived():
        with manager.locked() as index:
            return index["terminals"][identifier].get("archived")
    wait("Shell exit did not archive history automatically", archived)
    assert "renorm-darwin-history" in manager.history(identifier, live=False)

    draft = fixtures[1] / "draft.txt"
    draft.write_text("original\n")
    assert manager.editor(second_name, "execute('edit ' .. fnameescape(" + repr(str(draft)) + "))") == ""
    assert manager.editor(second_name, "setline(1, 'saved from Close')") == "0"

    def confirm_close(client, keys):
        client.output = b""
        os.write(client.fd, keys)
        wait("Close did not offer Save, Discard, and Cancel", lambda: b"Save all" in client.output
             and b"Discard changes" in client.output and b"Cancel" in client.output)

    confirm_close(reconnected, b"\x12wq")
    os.write(reconnected.fd, b"\r")  # Default is Cancel.
    wait("Cancel did not restore the editor", lambda: b"draft.txt" in reconnected.output
         and not manager.legacy_panes(manager.panes(second_name) or []))
    assert manager.editor(second_name, "&modified") == "1"
    assert draft.read_text() == "original\n"

    confirm_close(reconnected, b" wq")
    os.write(reconnected.fd, b"s")
    wait("Save did not close the worktree", lambda: reconnected.exited() and manager.editor(second_name, "1") is None)
    assert reconnected.status == 0 and draft.read_text() == "saved from Close\n"
    reopened = connect(fixtures[1])
    wait("The saved file layout did not reopen", lambda: manager.editor(second_name, "expand('%:t')") == "draft.txt")
    assert manager.editor(second_name, "setline(1, 'discard from Close')") == "0"
    confirm_close(reopened, b"\x12wq")
    os.write(reopened.fd, b"d")
    wait("Discard did not close the worktree", lambda: reopened.exited() and manager.editor(second_name, "1") is None)
    assert reopened.status == 0 and draft.read_text() == "saved from Close\n"
    print("Darwin Close Save, Discard, and Cancel passed.")
    print("Darwin workspace concurrency, reconnect, Close and exit history passed.")


if __name__ == "__main__":
    if sys.platform != "darwin":
        raise SystemExit("This test requires macOS")
    deployed = load_app()
    runtime = Path(sys.argv[1]) if len(sys.argv) == 2 else deployed.RUNTIME_DATA
    with ExitStack() as stack:
        base = Path(stack.enter_context(isolated_directory()))
        smoke(base, runtime, stack)
