"""Real-lock and process fixtures for startup/maintenance coordination tests.

The fake Zellij/tmux tools create real Unix sockets and long-lived server
processes so direct activity evidence, flock waiting and crash survival are
exercised without touching the host installation or user runtime.
"""

import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from types import SimpleNamespace

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))
import refactor_isolation as isolation


SERVER = r'''
import os
import signal
import socket
import sys
import time
from pathlib import Path


def main():
    path = Path(sys.argv[sys.argv.index("--server") + 1])
    pid_file = os.environ.get("FAKE_PID_FILE")
    if pid_file:
        Path(pid_file).parent.mkdir(parents=True, exist_ok=True)
        Path(pid_file).write_text(str(os.getpid()))
    delay = float(os.environ.get("FAKE_SERVER_DELAY", "0") or 0)
    if delay:
        time.sleep(delay)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen(32)

    def stop(*_args):
        try:
            listener.close()
        except OSError:
            pass
        try:
            path.unlink()
        except OSError:
            pass
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    while True:
        time.sleep(0.2)


if __name__ == "__main__":
    main()
'''


ZELLIJ = r'''#!/usr/bin/env python3
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

args = sys.argv[1:]
root = Path(os.environ["FAKE_SOCKET_ROOT"])
state = Path(os.environ["FAKE_TOOL_STATE"])
sessions = state / "zellij-sessions"
sessions.mkdir(mode=0o700, parents=True, exist_ok=True)
(state / "zellij.log").open("a").write(json.dumps(args) + "\n")


def meta(name):
    return sessions / (name + ".json")


def session_data(name):
    path = meta(name)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text())
    except ValueError:
        return None


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def live(name):
    data = session_data(name)
    if not data or not pid_alive(data["pid"]):
        return False
    return Path(data["socket"]).exists()


def remove_session(name):
    data = session_data(name)
    if data:
        try:
            os.kill(data["pid"], 15)
        except OSError:
            pass
        try:
            Path(data["socket"]).unlink()
        except OSError:
            pass
        try:
            meta(name).unlink()
        except OSError:
            pass


if args[:1] == ["list-sessions"]:
    print("no active zellij sessions found")
elif args[:1] == ["attach"]:
    name = args[2] if len(args) > 2 and args[1] == "--create-background" else args[1]
    if not live(name):
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(root, 0o700)
        contract = root / "contract_version_1"
        contract.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(contract, 0o700)
        socket_path = contract / name
        pid_file = state / "zellij-pids" / (name + ".pid")
        pid_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        env = dict(os.environ)
        env["ZELLIJ_SESSION_NAME"] = name
        env["FAKE_PID_FILE"] = str(pid_file)
        server = Path(__file__).with_name("server.py")
        proc = subprocess.Popen(
            [sys.executable, "-B", str(server), "--server", str(socket_path)],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
        deadline = time.time() + 3
        while not pid_file.exists() and time.time() < deadline:
            time.sleep(0.01)
        meta(name).write_text(json.dumps({
            "pid": proc.pid, "socket": str(socket_path), "session": name}))
        (state / "attach-started").write_text(name)
elif "--session" in args and "list-panes" in args:
    name = args[args.index("--session") + 1]
    if live(name):
        print(json.dumps([{
            "id": 1, "is_plugin": False, "exited": False,
            "terminal_command": str(Path(os.environ["RENORM_TEST_ENTRY"])) + " _edit",
            "pane_command": "nvim",
        }]))
    else:
        print("no active session", file=sys.stderr)
        sys.exit(1)
elif "--session" in args and "list-clients" in args:
    name = args[args.index("--session") + 1]
    if live(name):
        print("CLIENT_ID ZELLIJ_PANE_ID RUNNING_COMMAND")
        print("1 terminal_1 nvim")
    else:
        print("no active session", file=sys.stderr)
        sys.exit(1)
elif args[:1] == ["delete-session"]:
    remove_session(args[1])
'''


