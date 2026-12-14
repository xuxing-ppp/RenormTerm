"""Darwin workspace operations backed by the private Zellij and tmux servers."""

from contextlib import contextmanager
from functools import cached_property
import fcntl
import copy
import json
import os
import signal
import subprocess as sp
import sys
import tempfile
import time
from types import SimpleNamespace

import renorm_managed
from renorm_manage import Manager, command, dependency_preflight


SHELL_ENV = ("PATH", "VIRTUAL_ENV", "CONDA_PREFIX", "CONDA_DEFAULT_ENV", "CONDA_SHLVL",
             "CONDA_PROMPT_MODIFIER", "ZDOTDIR")
EDITOR_INSTANCE = "renorm_lifecycle_instance"


class DarwinManager(Manager):
    def zellij(self, *args, **options):
        try:
            return super().zellij(*args, **options)
        except FileNotFoundError as error:
            if error.filename != "zellij":
                raise
            raise FileNotFoundError("Zellij is unavailable. Install or repair the RenormTerm runtime.") from error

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

    def backend_owner(self):
        """Return whether tmux-owner.json proves a live private backend.

        ``True`` is a matching live owner, ``False`` is verified stale evidence
        and ``None`` means ownership is pending or cannot be verified.
        """
        if self.socket.is_symlink():
            return None
        record = self.read_json(self.socket.parent / "tmux-owner.json")
        if record is None:
            return None if self.socket.exists() else False
        if not isinstance(record, dict) or not record or not isinstance(record.get("boot"), str):
            return None
        try:
            if record.get("boot") != self.boot:
                return False
            if record.get("pending"):
                return None
            process = self.client_process(record["pid"])
            if process.start == record["start"] and process.state != "Z":
                return True
        except ProcessLookupError:
            return False
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            return None
        return False

    def scope(self, kind, key=None):
        if kind == "backend":
            owner = self.backend_owner()
            return None if owner is not False else set()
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

    def terminal_shell_baseline(self, newest):
        baseline = json.loads(super().terminal_shell_baseline(newest))
        if newest and (path := newest.get("shell", {}).get("PATH")):
            baseline["PATH"] = path
        return json.dumps(baseline)

    def client_shell_environment(self):
        env = self.app.terminal_env()
        return {key: env.get(key, "") for key in SHELL_ENV}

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
        failure = None
        self.created = False
        with renorm_managed.workspace_start(self.app), self.startup_lock(name):
            try:
                self.validation = dependency_preflight(self.app, "workspace",
                                                       recover=False)
            except (OSError, RuntimeError, sp.SubprocessError) as error:
                failure = error
            else:
                with self.locked() as data:
                    record = data["workspaces"][name]
                    if record.get("operation"):
                        raise RuntimeError("Finish the pending project operation before reopening")
                    directory = record["path"]
                panes = self.panes(name)
                if panes is None:
                    raise RuntimeError("Could not query the project session")
                if not panes:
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
                    self.created = True
                    self.wait_for(lambda: self.panes(name), "Project session did not initialize")
        if failure is not None:
            dependency_preflight(self.app, "workspace", recover=True)
        elif self.created:
            self.print_startup_summary()

    @staticmethod
    def wait_for(check, message, child=None, timeout=7):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if child:
                child.drain_startup()
            value = check()
            if value:
                return value
            time.sleep(.05)
        raise RuntimeError(message() if callable(message) else message)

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
            state = {"reason": "editor pane"}

            def ready():
                panes = self.panes(name) or []
                editors = [pane for pane in panes if self.is_editor(pane)]
                if len(editors) != 1:
                    state["reason"] = "editor pane"
                    return False
                if self.editor(name, "1", timeout=3) != "1":
                    state["reason"] = "editor RPC"
                    return False
                tab = editors[0]["tab_id"]
                if not any(pane["tab_id"] == tab and self.project_bar(pane) for pane in panes):
                    state["reason"] = "project bar"
                    return False
                state["reason"] = "editor or project bar"
                return True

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
                    # The pane appears before Neovim finishes loading. Give
                    # layout startup and editor startup separate, named budgets
                    # so a cold start is reported as the condition that failed.
                    self.wait_for(lambda: any(self.is_editor(pane) for pane in self.panes(name) or []),
                                  "Workspace editor pane did not appear", child, timeout=10)
                    self.wait_for(ready, lambda: f"Workspace {state['reason']} did not initialize",
                                  child, timeout=15)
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
        if operation == "terminal":
            return super().target(data, operation, name)
        panes = self.panes(name)
        if panes is None or name not in data["workspaces"]:
            raise RuntimeError("Could not verify the project UI")
        identifiers = sorted(key for key, row in data["terminals"].items() if row["workspace"] == name)
        project = data["workspaces"][name]
        if project.get("operation") not in (None, operation):
            raise RuntimeError(f'Finish the pending {project["operation"]} first.')
        if self.legacy_panes(panes):
            raise RuntimeError("Exit the user shell panes before closing the project")
        editors = [pane["id"] for pane in panes if self.is_editor(pane)]
        instance = None
        if editors:
            code = (f"(function() vim.g.{EDITOR_INSTANCE} = vim.g.{EDITOR_INSTANCE} or "
                    f"tostring(vim.fn.getpid()) .. ':' .. tostring(vim.uv.hrtime()); "
                    f"return vim.g.{EDITOR_INSTANCE} end)()")
            instance = self.editor(name, "luaeval(" + json.dumps(code) + ")")
            if not instance:
                raise RuntimeError("Could not verify the editor process instance")
        target = {"editor": bool(editors), "panes": sorted(editors),
                  "instance": instance, "terminals": identifiers, "legacy": []}
        if operation in ("stop", "forget"):
            clients = sorted(self.client_records(name))
            if self.client_count(name) != len(clients):
                raise RuntimeError("Could not verify all workspace clients")
            target["clients"] = clients
        return target

    def dispatch_commit(self, payload):
        if payload["operation"] in ("stop", "forget") and payload["token"]:
            name, token = payload["name"], payload["token"]
            count = self.client_count(name)
            if count is None:
                raise RuntimeError("Could not verify the connected clients")
            prepared = dict(payload["target"])
            prepared["clients"] = [client for client in prepared["clients"] if client != token]
            self.leave_client(name, token, count, payload=dict(payload, target=prepared))
            return
        return self.commit(payload)

    def delete_recovery_session(self, name):
        super().delete_recovery_session(name)
        sessions = self.zellij_sessions()
        if sessions is None or name in sessions:
            raise RuntimeError("Could not remove the saved Zellij session")

    def stop_scope(self, kind, key="", expected=None):
        return

    def commit(self, payload):
        name, operation = payload["name"], payload["operation"]
        if operation == "terminal":
            return super().commit(payload)
        with self.locked() as data:
            snapshot = copy.deepcopy(data)
        target = self.target(snapshot, operation, name)
        if target != payload["target"]:
            raise RuntimeError("The project changed. Review it and try again.")
        with self.locked() as data:
            if operation in ("stop", "forget"):
                current = self.target(data, operation, name)
                if current != target:
                    raise RuntimeError("The project changed. Review it and try again.")
            if operation == "close" and self.close_has_clients(name, departed=bool(payload.get("token"))):
                return
            if target["editor"]:
                options = {"modified": payload["modified"], "discard": payload["discard"]}
                same_editor = f"get(g:, '{EDITOR_INSTANCE}', '') ==# {json.dumps(target['instance'])}"
                if self.editor(name, same_editor + " ? " + self.editor_expr("quit", options) + " : 0") != "1":
                    raise RuntimeError("The editor changed or could not save the project layout")
                self.wait_for(lambda: not self.editor(name, "1"), "The editor did not exit")
            if operation in ("stop", "forget") and target["clients"]:
                for token, client in self.client_records(name).items():
                    if token in target["clients"]:
                        self.request_detach(token, client)
                self.wait_for(lambda: self.client_count(name) == 0, "The workspace clients did not leave")
            panes = self.panes(name)
            if panes is None:
                raise RuntimeError("Could not verify the remaining project panes")
            managers = self.manager_panes(panes)
            for pane in managers:
                result = self.zellij("--session", name, "action", "close-pane",
                                     "--pane-id", f"terminal_{pane['id']}")
                if result.returncode:
                    raise RuntimeError("Could not close the RenormTerm Manager pane")
            if managers:
                self.wait_for(
                    lambda: not self.manager_panes(self.panes(name) or []),
                    "The RenormTerm Manager pane did not close")
                panes = self.panes(name)
                if panes is None:
                    raise RuntimeError("Could not verify the remaining project panes")
            for tab in {pane["tab_id"] for pane in panes}:
                group = [pane for pane in panes if pane["tab_id"] == tab]
                if ((operation in ("stop", "forget")
                     or any(self.project_bar(pane) or self.bootstrap_pane(pane) for pane in group))
                        and all(pane["is_plugin"] or pane.get("exited") or self.bootstrap_pane(pane)
                                for pane in group)):
                    self.zellij("--session", name, "action", "close-tab", "--tab-id", str(tab))
            project = data["workspaces"][name]
            if operation == "close":
                self.wait_for(lambda: self.panes(name) == [], "The workspace UI did not close; recovery was retained")
                project["closed"] = True
                self.write_index(data)
                self.tidy_backend()
                return
            self.wait_for(lambda: self.panes(name) == [], "The workspace UI did not close; recovery was retained")
            live = self.live()
            if target["terminals"] and live is None:
                raise RuntimeError("Could not verify the private tmux service")
            live = live or {}
            layout = self.path(name) / "layout.json"
            self.private(layout.parent)
            try:
                previous = self.read_json(layout)
            except (ValueError, UnicodeError):
                previous = None
            for identifier in target["terminals"]:
                self.end_terminal(data, identifier, live)
                self.write_index(data)
            if operation == "forget":
                self.forget_recovery(data, name)
            else:
                removed = {ref for ref in self.layout_terminal_ids(previous) if ref not in data["terminals"]}
                self.write_json(layout, self.file_layout(previous, removed))
                project["closed"] = True
                project.pop("operation", None)
            self.write_index(data)
            self.tidy_backend()
