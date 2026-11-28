"""Darwin workspace operations backed by the private Zellij and tmux servers."""

from contextlib import contextmanager
from functools import cached_property
import fcntl
import json
import os
import shlex
import signal
import subprocess as sp
import sys
import tempfile
import time
from types import SimpleNamespace

from renorm_manage import Manager, command


SHELL_ENV = ("PATH", "VIRTUAL_ENV", "CONDA_PREFIX", "CONDA_DEFAULT_ENV", "CONDA_SHLVL",
             "CONDA_PROMPT_MODIFIER", "ZDOTDIR")


LUA_LAUNCHER = """#!/bin/sh
directory=${0%/*}
case "$directory" in
    */mason/bin) directory="$directory/../packages/lua-language-server" ;;
esac
exec "$directory/libexec/bin/lua-language-server" "$@"
"""


def lua_launcher(runtime):
    return runtime / "mason/packages/lua-language-server/lua-language-server"


def needs_lua_launcher_repair(runtime):
    path = lua_launcher(runtime)
    return path.is_file() and path.read_text() != LUA_LAUNCHER


def repair_lua_launcher(runtime):
    if needs_lua_launcher_repair(runtime):
        path = lua_launcher(runtime)
        Manager.write_file(path, LUA_LAUNCHER)
        path.chmod(0o755)