TMUX = r'''#!/usr/bin/env python3
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

args = sys.argv[1:]
socket_path = Path(args[args.index("-S") + 1])
state = Path(os.environ["FAKE_TOOL_STATE"])
folder = state / "tmux"
folder.mkdir(mode=0o700, parents=True, exist_ok=True)
key = hashlib.sha256(os.fsencode(str(socket_path))).hexdigest()[:16]
meta_path = folder / (key + ".json")
pid_file = folder / (key + ".pid")
(state / "tmux.log").open("a").write(json.dumps(args) + "\n")
commands = {"new-session", "display-message", "list-panes", "kill-session"}
command = next((item for item in args if item in commands), None)


def data():
    if not meta_path.is_file():
        return None
    try:
        return json.loads(meta_path.read_text())
    except ValueError:
        return None


def alive():
    record = data()
    if not record:
        return False
    try:
        os.kill(record["pid"], 0)
        return True
    except OSError:
        return False


def socket_live():
    if not alive() or not socket_path.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.2)
            probe.connect(str(socket_path))
        return True
    except OSError:
        return False


if command == "new-session":
    session = args[args.index("-s") + 1] if "-s" in args else "0"
    env = dict(os.environ)
    env["FAKE_PID_FILE"] = str(pid_file)
    env.pop("ZELLIJ_SESSION_NAME", None)
    server = Path(__file__).with_name("server.py")
    proc = subprocess.Popen(
        [sys.executable, "-B", str(server), "--server", str(socket_path)],
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.time() + 3
    while not pid_file.exists() and time.time() < deadline:
        time.sleep(0.01)
    meta_path.write_text(json.dumps({
        "session": session, "pid": proc.pid, "socket": str(socket_path)}))
    (state / "tmux-started").write_text(session)
elif command == "display-message":
    record = data()
    if not record or not alive():
        sys.exit(1)
    print(record["pid"])
elif command == "list-panes":
    if socket_live():
        record = data()
        print(f'{record["session"]}\t0\t0\t{record["pid"]}\t/dev/null\t0')
    else:
        print("no server running", file=sys.stderr)
        sys.exit(1)
elif command == "kill-session":
    record = data()
    if record:
        try:
            os.kill(record["pid"], signal.SIGTERM)
        except OSError:
            pass
        try:
            socket_path.unlink()
        except OSError:
            pass
        for path in (meta_path, pid_file):
            try:
                path.unlink()
            except OSError:
                pass
'''


def layout_from_env():
    root = Path(os.environ["LOCK_ROOT"])
    values = {
        "root": root,
        "home": root / "home",
        "config": root / "config",
        "data": root / "data",
        "state": root / "state",
        "cache": root / "cache",
        "run": root / "run",
        "tmp": root / "tmp",
        "bin": root / "bin",
    }
    return SimpleNamespace(**values)


def make_tools(directory):
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    tools = {}
    for name, body in (("server.py", SERVER), ("zellij", ZELLIJ), ("tmux", TMUX)):
        path = directory / name
        path.write_text(body)
        if name != "server.py":
            path.chmod(0o755)
        tools[name] = path
    return tools


