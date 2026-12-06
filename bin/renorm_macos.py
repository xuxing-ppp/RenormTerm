"""Darwin workspace operations backed by the private Zellij and tmux servers."""

from contextlib import contextmanager
from functools import cached_property
import fcntl
import json
import os
import shlex
import stat
import signal
import subprocess as sp
import sys
import tempfile
import time
from types import SimpleNamespace

import renorm_managed
from renorm_manage import Manager, command


SHELL_ENV = ("PATH", "VIRTUAL_ENV", "CONDA_PREFIX", "CONDA_DEFAULT_ENV", "CONDA_SHLVL",
             "CONDA_PROMPT_MODIFIER", "ZDOTDIR")
EDITOR_INSTANCE = "renorm_lifecycle_instance"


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
    def zellij(self, *args, **options):
        try:
            return super().zellij(*args, **options)
        except FileNotFoundError as error:
            if error.filename != "zellij":
                raise
            raise FileNotFoundError("Zellij is unavailable. Install or repair the RenormTerm runtime.") from error

    def native(self, *args):
        result = sp.run([self.app.RUNTIME_DATA / "native/renorm-macos", *args], text=True,
                        errors="replace", capture_output=True, timeout=1)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "macOS process query failed")
        return result.stdout.strip()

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
        record["boot"] = self.boot
        if row is not None:
            record["shell_pid"] = row[2]
            record.pop("exit", None)
            record.pop("release_requested", None)
            record.pop("history_final", None)
            record.pop("release_error", None)
        return record

    def history_identity(self, identifier):
        mark = self.read_terminal_checkpoint(identifier)
        return mark.identity if mark else None

    def can_restore_terminal(self, identifier, record, row):
        return not row and (record.get("exit") == "released"
                            or (record.get("boot") and record["boot"] != self.boot))

    def terminal_shell_baseline(self, newest):
        baseline = json.loads(super().terminal_shell_baseline(newest))
        if newest and (path := newest.get("shell", {}).get("PATH")):
            baseline["PATH"] = path
        return json.dumps(baseline)

    def client_shell_environment(self):
        env = self.app.terminal_env()
        return {key: env.get(key, "") for key in SHELL_ENV}

    def terminal_start_options(self, identifier):
        fifo = self.release_pipe(identifier)
        fifo.unlink(missing_ok=True)
        self.release_ready_path(identifier).unlink(missing_ok=True)
        self.release_ack_path(identifier).unlink(missing_ok=True)
        os.mkfifo(fifo, 0o600)
        hook = shlex.quote(shlex.join([self.entry, "_terminal_exited", "all"]))
        return ["set-hook", "-g", "pane-died", f"run-shell -b {hook}", ";"]

    def release_pipe(self, identifier):
        return self.terminal_marker(identifier).with_name(f"terminal-{identifier}.release")

    def release_ack_path(self, identifier):
        return self.terminal_marker(identifier).with_name(f"terminal-{identifier}.release-ack")

    def release_ready_path(self, identifier):
        return self.terminal_marker(identifier).with_name(f"terminal-{identifier}.release-ready")

    def release_ack(self, identifier):
        path = self.release_ack_path(identifier)
        try:
            return path.read_text().strip() or None
        except OSError:
            return None

    def release_pending(self, identifier, record):
        request = record.get("release_requested")
        if not isinstance(request, dict):
            return False
        return self.release_ack(identifier) != request.get("token")

    def release_idle(self, data, identifier, record, row):
        mark = self.read_terminal_checkpoint(identifier)
        try:
            ready = self.release_ready_path(identifier).lstat()
            ready_ok = stat.S_ISREG(ready.st_mode) and ready.st_uid == os.getuid()
        except OSError:
            ready_ok = False
        if (record.get("pinned") or row[0] or self.release_pending(identifier, record)
                or not ready_ok or not mark or mark.phase != "prompt" or mark.pid != row[2]
                or self.task_state(identifier, row) != "IDLE" or mark != self.read_terminal_checkpoint(identifier)):
            return False
        try:
            self.save_history(identifier)
        except (OSError, RuntimeError, sp.SubprocessError) as error:
            record["release_error"] = "history_save_failed"
            self.write_index(data)
            print(f'{record["name"]} history could not be saved; retained: {error}', file=sys.stderr)
            return False
        record.pop("release_error", None)
        expires = time.time() + 2
        token = os.urandom(8).hex()
        record["release_requested"] = {"generation": mark.generation, "token": token,
                                       "pid": mark.pid, "identity": mark.identity,
                                       "expires": expires}
        self.write_index(data)
        self.release_ack_path(identifier).unlink(missing_ok=True)
        try:
            fifo = self.release_pipe(identifier)
            if not stat.S_ISFIFO(fifo.lstat().st_mode):
                raise OSError("release pipe is unavailable")
            fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            try:
                if not stat.S_ISFIFO(os.fstat(fd).st_mode):
                    raise OSError("release pipe changed")
                os.write(fd, f"{mark.generation} {token} {expires:.6f}\n".encode("ascii"))
            finally:
                os.close(fd)
        except OSError:
            record.pop("release_requested", None)
            self.write_index(data)
            return False
        return True

    def configure_terminal(self, identifier):
        pane = "=" + identifier + ":"
        result = self.tmux("set-option", "-p", "-t", pane, "@renorm-terminal", identifier)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "Could not register terminal")

    def terminal_started(self, identifier, row):
        return True

    def task_state(self, identifier, row):
        mark = self.read_terminal_checkpoint(identifier)
        if not row or row[1] or not mark or mark.pid != row[2]:
            return "UNKNOWN"
        try:
            observed = self.native("shell-state", mark.identity, row[3])
        except (OSError, RuntimeError, sp.SubprocessError):
            return "UNKNOWN"
        if mark != self.read_terminal_checkpoint(identifier):
            return "UNKNOWN"
        if observed == "busy" or mark.phase == "command":
            return "BUSY"
        return "IDLE" if observed == "waiting" and mark.phase == "prompt" else "UNKNOWN"

    def settle_exits(self, data, live, *, workspace=None, dry=False):
        if live is None:
            return
        dirty = False
        for identifier, record in list(data["terminals"].items()):
            name = record["workspace"]
            if workspace is not None and workspace != name:
                continue
            row = live.get(identifier)
            if row and not row[1]:
                request = record.get("release_requested")
                if request and not self.release_pending(identifier, record):
                    record.pop("release_requested", None)
                    self.release_ack_path(identifier).unlink(missing_ok=True)
                    dirty = True
                continue
            outcome = record.get("exit")
            request = record.get("release_requested")
            if not row and not outcome and request and self.release_pending(identifier, record):
                # A requested release completed after tmux removed the pane.
                # The pre-release history is durable; keep the logical terminal.
                outcome = "released"
                if not dry:
                    record.update(exit=outcome, saved=True)
                    dirty = True
            elif not row and not outcome and record.get("shell_pid") and not record.get("saved"):
                # The private backend disappeared before the pane-died hook
                # could record the transition. The started shell is gone.
                outcome = "ended"
                if not dry:
                    record["exit"] = outcome
                    dirty = True
            if row and not outcome:
                mark = self.read_terminal_checkpoint(identifier)
                if request and self.release_pending(identifier, record):
                    if not dry:
                        record["saved"] = True
                    outcome = "released"
                elif (mark and mark.phase == "released" and mark.pid == record.get("shell_pid")
                        and record.get("boot") == self.boot and mark.identity.startswith(f"{mark.pid}:")):
                    if not dry:
                        record.update(cwd=mark.cwd, environment=mark.environment, saved=True)
                    outcome = "released"
                else:
                    outcome = "ended"
                if not dry:
                    record["exit"] = outcome
                    dirty = True
            if not outcome:
                continue
            if dry:
                print(f"Clean up {outcome} terminal {identifier}")
                continue
            if outcome == "released":
                # A requested release can remove the pane before this pass.
                # Keep the final checkpoint's cwd/environment either way.
                try:
                    mark = self.read_terminal_checkpoint(identifier)
                except (OSError, ValueError):
                    mark = None
                if (mark and mark.phase == "released"
                        and (not record.get("shell_pid") or mark.pid == record["shell_pid"])):
                    record.update(cwd=mark.cwd, environment=mark.environment, saved=True)
                    dirty = True
                # A release requested from the FIFO may exit later than the
                # pre-release capture. Capture once more while the dead pane is
                # still available, then remove the pane without deleting history.
                if row and (not record.get("history_final")
                            or not self.history_path(identifier).exists()):
                    try:
                        self.save_history(identifier, dead=True)
                    except (OSError, RuntimeError, sp.SubprocessError) as error:
                        print(f'{record["name"]} history could not be checkpointed: {error}', file=sys.stderr)
                        continue
                record["history_final"] = True
                record.pop("release_requested", None)
                record.pop("release_error", None)
                dirty = True
                self.remove_dead_pane(identifier, live)
                continue
            layout = self.path(name) / "layout.json"
            previous = self.read_json(layout)
            if identifier in self.layout_terminal_ids(previous):
                self.write_json(layout, self.file_layout(previous, {identifier}))
            self.history_path(identifier).unlink(missing_ok=True)
            self.history_runtime_path(identifier).unlink(missing_ok=True)
            # Removing the final pane stops the private tmux server, which can
            # also end this pane-died worker. Persist the deletion first.
            self.delete_terminal(data, identifier)
            dirty = True
            self.write_index(data)
            if row:
                # Refresh jobs run after this lock is released, including when tmux
                # ends the pane-died worker as its final session disappears.
                self.refresh_editors({name})
            self.remove_dead_pane(identifier, live)
        if not dry and dirty:
            self.write_index(data)
        if not dry and not live:
            self.tidy_backend()

    def clean_exits(self, dry=False):
        with self.locked() as data:
            self.settle_exits(data, self.live(), dry=dry)

    def release_terminals(self, data, name, identifiers, deadline=3.0):
        live = self.live()
        requested = set()
        for identifier in identifiers:
            row = live.get(identifier) if live is not None else None
            if not row or row[1]:
                continue
            record = data["terminals"][identifier]
            if self.release_idle(data, identifier, record, row):
                requested.add(identifier)
            else:
                self.checkpoint_terminal(identifier, record, row)
                if not record.get("pinned"):
                    print(f'{record["name"]} could not exit safely and was retained.', file=sys.stderr)
        stop = time.monotonic() + deadline
        while requested and live is not None and time.monotonic() < stop:
            if all(identifier not in live or live[identifier][1] for identifier in requested):
                break
            time.sleep(.05)
            live = self.live()
        self.settle_exits(data, live, workspace=name)
        for identifier in requested:
            record = data["terminals"].get(identifier)
            row = live.get(identifier) if live is not None else None
            if record and row and not row[1]:
                self.checkpoint_terminal(identifier, record, row)
                if self.release_pending(identifier, record):
                    print(f'{record["name"]} release request is unconfirmed and was retained.', file=sys.stderr)
                    continue
                record.pop("release_requested", None)
                self.release_ack_path(identifier).unlink(missing_ok=True)
                print(f'{record["name"]} declined to exit and was retained.', file=sys.stderr)
        self.write_index(data)
        return requested

    def reclaim_closed(self):
        with self.locked() as data:
            for name, workspace in data["workspaces"].items():
                if not workspace.get("closed") or self.client_count(name) != 0:
                    continue
                identifiers = [identifier for identifier, record in data["terminals"].items()
                               if record["workspace"] == name]
                if identifiers:
                    self.release_terminals(data, name, identifiers)

    def terminals(self, workspace=None):
        with self.locked() as data:
            live = self.live()
            result = []
            for identifier, record in sorted(data["terminals"].items(), key=lambda item: item[1]["created"]):
                if (workspace is not None and record["workspace"] != workspace) or record.get("exit") == "ended":
                    continue
                row = live.get(identifier) if live is not None else None
                saved = live is not None and self.can_restore_terminal(identifier, record, row)
                task = "Saved" if saved else self.task_state(identifier, row)
                if saved:
                    reason = record.get("release_error") or "saved"
                else:
                    reason = (record.get("release_error")
                              or ("runtime_active" if row and not row[1] else "unsettled"))
                result.append(dict(record, id=identifier, task=task, reason=reason))
            return result

    def workspace_tasks(self, data, live, *, all=False):
        groups = {}
        for identifier, record in data["terminals"].items():
            if record.get("exit") == "ended":
                continue
            row = live.get(identifier) if live is not None else None
            saved = live is not None and self.can_restore_terminal(identifier, record, row)
            state = "Saved" if saved else self.task_state(identifier, row)
            if all or state not in ("IDLE", "Saved"):
                groups.setdefault(record["workspace"], []).append(f'{record["name"]} {state}')
        return groups

    def read_terminal_checkpoint(self, identifier):
        marker = self.terminal_marker(identifier)
        try:
            if not stat.S_ISREG(marker.lstat().st_mode):
                return None
            version, pid, identity, phase, generation, cwd, environment, end = marker.read_bytes().split(b"\0")
            if version == b"darwin-3" and not end:
                return SimpleNamespace(pid=int(pid), identity=identity.decode("ascii"), phase=phase.decode("ascii"),
                                       generation=int(generation), cwd=os.fsdecode(cwd),
                                       environment=os.fsdecode(environment))
        except (OSError, ValueError):
            pass
        return None

    def checkpoint_terminal(self, identifier, record, row):
        checkpoint = self.read_terminal_checkpoint(identifier)
        if checkpoint and checkpoint.pid == (row[2] or record.get("shell_pid")):
            record.update(cwd=checkpoint.cwd, environment=checkpoint.environment)

    def remove_dead_pane(self, identifier, live):
        if live.get(identifier) and not live[identifier][1]:
            raise RuntimeError("The terminal shell changed")
        if identifier in live:
            current = self.live()
            if current is None or (identifier in current and
                                   (not current[identifier][1] or current[identifier][2:4] != live[identifier][2:4])):
                raise RuntimeError("Could not reverify the exited terminal pane")
        # The pane-died hook can lose its parent when the last tmux session is removed.
        self.terminal_marker(identifier).unlink(missing_ok=True)
        self.release_pipe(identifier).unlink(missing_ok=True)
        self.release_ack_path(identifier).unlink(missing_ok=True)
        self.release_ready_path(identifier).unlink(missing_ok=True)
        if identifier in live:
            result = self.tmux("kill-session", "-t", "=" + identifier)
            if result.returncode:
                def gone():
                    current = self.live()
                    return current is not None and identifier not in current

                self.wait_for(gone, f"Could not remove exited terminal pane {identifier}")

    def close_terminal(self, identifier, origin, token=None):
        with self.locked() as data:
            record = data["terminals"].get(identifier)
            if not record or not origin or record["workspace"] != origin:
                raise RuntimeError("Could not verify the terminal in the current project")
        return super().close_terminal(identifier, origin, token)

    def pane_targets(self, data, identifiers):
        """Capture only enrolled panes on the currently owned private server."""
        if self.live() is None:
            return {}
        owner = self.read_json(self.socket.parent / "tmux-owner.json")
        if not owner or owner.get("boot") != self.boot or owner.get("pending"):
            return {}
        try:
            if self.client_process(owner["pid"]).start != owner["start"]:
                return {}
        except (OSError, RuntimeError, ValueError, sp.SubprocessError):
            return {}
        fields = ("session_name", "pid", "session_id", "pane_id", "pane_pid", "pane_tty", "@renorm-terminal")
        result = self.tmux("list-panes", "-a", "-F", "\t".join("#{" + key + "}" for key in fields))
        if result.returncode:
            return {}
        targets = {}
        for line in result.stdout.splitlines():
            values = line.split("\t")
            if len(values) != len(fields):
                continue
            identifier, server, session, pane, pid, tty, tag = values
            if identifier not in identifiers or identifier != tag or server != str(owner["pid"]):
                continue
            record = data["terminals"][identifier]
            mark = self.read_terminal_checkpoint(identifier)
            if (not session.startswith("$") or not session[1:].isdecimal()
                    or not pane.startswith("%") or not pane[1:].isdecimal()
                    or not tty.startswith("/dev/") or not tty[5:].isalnum()
                    or pid != str(record.get("shell_pid")) or not mark or str(mark.pid) != pid):
                continue
            try:
                if self.native("process", pid) == mark.identity:
                    targets[identifier] = dict(zip(fields, values))
            except (OSError, RuntimeError, sp.SubprocessError):
                continue
        return targets

    def close_owned_panes(self, data, targets):
        current = self.pane_targets(data, targets)
        for identifier, target in targets.items():
            if not target or current.get(identifier) != target:
                continue
            checks = ["#{==:#{" + key + "}," + value + "}" for key, value in target.items()]
            condition = checks[0]
            for check in checks[1:]:
                condition = "#{&&:" + condition + "," + check + "}"
            pane = target["pane_id"]
            result = self.tmux("if-shell", "-F", "-t", pane, condition, f"kill-pane -t {pane}")
            if result.returncode:
                continue
            deadline = time.monotonic() + .75
            live = self.live()
            while live is None and time.monotonic() < deadline:
                time.sleep(.05)
                live = self.live()
            if live is not None and identifier not in live:
                data["terminals"][identifier]["exit"] = "ended"
                self.write_index(data)

    def internal(self, action, args):
        if action == "_terminal_exited":
            identifier = args[-1]
            if identifier == "all":
                with self.locked() as data:
                    self.settle_exits(data, self.live())
            elif self.valid_identifier(identifier):
                with self.locked() as data:
                    record = data["terminals"].get(identifier)
                    if record:
                        self.settle_exits(data, self.live(), workspace=record["workspace"])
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
            try:
                identity = self.native("process", str(os.getpid()))
            except (OSError, RuntimeError, sp.SubprocessError):
                identity = ""
            env = self.app.terminal_env()
            for key in SHELL_ENV:
                if key in env and not env[key]:
                    del env[key]
            env.update(RENORM_ROOT=str(self.app.ROOT), RENORM_WORKSPACE=workspace,
                       RENORM_TERMINAL_ID=identifier, RENORM_TERMINAL_MARKER=str(self.terminal_marker(identifier)),
                       RENORM_SHELL_IDENTITY=identity, RENORM_NATIVE=str(self.app.RUNTIME_DATA / "native/renorm-macos"),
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
        with renorm_managed.workspace_start(self.app), self.startup_lock(name):
            with self.locked() as data:
                self.settle_exits(data, self.live(), workspace=name)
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

    def client(self, identifier):
        super().client(identifier)
        self.clean_exits()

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
        if operation == "terminal":
            record = data["terminals"].get(name)
            if not record or self.live() is None:
                raise RuntimeError("Could not verify the terminal")
            return {"editor": False, "terminals": [name], "legacy": [],
                    "owned": self.pane_targets(data, {name})}
        panes = self.panes(name)
        if panes is None or name not in data["workspaces"]:
            raise RuntimeError("Could not verify the project UI")
        identifiers = sorted(key for key, row in data["terminals"].items() if row["workspace"] == name)
        project = data["workspaces"][name]
        if project.get("operation") not in (None, operation):
            raise RuntimeError(f'Finish the pending {project["operation"]} first.')
        if self.legacy_panes(panes):
            raise RuntimeError("Exit the standalone shell panes before closing the project")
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
            target["owned"] = self.pane_targets(data, identifiers)
        return target

    def stop_risks(self, data, operation, name, target, live, token):
        risks = set() if operation == "terminal" else self.stop_client_risks(name, token)
        risks.update(f"Pinned terminal {key}" for key in target["terminals"] if data["terminals"][key].get("pinned"))
        for key in target["terminals"]:
            row = live.get(key)
            if row and not row[1]:
                state = self.task_state(key, row)
                if state != "IDLE":
                    risks.add(f"{state} terminal {key}")
        return risks, []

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

    def finish_recovery(self, data, name, operation, live):
        pending = []
        for identifier, record in list(data["terminals"].items()):
            if record["workspace"] != name:
                continue
            if live is not None and identifier not in live and self.can_restore_terminal(identifier, record, None):
                self.delete_terminal(data, identifier)
            else:
                pending.append(identifier)
        layout = self.path(name) / "layout.json"
        previous = self.read_json(layout)
        if previous is not None:
            removed = self.layout_terminal_ids(previous) - set(pending)
            self.write_json(layout, self.file_layout(previous, removed))
        if operation == "forget" and not pending:
            self.forget_recovery(data, name)
        elif operation == "stop" and not pending:
            data["workspaces"][name]["closed"] = False
        self.write_index(data)
        if pending:
            names = ", ".join(data["terminals"][key]["name"] for key in pending)
            print(f"{operation.title()} partially completed. Retained terminals: {names}.", file=sys.stderr)
            return 1

    def commit(self, payload):
        name, operation = payload["name"], payload["operation"]
        if operation == "terminal":
            with self.locked() as data:
                target = self.target(data, operation, name)
                live = self.live()
                risks, _ = self.stop_risks(data, operation, name, target, live or {}, payload.get("token"))
                if target != payload["target"] or risks - set(payload["approved"]):
                    raise RuntimeError("The terminal changed. Review it and try again.")
                record = data["terminals"][name]
                workspace = record["workspace"]
                self.close_owned_panes(data, target["owned"])
                live = self.live()
                if live is not None and name not in live and self.can_restore_terminal(name, record, None):
                    record["exit"] = "ended"
                    self.write_index(data)
                self.settle_exits(data, live, workspace=workspace)
                if name in data["terminals"]:
                    raise RuntimeError("Could not verify that the managed pane closed; terminal retained")
            self.refresh_editors({workspace})
            return
        with self.startup_lock(name), self.locked() as data:
            if operation == "close" and self.close_has_clients(name, departed=bool(payload.get("token"))):
                return
            target = self.target(data, operation, name)
            if target != payload["target"]:
                raise RuntimeError("The project changed. Review it and try again.")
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
            for tab in {pane["tab_id"] for pane in panes}:
                group = [pane for pane in panes if pane["tab_id"] == tab]
                if ((operation in ("stop", "forget")
                     or any(self.project_bar(pane) or self.bootstrap_pane(pane) for pane in group))
                        and all(pane["is_plugin"] or pane.get("exited") or self.bootstrap_pane(pane)
                                for pane in group)):
                    self.zellij("--session", name, "action", "close-tab", "--tab-id", str(tab))
            if operation in ("stop", "forget"):
                self.wait_for(lambda: self.panes(name) == [], "The workspace UI did not close; recovery was retained")
                data["workspaces"][name]["closed"] = True
                self.write_index(data)
                self.close_owned_panes(data, target["owned"])
                self.settle_exits(data, self.live(), workspace=name)
                data["workspaces"][name].pop("operation", None)
                status = self.finish_recovery(data, name, operation, self.live())
                self.tidy_backend()
                return status
            self.release_terminals(data, name, target["terminals"])
            data["workspaces"][name]["closed"] = True
            self.write_index(data)
            self.tidy_backend()