class DarwinManager(Manager):
    @cached_property
    def boot(self):
        result = command(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"])
        result.check_returncode()
        value = result.stdout.strip()
        if not value:
            raise RuntimeError("Could not identify the current macOS boot")
        return value

    @staticmethod
    def client_process(pid):
        result = command(["/bin/ps", "-p", str(pid), "-o", "state=", "-o", "lstart="],
                         env=dict(os.environ, LC_ALL="C"))
        if result.returncode == 1 and not result.stdout.strip() and not result.stderr.strip():
            raise ProcessLookupError(pid)
        result.check_returncode()
        state, start = result.stdout.strip().split(maxsplit=1)
        return SimpleNamespace(start=start, state=state[0])

    def run_client(self, name):
        def disconnected(_signal, _frame):
            raise RuntimeError("The workspace connection closed")

        previous = signal.signal(signal.SIGHUP, disconnected)
        try:
            return super().run_client(name)
        finally:
            signal.signal(signal.SIGHUP, previous)

    def request_detach(self, token, record):
        self.send_client(token, "detach")

    def scoped(self, kind, key=None):
        return []

    def scope(self, kind, key=None):
        if kind == "backend" and not self.socket.is_symlink():
            record = self.read_json(self.socket.parent / "tmux-owner.json")
            if record and record.get("boot") == self.boot:
                if record.get("pending"):
                    return None
                try:
                    process = self.client_process(record["pid"])
                    if process.start == record["start"] and process.state != "Z":
                        return None
                except ProcessLookupError:
                    pass
            elif not record and self.socket.exists():
                return None
            return set()
        return None

    def tmux(self, *args, start=False):
        if self.socket.is_symlink():
            raise RuntimeError("Unsafe private tmux socket")
        if start:
            self.app.zellij_env(True)
            self.write_json(self.socket.parent / "tmux-owner.json", {"boot": self.boot, "pending": True})
        result = super().tmux(*args, start=start)
        if start:
            server = super().tmux("display-message", "-p", "#{pid}")
            try:
                pid = int(server.stdout.strip())
                process = self.client_process(pid)
            except (ValueError, ProcessLookupError) as error:
                raise RuntimeError("Could not verify the private tmux server") from error
            self.write_json(self.socket.parent / "tmux-owner.json",
                            {"boot": self.boot, "pid": pid, "start": process.start})
        return result

    def terminal_pid(self, pid, dead):
        return None if dead and not pid else super().terminal_pid(pid, dead)

    def terminal_record(self, record, row=None):
        record.update(boot=self.boot, archived=False, hidden=False)
        if row is not None:
            record["shell_pid"] = row[2]
        return record

    def can_restore_terminal(self, identifier, record, row):
        return not row and not record.get("archived") and bool(record.get("boot")) and record["boot"] != self.boot

    def terminal_shell_baseline(self, newest):
        baseline = json.loads(super().terminal_shell_baseline(newest))
        if newest and (path := newest.get("shell", {}).get("PATH")):
            baseline["PATH"] = path
        return json.dumps(baseline)

    def client_shell_environment(self):
        env = self.app.terminal_env()
        return {key: env.get(key, "") for key in SHELL_ENV}

    def terminal_start_options(self, identifier):
        return []

    def configure_terminal(self, identifier):
        hook = shlex.quote(shlex.join([self.entry, "_terminal_exited", identifier]))
        result = self.tmux("set-hook", "-w", "-t", "=" + identifier + ":", "pane-died",
                           f"run-shell -b {hook}")
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "Could not register terminal exit history")

    def terminal_started(self, identifier, row):
        return True

    def working(self, identifier, row):
        return "UNKNOWN"

    def terminals(self, workspace=None):
        updated = False
        with self.locked() as data:
            live = self.live()
            rows = []
            for identifier, record in data["terminals"].items():
                if workspace is not None and workspace != record["workspace"]:
                    continue
                row = live.get(identifier) if live is not None else None
                if row and row[1] and not record.get("archived"):
                    try:
                        self.archive_terminal(identifier, record, row)
                        updated = True
                    except (OSError, RuntimeError, sp.SubprocessError) as error:
                        print(f"Terminal retained: {error}", file=sys.stderr)
                if not record.get("hidden") or (row and not row[1]):
                    task = self.working(identifier, row)
                    if live is not None and self.can_restore_terminal(identifier, record, row):
                        task = "Saved"
                    if record.get("archived") and not (row and not row[1]):
                        task = "Exited"
                    rows.append(dict(record, id=identifier, task=task))
            if updated:
                self.write_index(data)
            return sorted(rows, key=lambda row: row["created"])

    def checkpoint_terminal(self, identifier, record, row):
        marker = self.terminal_marker(identifier)
        if marker.is_file() and not marker.is_symlink():
            try:
                pid, cwd, environment, end = marker.read_bytes().split(b"\0")
                if int(pid) == (row[2] or record.get("shell_pid")) and not end:
                    record.update(cwd=os.fsdecode(cwd), environment=os.fsdecode(environment))
            except (OSError, ValueError):
                pass
        self.save_history(identifier)

    def archive_terminal(self, identifier, record, row):
        self.checkpoint_terminal(identifier, record, row)
        record["archived"] = True

    def close_terminal(self, identifier, origin, token=None):
        with self.locked() as data:
            record = data["terminals"].get(identifier)
            live = self.live()
            if not record or not origin or record["workspace"] != origin or live is None:
                raise RuntimeError("Could not verify the terminal in the current project")
            row = live.get(identifier)
            if row and row[1]:
                self.archive_terminal(identifier, record, row)
            elif row or not record.get("archived"):
                raise RuntimeError("Exit the terminal shell normally before closing it. Its recovery data is retained.")
            record["hidden"] = True
            self.write_index(data)
        self.refresh_editors({origin})

    def internal(self, action, args):
        if action == "_terminal_exited":
            identifier = args[-1]
            if not self.valid_identifier(identifier):
                return
            with self.locked() as data:
                record = data["terminals"].get(identifier)
                live = self.live()
                row = live.get(identifier) if live is not None else None
                if not record or not row or not row[1] or record.get("archived"):
                    return
                self.archive_terminal(identifier, record, row)
                self.write_index(data)
            self.refresh_editors({record["workspace"]})
            return
        if action == "_terminal_cwd":
            identifier = args[0]
            with self.locked() as data:
                record = data["terminals"].get(identifier)
                live = self.live()
                if not record or record["workspace"] != self.origin() or live is None:
                    raise RuntimeError("Could not verify the terminal directory")
                row = live.get(identifier)
                if row and not row[1]:
                    result = self.tmux("display-message", "-p", "-t", "=" + identifier + ":",
                                       "#{pane_current_path}")
                    if result.returncode:
                        raise RuntimeError("Could not read the terminal directory")
                    print(result.stdout, end="")
                else:
                    print(record["cwd"])
            return
        if action == "_terminal_shell":
            workspace, identifier, venv = args
            env = self.app.terminal_env()
            for key in SHELL_ENV:
                if key in env and not env[key]:
                    del env[key]
            env.update(RENORM_ROOT=str(self.app.ROOT), RENORM_WORKSPACE=workspace,
                       RENORM_TERMINAL_ID=identifier, RENORM_TERMINAL_MARKER=str(self.terminal_marker(identifier)),
                       RENORM_PYTHON_ENV=venv, RENORM_USER_ZDOTDIR=env.get("ZDOTDIR", ""),
                       RENORM_USER_ZDOTDIR_SET=str(int("ZDOTDIR" in env)),
                       ZDOTDIR=str(self.app.ROOT / "config/shell/zsh"))
            self.app.execute("/bin/zsh", "-i", env=env)
        return super().internal(action, args)

    @contextmanager
    def startup_lock(self, name):
        path = self.path(name)
        self.private(path)
        fd = os.open(path / "startup.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def ensure_ui(self, name):
        with self.startup_lock(name):
            with self.locked() as data:
                record = data["workspaces"][name]
                if record.get("operation"):
                    raise RuntimeError("Finish the pending project operation before reopening")
                directory = record["path"]
            panes = self.panes(name)
            if panes is None:
                raise RuntimeError("Could not query the project session")
            if panes:
                return
            argv, env = self.app.zellij("attach", "--create-background", name, "--",
                                        self.entry, "_workspace_bootstrap")
            for key in tuple(env):
                if (key.startswith("ZELLIJ_") and key != "ZELLIJ_SOCKET_DIR") or key == "ZELLIJ":
                    env.pop(key)
            with tempfile.TemporaryFile() as errors:
                result = sp.run(argv, env=env, cwd=directory, stdin=sp.DEVNULL,
                                stdout=sp.DEVNULL, stderr=errors, timeout=15)
                if result.returncode:
                    errors.seek(0)
                    raise RuntimeError(errors.read().decode(errors="replace").strip() or "Could not start Zellij")
            self.wait_for(lambda: self.panes(name), "Project session did not initialize")

    @staticmethod
    def wait_for(check, message, child=None):
        deadline = time.monotonic() + 7
        while time.monotonic() < deadline:
            if child:
                child.drain_startup()
            value = check()
            if value:
                return value
            time.sleep(.05)
        raise RuntimeError(message)

    @staticmethod
    def bootstrap_pane(pane):
        return (pane.get("terminal_command") or "").endswith(" _workspace_bootstrap")

    @staticmethod
    def project_bar(pane):
        location = pane.get("plugin_url") or ""
        return (pane.get("is_plugin") and (location == "renorm-project-bar" or location.endswith("/renorm-popup.wasm"))
                and pane.get("is_selectable") is False)

    def close_startup_tab(self, name, tab, *, failed=False):
        panes = self.panes(name)
        if panes is None:
            raise RuntimeError("Could not verify the startup tab")
        current = [pane for pane in panes if pane["tab_id"] == tab]
        def owned(pane):
            if pane["is_plugin"] or self.bootstrap_pane(pane):
                return True
            return failed and (pane.get("terminal_command") or "").endswith(" _edit")
        if current and all(owned(pane) for pane in current):
            result = self.zellij("--session", name, "action", "close-tab", "--tab-id", str(tab))
            if result.returncode:
                raise RuntimeError("Could not close the startup tab")

    def client_ready(self, name, child):
        with self.startup_lock(name), child.terminal_mode():
            def ready():
                panes = self.panes(name) or []
                editors = [pane for pane in panes if self.is_editor(pane)]
                if len(editors) == 1 and self.editor(name, "1") == "1":
                    tab = editors[0]["tab_id"]
                    return any(pane["tab_id"] == tab and self.project_bar(pane) for pane in panes)
                return False

            panes = self.wait_for(lambda: self.panes(name), "Could not query attached project", child)
            placeholders = {pane["tab_id"] for pane in panes if self.bootstrap_pane(pane)}
            created = None
            try:
                self.wait_for(lambda: self.client_count(name), "Zellij client did not attach", child)
                existing = [pane for pane in panes if self.is_editor(pane)]
                if len(existing) > 1:
                    raise RuntimeError("Multiple workspace editors are running")
                if not existing:
                    # An editor crash can leave only the project's bar in its tab.
                    abandoned = {pane["tab_id"] for pane in panes if self.project_bar(pane)} - placeholders
                    for tab in abandoned:
                        self.close_startup_tab(name, tab, failed=True)
                    with self.locked() as data:
                        directory = data["workspaces"][name]["path"]
                    result = self.zellij("--session", name, "action", "new-tab", "--layout",
                                         self.app.ROOT / "config/zellij/layouts/workspace.kdl",
                                         "--cwd", directory)
                    if result.stdout.strip().isdigit():
                        created = int(result.stdout.strip())
                    if result.returncode:
                        raise RuntimeError(result.stderr.strip() or "Could not load the workspace layout")
                try:
                    self.wait_for(ready, "Workspace editor or project bar did not initialize", child)
                except RuntimeError as error:
                    observed = self.panes(name) or []
                    labels = ", ".join(str(pane.get("plugin_url") or pane.get("terminal_command") or pane.get("title"))
                                       for pane in observed)
                    raise RuntimeError(f"{error}. Visible panes: {labels or 'none'}") from error
            except (RuntimeError, OSError, sp.SubprocessError):
                if created is not None and not child.startup_input:
                    self.close_startup_tab(name, created, failed=True)
                raise
            finally:
                for tab in placeholders:
                    self.close_startup_tab(name, tab)

    def legacy_panes(self, panes):
        return [pane for pane in super().legacy_panes(panes) if not self.bootstrap_pane(pane)]

    def target(self, data, operation, name):
        panes = self.panes(name)
        if panes is None or name not in data["workspaces"]:
            raise RuntimeError("Could not verify the project UI")
        if self.legacy_panes(panes):
            raise RuntimeError("Exit the standalone shell panes before closing the project")
        editors = [pane["id"] for pane in panes if self.is_editor(pane)]
        return {"editor": bool(editors), "panes": sorted(editors),
                "terminals": sorted(key for key, row in data["terminals"].items() if row["workspace"] == name)}

    def prepare(self, operation, name, token=None, destination=None):
        if operation != "close":
            raise RuntimeError("This operation is unavailable on macOS. Use Close or exit the shell normally.")
        return super().prepare(operation, name, token, destination)

    def commit(self, payload):
        if payload["operation"] != "close":
            raise RuntimeError("This operation is unavailable on macOS")
        name = payload["name"]
        with self.startup_lock(name), self.locked() as data:
            if self.close_has_clients(name, departed=bool(payload.get("token"))):
                return
            target = self.target(data, "close", name)
            if target != payload["target"]:
                raise RuntimeError("The project changed. Review it and try again.")
            if target["editor"]:
                options = {"modified": payload["modified"], "discard": payload["discard"]}
                if self.editor(name, self.editor_expr("quit", options)) != "1":
                    raise RuntimeError("The editor changed or could not save the project layout")
                self.wait_for(lambda: not self.editor(name, "1"), "The editor did not exit")
            panes = self.panes(name)
            if panes is None:
                raise RuntimeError("Could not verify the remaining project panes")
            for tab in {pane["tab_id"] for pane in panes}:
                group = [pane for pane in panes if pane["tab_id"] == tab]
                if (any(self.project_bar(pane) or self.bootstrap_pane(pane) for pane in group)
                        and all(pane["is_plugin"] or pane.get("exited") or self.bootstrap_pane(pane)
                                for pane in group)):
                    self.zellij("--session", name, "action", "close-tab", "--tab-id", str(tab))
            live = self.live()
            for identifier in target["terminals"]:
                if live and identifier in live:
                    try:
                        self.checkpoint_terminal(identifier, data["terminals"][identifier], live[identifier])
                    except (OSError, RuntimeError, sp.SubprocessError) as error:
                        print(f"Could not checkpoint terminal history: {error}", file=sys.stderr)
            data["workspaces"][name]["closed"] = True
            self.write_index(data)