def make_app(layout, tools, startup_validation=None):
    import renorm_platform

    state = layout.state / "renormterm"
    cache = layout.cache / "renormterm"
    data = layout.data / "renormterm"
    config = layout.config / "renormterm"
    sockets = renorm_platform.socket_root(
        layout.run, layout.cache, False, namespace=state)

    def tool_env():
        env = dict(os.environ)
        env.update({
            "FAKE_SOCKET_ROOT": str(sockets),
            "FAKE_TOOL_STATE": str(state / "fake-tools"),
            "PATH": str(tools["zellij"].parent) + os.pathsep + env.get("PATH", ""),
            "RENORM_TEST_ENTRY": str(ROOT / "bin/renorm"),
        })
        env.pop("ZELLIJ_SESSION_NAME", None)
        return env

    def zellij_env(make=True):
        if make:
            sockets.mkdir(mode=0o700, parents=True, exist_ok=True)
        env = tool_env()
        env["ZELLIJ_SOCKET_DIR"] = str(sockets)
        return env

    def zellij(*args, **_options):
        return [str(tools["zellij"]), *map(str, args)], zellij_env(True)

    return SimpleNamespace(
        ROOT=ROOT, HOME=layout.home, CONFIG=config, DATA=data, STATE=state,
        CACHE=cache, RUNTIME=layout.run, RUNTIME_DATA=data / "runtime",
        MANIFEST=state / "deployment.json", ENTRY=ROOT / "bin/renorm",
        APP="renormterm", host=renorm_platform,
        SHELL_BASELINE="RENORM_SHELL_BASELINE",
        manifest=lambda: {},
        shell_baseline=lambda: "{}",
        terminal_env=tool_env,
        zellij_env=zellij_env,
        zellij=zellij,
        tool_command=lambda name: str(tools.get(name, name)),
        startup_validation=startup_validation,
        sockets=sockets,
        tools=tools,
    )


def manager_for(app):
    from renorm_macos import DarwinManager
    from renorm_manage import Manager

    manager = (DarwinManager if app.host.DARWIN else Manager)(app)
    manager.scope = lambda kind, key="": set()
    manager.scoped = lambda *args, **kwargs: []
    return manager


def child_env(layout, tools, **extra):
    values = dict(layout.env)
    values.update({
        "LOCK_ROOT": str(layout.root),
        "LOCK_TOOLS": str(tools["zellij"].parent),
        "LOCK_TESTS": str(ROOT / "tests"),
        "LOCK_BIN": str(ROOT / "bin"),
    })
    values.update(extra)
    return values


def run_child(script, layout, tools, *, timeout=15, **extra):
    return subprocess.run(
        [sys.executable, "-B", "-c", script],
        env=child_env(layout, tools, **extra),
        cwd=str(layout.root), capture_output=True, text=True, timeout=timeout)


CHILD_PRELUDE = """
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.environ["LOCK_TESTS"])
sys.path.insert(0, os.environ["LOCK_BIN"])
import refactor_lock as fixture

layout = fixture.layout_from_env()
tools = {
    "zellij": Path(os.environ["LOCK_TOOLS"]) / "zellij",
    "tmux": Path(os.environ["LOCK_TOOLS"]) / "tmux",
}
"""


def stop_tool_servers(layout, *, kill=True, unlink=False):
    """Terminate fake Zellij/tmux server processes created for a layout."""
    state = layout.state / "renormterm" / "fake-tools"
    pids = set()
    for path in list((state / "zellij-sessions").glob("*.json")) if (state / "zellij-sessions").is_dir() else []:
        try:
            pids.add(int(json.loads(path.read_text())["pid"]))
        except (OSError, ValueError, KeyError):
            pass
    for path in list((state / "tmux").glob("*.json")) if (state / "tmux").is_dir() else []:
        try:
            pids.add(int(json.loads(path.read_text())["pid"]))
        except (OSError, ValueError, KeyError):
            pass
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL if kill else signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if not any(_pid_exists(pid) for pid in pids):
            break
        time.sleep(0.02)
    if unlink:
        sockets = None
        try:
            sockets = make_app_layout_sockets(layout)
        except Exception:
            sockets = None
        if sockets is not None and sockets.exists():
            for path in sockets.rglob("*"):
                if path.is_socket() or path.is_file():
                    try:
                        path.unlink()
                    except OSError:
                        pass


def make_app_layout_sockets(layout):
    import renorm_platform

    state = layout.state / "renormterm"
    return renorm_platform.socket_root(layout.run, layout.cache, False, namespace=state)


def _pid_exists(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
