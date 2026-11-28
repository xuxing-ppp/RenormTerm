#!/usr/bin/env python3
"""Exercise real Zellij clients and a private tmux job without a deployment."""

from contextlib import ExitStack
from getpass import getpass
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
NAME = "rt-smoke"
sys.path.insert(0, str(ROOT / "bin"))
from renorm_test import Frontend, isolated_directory


def smoke(folder, zellij, ssh_host=None, ssh_interactive=False):
    base = Path(folder)
    socket_dir = base / "z"
    socket_dir.mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TMUX", "ZELLIJ", "XDG_"))}
    env.update(ZELLIJ_SOCKET_DIR=str(socket_dir), TERM="xterm-256color", HOME=str(base), TMPDIR=str(base),
               **{f"XDG_{k}_HOME": str(base / k.lower()) for k in ("CONFIG", "DATA", "CACHE", "STATE")})
    config = ROOT / "config/zellij/config.kdl"
    za = [zellij, "--config", str(config)] if zellij else None
    tmux = ["tmux", "-S", str(base / "tmux"), "-f", str(ROOT / "config/tmux.conf")]
    marker = base / "progress"
    layout = base / "workspace.kdl"
    plugin = (ROOT / "config/zellij/popup/renorm-popup.wasm").as_uri()
    terminal = " ".join(map(json.dumps, [*tmux[1:], "-N", "attach-session", "-t", NAME]))
    layout.write_text(f'''layout {{
      pane size=1 {{
        plugin location={json.dumps(plugin)} {{
          project_bar "1"
        }}
      }}
      pane command={json.dumps(shutil.which("tmux") or "tmux")} {{
        args {terminal}
      }}
    }}
    ''')
    clients = []

    def call(argv, check=True):
        result = subprocess.run(argv, env=env, cwd=base, text=True, capture_output=True, timeout=12)
        if check and result.returncode:
            raise RuntimeError(f"{shlex.join(argv)}: {result.stderr.strip() or result.stdout.strip()}")
        return result

    def wait(description, predicate):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            for client in clients:
                client.drain()
            if predicate():
                return
            time.sleep(.08)
        for client in clients:
            print(f"Client exit={client.status}: {client.output[-400:]!r}", file=sys.stderr)
        if za:
            panes = call(za + ["--session", NAME, "action", "list-panes", "--all", "--json"], False)
            if not panes.returncode:
                print([(row["title"], row["is_selectable"]) for row in json.loads(panes.stdout)], file=sys.stderr)
            else:
                print(panes.stderr, file=sys.stderr)
        raise AssertionError(description)

    def history_advanced(previous):
        output = call(tmux + ["-N", "capture-pane", "-p", "-S", "-", "-t", NAME]).stdout
        return any(line.isdecimal() and int(line) > previous for line in output.splitlines())

    def count_clients():
        result = call(za + ["--session", NAME, "action", "list-clients"], check=False)
        rows = result.stdout.strip().splitlines()
        return len(rows) - 1 if rows and rows[0].startswith("CLIENT_ID") else None

    def connect(remote=False, create=False):
        argv = za + (["attach", "--create", NAME]
                     if create else ["attach", NAME])
        if remote:
            remote_env = [f"{name}={env[name]}" for name in
                          ("ZELLIJ_SOCKET_DIR", "TERM", "HOME", "TMPDIR", "XDG_CONFIG_HOME",
                           "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME")]
            options = ["-S", "none", "-o", "StrictHostKeyChecking=yes",
                       "-o", "UpdateHostKeys=no", "-o", "ConnectTimeout=5"]
            if ssh_interactive:
                options += ["-o", "PreferredAuthentications=password,keyboard-interactive",
                            "-o", "NumberOfPasswordPrompts=1"]
            else:
                options += ["-o", "BatchMode=yes"]
            argv = ["ssh", "-tt", *options, ssh_host, shlex.join(["env", *remote_env, *argv])]
        client = Frontend(argv, dict(env, HOME=str(Path.home())) if remote else env, base)
        clients.append(client)
        stack.callback(client.cleanup)
        if remote and ssh_interactive:
            wait("SSH did not offer a password prompt", lambda: client.exited()
                 or client.output.rstrip().lower().endswith(b"password:"))
            if client.exited():
                raise RuntimeError(f"SSH exited before authentication: {client.output[-400:].decode(errors='replace')}")
            password = getpass(f"SSH password for {ssh_host} (entry {len(clients) - 1}/2): ")
            os.write(client.fd, password.encode() + b"\n")
            del password
        return client

    with ExitStack() as stack:
        stack.callback(call, tmux + ["-N", "kill-server"], False)
        if za:
            stack.callback(call, za + ["delete-session", NAME], False)
            stack.callback(call, za + ["kill-session", NAME], False)
        job = f"i=0; while :; do i=$((i+1)); echo \"$i\"; echo \"$i\" > {shlex.quote(str(marker))}; sleep .2; done"
        call(tmux + ["new-session", "-d", "-s", NAME, "/bin/sh", "-c", job])
        identity = call(tmux + ["-N", "display-message", "-p", "-t", NAME, "#{pane_pid}"]).stdout
        if za:
            first = connect(create=True)
            wait("First client did not attach", lambda: count_clients() == 1)
            action = za + ["--session", NAME, "action"]
            before = json.loads(call(action + ["list-panes", "--all", "--json"]).stdout)
            initial_tab = next(pane["tab_id"] for pane in before if not pane["is_plugin"])
            call(action + ["new-tab", "--layout", str(layout), "--name", "Renorm Smoke", "--cwd", str(base)])
            call(action + ["close-tab", "--tab-id", str(initial_tab)])
            def project_bar():
                result = call(action + ["list-panes", "--all", "--json"], False)
                try:
                    for pane in json.loads(result.stdout):
                        if pane.get("is_plugin") and (pane.get("plugin_url") or "").endswith("/renorm-popup.wasm"):
                            return pane
                except (ValueError, AttributeError):
                    pass
                return None
            # This pane becomes non-selectable in the repository WASM's load callback.
            wait("The bundled WASM load callback did not run",
                 lambda: (project_bar() or {}).get("is_selectable") is False)
            wait("The Zellij pane did not attach to the private tmux",
                 lambda: bool(call(tmux + ["-N", "list-clients"]).stdout.strip()))
            second = connect(bool(ssh_host))
            wait("Second client did not attach", lambda: count_clients() == 2)
            os.write(first.fd, b"\x11")  # Zellij Ctrl-q under the checkout's on_quit=detach.
            wait("First client did not exit cleanly", lambda: first.exited() and first.status == 0)
            wait("Second client was affected by first client exit", lambda: count_clients() == 1)
            second.disconnect()
            wait("Disconnected client is still registered", lambda: second.exited() and count_clients() == 0)
            previous = int(marker.read_text().strip() or 0)
            def progressed():
                return int(marker.read_text().strip() or 0) > previous
            wait("tmux task did not advance while disconnected", progressed)
            third = connect(bool(ssh_host))
            wait("Could not reconnect", lambda: count_clients() == 1 and not third.exited())
            assert call(tmux + ["-N", "display-message", "-p", "-t", NAME, "#{pane_pid}"]).stdout == identity
            wait("No new task output after reconnecting", lambda: history_advanced(previous))
        else:
            argv = tmux + ["-N", "attach-session", "-t", NAME]
            def tmux_connect(count):
                client = Frontend(argv, env)
                clients.append(client)
                stack.callback(client.cleanup)
                wait("tmux client did not attach", lambda: tmux_clients() == count)
                return client

            def tmux_clients():
                return len(call(tmux + ["-N", "list-clients"]).stdout.splitlines())

            first = tmux_connect(1)
            second = tmux_connect(2)
            first.disconnect()
            wait("Second tmux client was affected by the first disconnect", lambda: tmux_clients() == 1)
            second.disconnect()
            wait("tmux retained the disconnected client", lambda: tmux_clients() == 0)
            previous = int(marker.read_text().strip() or 0)
            wait("tmux task stopped progressing without clients",
                 lambda: int(marker.read_text().strip() or 0) > previous)
            tmux_connect(1)
            assert call(tmux + ["-N", "display-message", "-p", "-t", NAME, "#{pane_pid}"]).stdout == identity
            wait("No new task output after reconnecting", lambda: history_advanced(previous))
    if call(tmux + ["-N", "list-sessions"], False).returncode == 0:
        raise AssertionError("Test tmux server still exists")
    if za and NAME in call(za + ["list-sessions", "--no-formatting"], False).stdout:
        raise AssertionError("Test Zellij session still exists")
    if za:
        print(f"Private tmux, WASM, two clients, disconnect and reconnect passed ({'SSH' if ssh_host else 'local PTY'}).")
    else:
        print("Private tmux two-client isolation, task persistence and PTY reconnect passed.")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zellij", default=shutil.which("zellij"))
    parser.add_argument("--ssh", metavar="LOCAL_SSH_TARGET")
    parser.add_argument("--ssh-interactive", action="store_true", help="prompt locally for each SSH password")
    parser.add_argument("--tmux-only", action="store_true")
    args = parser.parse_args()
    if args.ssh_interactive and (not args.ssh or not sys.stdin.isatty()):
        parser.error("--ssh-interactive requires --ssh and a local terminal")
    if args.tmux_only and args.ssh:
        parser.error("--ssh requires Zellij")
    if not (args.zellij or args.tmux_only):
        parser.error("supply the path to the locked Zellij")
    def abort(number, _frame):
        raise SystemExit(128 + number)
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, abort)
    with isolated_directory() as folder:
        smoke(folder, None if args.tmux_only else str(Path(args.zellij).resolve()), args.ssh, args.ssh_interactive)
