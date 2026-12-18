#!/usr/bin/env python3
"""Verify native Zellij mouse forwarding: Ctrl-wheel modifiers and click-through."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
from renorm_test import Frontend, isolated_directory

PROBE = """\
import os, tty
log = open(os.environ["MOUSE_LOG"], "ab", buffering=0)
tty.setraw(0)
os.write(1, b"\\x1b[?1000h\\x1b[?1006h")
log.write(b"READY\\n")
while True:
    data = os.read(0, 1024)
    if not data:
        break
    log.write(b"DATA " + data.hex().encode() + b"\\n")
"""


def wait_for(log, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if log.exists() and b"READY" in log.read_bytes():
            return
        time.sleep(.05)
    raise AssertionError("Mouse probe did not start")


def run():
    with isolated_directory() as directory:
        base = Path(directory)
        config = base / "config"
        config.mkdir()
        (config / "config.kdl").write_text((ROOT / "config/zellij/config.kdl").read_text())
        probe = base / "probe.py"
        probe.write_text(PROBE)
        log = base / "mouse.log"
        layout = base / "layout.kdl"
        layout.write_text(f"""layout {{
    pane command="/usr/bin/env" focus=true {{
        args {json.dumps("MOUSE_LOG=" + str(log))} {json.dumps(sys.executable)} {json.dumps(str(probe))}
    }}
}}
""")
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("ZELLIJ", "TMUX", "XDG_"))}
        env.update(ZELLIJ_SOCKET_DIR=str(base / "sockets"), TERM="xterm-256color",
                   HOME=str(base), TMPDIR=str(base), XDG_CONFIG_HOME=str(base / "xdg/config"),
                   XDG_DATA_HOME=str(base / "xdg/data"), XDG_CACHE_HOME=str(base / "xdg/cache"),
                   XDG_STATE_HOME=str(base / "xdg/state"))
        (base / "sockets").mkdir(mode=0o700)
        name = "rt-mouse"
        client = Frontend(["zellij", "--config-dir", str(config), "--layout", str(layout),
                           "attach", "--create", name], env, base)
        try:
            wait_for(log)
            time.sleep(.4)
            os.write(client.fd, b"\x1b[<64;10;5M")
            os.write(client.fd, b"\x1b[<65;10;5M")
            os.write(client.fd, b"\x1b[<80;10;5M")
            os.write(client.fd, b"\x1b[<81;10;5M")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                client.drain()
                if log.read_bytes().count(b"DATA ") >= 4:
                    break
                time.sleep(.05)
            reported = log.read_bytes().splitlines()
        finally:
            client.cleanup()
            subprocess.run(["zellij", "--config-dir", str(config), "kill-session", name],
                           env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10, check=False)
    expected = [b"DATA 1b5b3c36343b393b344d", b"DATA 1b5b3c36353b393b344d",
                b"DATA 1b5b3c38303b313b314d", b"DATA 1b5b3c38313b313b314d"]
    assert reported[1:5] == expected, reported


def click_through():
    """The first left click on inactive content reaches a mouse-reporting program."""
    with isolated_directory() as directory:
        base = Path(directory)
        config = base / "config"
        config.mkdir()
        (config / "config.kdl").write_text((ROOT / "config/zellij/config.kdl").read_text())
        probe = base / "probe.py"
        probe.write_text(PROBE)
        logs = {name: base / f"{name}.log" for name in ("left", "right")}
        panes = []
        for name in ("left", "right"):
            focus = "focus=true " if name == "left" else ""
            panes.append(
                f'pane command="/usr/bin/env" {focus}{{\n'
                f'        args {json.dumps("MOUSE_LOG=" + str(logs[name]))} '
                f'{json.dumps(sys.executable)} {json.dumps(str(probe))}\n'
                f'    }}'
            )
        layout = base / "layout.kdl"
        layout.write_text('layout {\n    pane split_direction="vertical" {\n    '
                          + "\n    ".join(panes) + "\n    }\n}\n")
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("ZELLIJ", "TMUX", "XDG_"))}
        env.update(ZELLIJ_SOCKET_DIR=str(base / "sockets"), TERM="xterm-256color",
                   HOME=str(base), TMPDIR=str(base), XDG_CONFIG_HOME=str(base / "xdg/config"),
                   XDG_DATA_HOME=str(base / "xdg/data"), XDG_CACHE_HOME=str(base / "xdg/cache"),
                   XDG_STATE_HOME=str(base / "xdg/state"))
        (base / "sockets").mkdir(mode=0o700)
        name = "rt-click"
        client = Frontend(["zellij", "--config-dir", str(config), "--layout", str(layout),
                           "attach", "--create", name], env, base)
        try:
            for log in logs.values():
                wait_for(log)
            time.sleep(.4)
            # 100 columns: the right pane starts at column 50, its content at
            # zero-based (51, 1). The outer click at zero-based (80, 10) is
            # therefore reported locally as 1-based column 30, row 10.
            os.write(client.fd, b"\x1b[<0;81;11M")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                client.drain()
                if logs["right"].read_bytes().count(b"DATA ") >= 1:
                    break
                time.sleep(.05)
            os.write(client.fd, b"\x1b[<0;81;11m")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                client.drain()
                if logs["right"].read_bytes().count(b"DATA ") >= 2:
                    break
                time.sleep(.05)
            right = logs["right"].read_bytes().splitlines()
            left = logs["left"].read_bytes().splitlines()
        finally:
            client.cleanup()
            subprocess.run(["zellij", "--config-dir", str(config), "kill-session", name],
                           env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10, check=False)
    assert right[1:3] == [b"DATA 1b5b3c303b33303b31304d", b"DATA 1b5b3c303b33303b31306d"], right
    assert left[1:] == [], left


if __name__ == "__main__":
    if not shutil.which("zellij"):
        raise SystemExit("zellij is required")
    run()
    click_through()
    print("Ctrl-wheel modifier forwarding and first-click click-through passed.")
