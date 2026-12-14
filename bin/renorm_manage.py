"""Manage the RenormTerm workspace and terminal lifecycle."""

import argparse
import copy
from collections import Counter
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import shlex
import socket
import stat
import subprocess as sp
import sys
import tempfile
import time
import uuid

from renorm_client import Client
import renorm_managed
import renorm_settings
import renorm_title
import renorm_display as display
import renorm_prompt
import renorm_process as process_state
import renorm_test


SSH_KEYS = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY", "SSH_AUTH_SOCK")

def dependency_preflight(app, command="workspace", *, recover=True):
    """Validate one execution path and optionally open interactive recovery."""
    validate = getattr(app, "startup_validation", None)
    if validate is None:
        return None
    try:
        return validate(command)
    except (OSError, RuntimeError, sp.SubprocessError) as error:
        if not recover:
            raise
        message = str(error)
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise RuntimeError(
                "Workspace dependencies are unavailable: " + message
                + ". Run 'renorm manage --direct' from an interactive terminal.") from error
        print("Workspace dependencies require attention: " + message, file=sys.stderr)
        print("Opening the standalone RenormTerm Manager for review and repair actions.",
              file=sys.stderr)
        try:
            result = sp.run([app.ENTRY, "manage", "--direct"], env=dict(os.environ),
                            cwd=os.getcwd(), check=False)
        except OSError as failure:
            raise RuntimeError(
                "Workspace dependencies are unavailable: " + message
                + ". The recovery Manager could not start: " + str(failure)) from error
        if result.returncode:
            print(f"RenormTerm Manager exited with status {result.returncode}.",
                  file=sys.stderr)
        raise RuntimeError("Workspace dependencies are unavailable: " + message) from error


class PromptRequired(RuntimeError):
    pass


def command(args, **kwargs):
    timeout = kwargs.pop("timeout", 15)
    return sp.run(args, text=True, errors="replace", capture_output=True, timeout=timeout, **kwargs)


def default_shell():
    value = os.environ.get("SHELL")
    if not value:
        try:
            value = pwd.getpwuid(os.getuid()).pw_shell
        except KeyError:
            value = ""
    return value or "/bin/sh"


def shell_command(root, shell=None):
    shell = shell or default_shell()
    name = Path(shell).name
    if name == "bash":
        return [shell, "--rcfile", str(Path(root) / "config/shell/rc.bash"), "-i"], {}
    if name == "zsh":
        return [shell, "-i"], {"ZDOTDIR": str(Path(root) / "config/shell/zsh")}
    return [shell, "-i"], {}


def menu_theme(app):
    """Return the persisted theme used by Zellij and Python surfaces."""
    try:
        renorm_settings.ensure_migrated(app)
    except (OSError, RuntimeError, ValueError, ImportError):
        pass
    try:
        data, status = renorm_settings.read(app.CONFIG, app.ROOT)
        theme = data.get("menu_theme") if status in ("ok", "missing") else None
    except (OSError, RuntimeError, ValueError):
        theme = None
    return theme if theme in renorm_prompt.PALETTES else "dark"


class Manager:
    from renorm_linux import (activity_scopes, scope, scope_info, scope_processes, scope_snapshot,
                              scoped, stop_scope, systemctl, unit, worker, worker_args,
                              workspace_instance)
    from renorm_linux import process_handle, process_name, raise_walk_error, signal_client
    raise_walk_error = staticmethod(raise_walk_error)
    process_handle = staticmethod(process_handle)
    process_name = staticmethod(process_name)

    def __init__(self, app):
        self.app = app
        self.store = app.STATE / "managed"
        self.index = self.store / "index.json"
        self.entry = str(app.ROOT / "bin/renorm")
        self.tag = hashlib.sha256(os.fsencode(app.STATE)).hexdigest()[:10]
        self.socket = Path(app.zellij_env(False)["ZELLIJ_SOCKET_DIR"]) / "tmux"
        self.clients_dir = self.socket.parent / "clients"
        self.validation = None
        self.created = False

    def print_startup_summary(self):
        import renorm_config
        import renorm_validation
        if self.validation is None:
            return
        try:
            catalog = renorm_config.Catalog(self.app.ROOT)
            config = renorm_config.load(self.app, catalog)
        except (OSError, ValueError, RuntimeError):
            return
        if config is None:
            config = catalog.default_config()
        text = renorm_validation.unavailable_summary(catalog, config, self.validation)
        if text:
            print(text, file=sys.stderr)

    @staticmethod
    def private(path):
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise RuntimeError(f"Unsafe management directory: {path}")

    @contextmanager
    def locked(self, write=False):
        if self.app.STATE.is_symlink():
            raise RuntimeError("Unsafe state directory")
        self.private(self.store)
        fd = os.open(self.store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                if self.index.is_symlink():
                    raise ValueError("Index is a symlink")
                data = json.loads(self.index.read_text()) if self.index.exists() else {}
                if self.index.exists() and data.get("version") not in (2, 3):
                    raise ValueError("Unsupported project index version")
                data.setdefault("workspaces", {})
                data.setdefault("terminals", {})
                for name, record in data["workspaces"].items():
                    if self.workspace_name(Path(record["path"])) != name or not Path(record["path"]).is_absolute():
                        raise ValueError("Invalid workspace record")
                for identifier, record in data["terminals"].items():
                    if (not self.valid_identifier(identifier) or record["workspace"] not in data["workspaces"]
                            or not isinstance(record["name"], str) or not isinstance(record["created"], int)):
                        raise ValueError("Invalid terminal record")
            except (ValueError, AttributeError, KeyError, TypeError) as error:
                raise RuntimeError(f"Invalid management index: {self.index}") from error
            yield data
            if write:
                self.write_index(data)
        finally:
            os.close(fd)

    @staticmethod
    def read_json(path):
        if path.is_symlink():
            raise RuntimeError(f"Unexpected symlink: {path}")
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return None

    @staticmethod
    def write_file(path, value):
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
            try:
                out.write(value)
                out.flush()
                os.fsync(out.fileno())
                os.replace(out.name, path)
                directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                Path(out.name).unlink(missing_ok=True)

    def write_json(self, path, value):
        self.write_file(path, json.dumps(value) + "\n")

    def write_index(self, data):
        data["version"] = 3
        self.write_json(self.index, data)

    @staticmethod
    def valid_identifier(identifier):
        return bool(re.fullmatch("[0-9a-f]{32}", identifier))

    def migration_allowed(self):
        """Only the active deployment may rewrite incompatible project records."""
        if renorm_test.current():
            return True
        manifest = self.app.manifest() if hasattr(self.app, "manifest") else {}
        return not manifest or manifest.get("root") == str(self.app.ROOT)

    def migrate(self):
        existed = self.index.exists()
        with self.locked() as data:
            if data.get("version") == 3:
                return
            if not self.migration_allowed():
                raise RuntimeError("Open this project from the active RenormTerm deployment")
            if not existed:
                self.write_index(data)
                return
            if data.get("version") != 2:
                raise RuntimeError("Unsupported project index version")
            stopped = set(data["terminals"])
            data["terminals"] = {}
            for name in data["workspaces"]:
                layout = self.path(name) / "layout.json"
                if not layout.is_file() or layout.is_symlink():
                    continue
                try:
                    previous = self.read_json(layout)
                except (OSError, ValueError, UnicodeError):
                    continue
                if isinstance(previous, dict):
                    self.write_json(layout, self.file_layout(previous, stopped))
            self.write_index(data)

    @staticmethod
    def workspace_name(path):
        return "renormterm-" + hashlib.sha256(os.fsencode(path)).hexdigest()[:12]

    def zellij(self, *args, **options):
        argv, env = self.app.zellij(*args, **options)
        return command(argv, env=env)

    def zellij_sessions(self, **options):
        result = self.zellij("list-sessions", "--no-formatting", **options)
        output = result.stdout.strip()
        empty = "no active zellij sessions found"
        if output.lower().rstrip(".") == empty or (not output and empty in result.stderr.lower()):
            return {}
        if result.returncode:
            return None
        sessions = {}
        for line in output.splitlines():
            name, separator, details = line.rpartition(" [Created ")
            if not separator:
                return None
            sessions[name] = "(EXITED - attach to resurrect)" not in details
        return sessions

    def panes(self, name):
        result = self.zellij("--session", name, "action", "list-panes", "--all", "--json")
        if result.returncode == 0:
            # A missing session can return exit 0 and a formatted session list instead of JSON.
            try:
                panes = json.loads(result.stdout)
            except json.JSONDecodeError:
                panes = None
            if isinstance(panes, list) and all(isinstance(pane, dict) for pane in panes):
                return panes
            sessions = self.zellij_sessions()
            return [] if sessions is not None and not sessions.get(name) else None
        if "no active session" in result.stderr.lower() or "not found" in result.stderr.lower() or "does not exist" in result.stderr.lower():
            return []
        return None

    def tmux(self, *args, start=False):
        self.app.zellij_env(start)
        argv = [self.app.tool_command("tmux"), "-u", "-S", self.socket, "-f", self.app.ROOT / "config/tmux.conf"]
        if start:
            argv = self.scoped("backend") + argv
        else:
            argv.insert(1, "-N")
        env = self.app.terminal_env()
        for key in tuple(env):
            if key.startswith(("TMUX", "ZELLIJ", "SSH_")):
                env.pop(key)
        if start:
            # The server inherits these descriptors, so pipes would keep the caller waiting.
            result = sp.run(argv + list(args), env=env, stdin=sp.DEVNULL, stdout=sp.DEVNULL,
                            stderr=sp.DEVNULL, timeout=15)
            if result.returncode:
                raise RuntimeError("Could not start the private tmux service")
            return result
        # These are control commands. A TTY on stdin makes tmux consult the
        # caller's terminfo even for a status query in an isolated HOME.
        return command(argv + list(args), env=env, stdin=sp.DEVNULL)

    def terminal_pid(self, pid, dead):
        return int(pid)

    def _live_state(self):
        """Return (panes, settling).

        ``settling`` is true only when the server is confirmed absent while a
        concrete, still-populated backend scope remains. That is a normally
        draining backend, not unverifiable process state.
        """
        if not self.socket.exists():
            members = self.scope("backend")
            if members == set():
                return {}, False
            return None, members is not None
        result = self.tmux("list-panes", "-a", "-F",
                           "#{session_name}\t#{session_attached}\t#{pane_dead}\t#{pane_pid}\t#{pane_tty}\t#{pane_input_off}")
        if result.returncode:
            if any(msg in result.stderr for msg in ("no server running", "Connection refused", "No such file or directory")):
                members = self.scope("backend")
                if members == set():
                    return {}, False
                return None, members is not None
            return None, False
        rows = {}
        for line in result.stdout.splitlines():
            try:
                identifier, attached, dead, pid, tty, input_off = line.split("\t")
                if identifier in rows:
                    return None, False
                rows[identifier] = (attached != "0", dead == "1", self.terminal_pid(pid, dead == "1"), tty, input_off == "1")
            except ValueError:
                return None, False
        return rows, False

    def live(self):
        live, settling = self._live_state()
        if live is not None or not settling:
            return live
        # The last session exited but its backend scope is still draining.
        # Revalidate for a bounded interval; unverifiable state stays unknown.
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            time.sleep(.05)
            live, settling = self._live_state()
            if live is not None or not settling:
                return live
        return None

    def tidy_backend(self, wait=False):
        deadline = time.monotonic() + (2 if wait else 0)
        while self.socket.exists():
            live = self.live()
            if live == {}:
                try:
                    info = self.socket.lstat()
                    if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid():
                        self.socket.unlink()
                except FileNotFoundError:
                    pass
                return
            if live or time.monotonic() >= deadline:
                return
            time.sleep(.05)

    def path(self, name):
        return self.store / name

    def tmux_available(self):
        try:
            tool = self.app.tool_command("tmux") if hasattr(self.app, "tool_command") else "tmux"
        except RuntimeError:
            return False
        env = self.app.terminal_env() if hasattr(self.app, "terminal_env") else os.environ
        return shutil.which(tool, path=env.get("PATH")) is not None

    def capture(self, identifier):
        result = self.tmux("capture-pane", "-p", "-S", "-", "-t", "=" + identifier + ":")
        if result.returncode:
            raise RuntimeError(f"Could not read history for terminal {identifier}")
        return result.stdout

    @staticmethod
    def history_text(text):
        lines = text.splitlines(keepends=True)
        while lines and not lines[-1].strip():
            lines.pop()
        return "".join(lines)

    def history(self, identifier):
        return self.history_text(self.capture(identifier))

    def new_terminal(self, workspace, venv=None, shell=None):
        if not self.tmux_available():
            raise RuntimeError("Persistent terminals require tmux. Enable Persistent Terminals in RenormTerm Manager.")
        with self.locked() as data:
            project = data["workspaces"].get(workspace)
            live = self.live()
            if not project or project.get("operation") or project.get("closed"):
                raise RuntimeError("Project is not open")
            if live is None:
                raise RuntimeError("Cannot verify the private tmux service")
            identifier = uuid.uuid4().hex
            names = {item["name"] for item in data["terminals"].values() if item["workspace"] == workspace}
            label = next(f"Terminal {number}" for number in range(1, len(names) + 2)
                         if f"Terminal {number}" not in names)
            record = {"workspace": workspace, "name": label, "default_name": label,
                      "name_auto": True, "created": time.time_ns()}
            clients = self.client_records(workspace)
            newest = max(clients.values(), key=lambda client: client.get("opened", 0), default=None)
            connection = newest.get("ssh", {}) if newest else os.environ
            args = ["new-session", "-d", "-E", "-s", identifier, "-c", project["path"],
                    "-e", f"{self.app.SHELL_BASELINE}={self.terminal_shell_baseline(newest)}"]
            for key in SSH_KEYS:
                if key in connection:
                    args += ["-e", f"{key}={connection[key]}"]
            for key, value in (newest.get("shell", {}) if newest else self.client_shell_environment()).items():
                args += ["-e", f"{key}={value}"]
            args += self.scoped("terminal", identifier)
            args += [self.entry, "_terminal_shell", workspace, identifier, venv or "", shell or ""]
        if not live:
            self.tidy_backend(wait=True)
        result = self.tmux(*args, start=not live)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "Could not start the terminal")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            running = self.live()
            if running and identifier in running and not running[identifier][1]:
                try:
                    with self.locked() as data:
                        project = data["workspaces"].get(workspace)
                        if not project or project.get("operation") or project.get("closed"):
                            raise RuntimeError("Project is not open")
                        data["terminals"][identifier] = record
                        self.write_index(data)
                except Exception:
                    self.remove_pane(identifier, running)
                    raise
                return identifier
            time.sleep(.05)
        try:
            self.remove_pane(identifier, self.live() or {})
        finally:
            pass
        raise RuntimeError("Terminal did not enter its process scope")

    def client(self, identifier):
        if not self.tmux_available():
            raise RuntimeError("Persistent terminals require tmux. Enable Persistent Terminals in RenormTerm Manager.")
        with self.locked() as data:
            record = data["terminals"].get(identifier)
            if not record:
                raise RuntimeError("Terminal is no longer available")
        live = self.live()
        row = live.get(identifier) if live is not None else None
        if not row or row[1]:
            raise RuntimeError("Persistent terminal is no longer running")
        env = self.app.editor_env()
        env.pop("TMUX", None)
        env.pop("TMUX_PANE", None)
        self.app.execute(self.app.tool_command("tmux"), "-N", "-S", self.socket, "attach-session", "-E", "-t", "=" + identifier, env=env)

    def refresh_editors(self, workspaces):
        for name in workspaces:
            self.editor(name, self.editor_expr("refresh"))

    def remove_pane(self, identifier, live):
        if identifier in live:
            result = self.tmux("kill-session", "-t", "=" + identifier)
            if result.returncode:
                remaining = self.live()
                if remaining is None or identifier in remaining:
                    raise RuntimeError(f"Could not remove terminal {identifier}")

    def delete_terminal(self, data, identifier):
        del data["terminals"][identifier]

    def end_terminal(self, data, identifier, live):
        self.stop_scope("terminal", identifier)
        self.remove_pane(identifier, live)
        self.delete_terminal(data, identifier)

    def terminal_scope(self, identifier):
        scope = self.scope("terminal", identifier)
        if scope is None and getattr(self.app.host, "DARWIN", False):
            return set()
        return scope

    def _settle_terminals(self, data, live):
        affected = set()
        for identifier, record in list(data["terminals"].items()):
            if identifier in live:
                continue
            if self.terminal_scope(identifier) != set():
                continue
            del data["terminals"][identifier]
            affected.add(record["workspace"])
        return affected

    def client_snapshot(self):
        """Return live client records grouped by workspace without changing state."""
        try:
            paths = list(self.clients_dir.glob("*/client.json"))
        except OSError:
            return {}, True
        if self.clients_dir.is_symlink():
            return {}, True
        result, unknown = {}, False
        for path in paths:
            if not self.valid_identifier(path.parent.name) or path.parent.is_symlink():
                unknown = True
                continue
            try:
                record = self.read_json(path)
            except (OSError, ValueError, UnicodeError):
                unknown = True
                continue
            if not record:
                continue
            try:
                process = self.client_process(record["pid"])
                if process.start == record["start"] and process.state not in ("Z", "X"):
                    result.setdefault(record["project"], {})[path.parent.name] = record
            except (FileNotFoundError, ProcessLookupError):
                continue
            except (OSError, RuntimeError, ValueError, KeyError, TypeError):
                unknown = True
        return result, unknown

    def terminals(self, workspace=None):
        try:
            data = self.read_json(self.index) or {}
        except (OSError, ValueError, UnicodeError):
            return []
        if data.get("version") != 3:
            self.migrate()
            return self.terminals(workspace)
        records = sorted(data.get("terminals", {}).items(), key=lambda item: item[1]["created"])
        if workspace is not None:
            records = [(key, row) for key, row in records if row["workspace"] == workspace]
        if not records:
            return []
        if not self.tmux_available():
            return [dict(record, id=identifier, available=False) for identifier, record in records]
        live = self.live()
        if live is None:
            return [dict(record, id=identifier, available=False) for identifier, record in records]
        dead = [identifier for identifier, _ in records
                if identifier not in live and self.terminal_scope(identifier) == set()]
        if dead:
            with self.locked(write=True) as data:
                for identifier in dead:
                    data["terminals"].pop(identifier, None)
                self.write_index(data)
            return self.terminals(workspace)
        return [dict(record, id=identifier, available=True) for identifier, record in records]

    @staticmethod
    def project_path(directory, opening=True):
        path = Path(directory).expanduser().resolve(strict=opening)
        if opening and not path.is_dir():
            raise RuntimeError(f"Not a directory: {path}")
        return path

    def project_for(self, directory, opening=False):
        path = self.project_path(directory, opening)
        self.migrate()
        self.discover()
        with self.locked() as data:
            names = [name for name, record in data["workspaces"].items()
                     if self.project_path(record["path"], opening=False) == path]
            if len(names) > 1:
                raise RuntimeError(f"Conflicting legacy projects for {path}; resolve them in the previous deployment")
            if names:
                return names[0]
            name = self.workspace_name(path)
            if name in data["workspaces"]:
                raise RuntimeError(f"Project identity collision for {path}")
            if not opening:
                raise RuntimeError(f"No project record for {path}")
            data["workspaces"][name] = {"path": str(path)}
            self.write_index(data)
            return name

    def discover(self):
        sessions = self.zellij_sessions()
        if not sessions or not any(sessions.values()):
            return
        with self.locked() as data:
            discovered = False
            for name, active in sessions.items():
                suffix = name.removeprefix("renormterm-")
                if (not active or name in data["workspaces"] or suffix == name
                        or len(suffix) != 12 or any(char not in "0123456789abcdef" for char in suffix)):
                    continue
                for pane in self.panes(name) or []:
                    directory = pane.get("pane_cwd")
                    if not directory:
                        continue
                    try:
                        path = self.project_path(directory)
                    except (OSError, RuntimeError):
                        continue
                    candidates = [path]
                    try:
                        git = command([self.app.tool_command("git"), "-C", path,
                                       "rev-parse", "--show-toplevel"])
                    except RuntimeError:
                        git = None
                    if git is not None and git.returncode == 0:
                        candidates.append(Path(git.stdout.rstrip("\n")))
                    registered = next((candidate for candidate in candidates
                                       if self.workspace_name(candidate) == name), None)
                    if registered is not None:
                        data["workspaces"][name] = {"path": str(registered)}
                        discovered = True
                        break
            if discovered:
                self.write_index(data)

    def editor_socket(self, name):
        suffix = name.removeprefix("renormterm-")
        return self.socket.parent / f"nvim-{suffix}.sock"

    def editor(self, name, expression, timeout=15):
        path = self.editor_socket(name)
        if not path.is_socket():
            return None
        env = self.app.nvim_env()
        try:
            result = command([self.app.tool_command("nvim"), "--server", path, "--remote-expr", expression],
                             env=env, stdin=sp.DEVNULL, timeout=timeout)
        except sp.TimeoutExpired:
            return None
        if result.returncode:
            return None
        return result.stdout.strip()

    def ensure_ui(self, name):
        failure = None
        self.created = False
        with renorm_managed.workspace_start(self.app):
            try:
                self.validation = dependency_preflight(self.app, "workspace",
                                                       recover=False)
            except (OSError, RuntimeError, sp.SubprocessError) as error:
                failure = error
            else:
                with self.locked() as data:
                    record = data["workspaces"].get(name)
                    if not record:
                        raise RuntimeError(f"Unknown project: {name}")
                    if record.get("operation"):
                        raise RuntimeError("Finish the pending project operation before reopening")
                    panes = self.panes(name)
                    if panes is None:
                        raise RuntimeError(f"Cannot query project: {name}")
                    if not panes:
                        if self.scope("workspace", name) != set():
                            raise RuntimeError(f"Project still has processes or its process state is unknown: {name}")
                        self.zellij("delete-session", name)
                        argv, env = self.app.zellij("attach", "--create-background", name, layout="workspace")
                        for key in tuple(env):
                            if (key.startswith("ZELLIJ_") and key != "ZELLIJ_SOCKET_DIR") or key == "ZELLIJ":
                                env.pop(key, None)
                        with tempfile.TemporaryFile(mode="w+t") as output:
                            result = sp.run(self.scoped("workspace", name) + argv, env=env, cwd=record["path"],
                                            stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=output, timeout=15)
                            if result.returncode:
                                output.seek(0)
                                raise RuntimeError(output.read().strip() or f"Could not open project: {name}")
                        self.created = True
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            panes = self.panes(name)
                            if panes:
                                break
                            time.sleep(.05)
                        else:
                            raise RuntimeError(f"Project UI did not initialize: {name}")
                    elif not any(self.is_editor(pane) for pane in panes):
                        result = self.zellij("--session", name, "action", "new-pane", "--name", "Workspace",
                                             "--close-on-exit", "--cwd", record["path"], "--",
                                             self.entry, "_edit")
                        if result.returncode:
                            raise RuntimeError(result.stderr.strip() or "Could not reopen the editor")
                    record["closed"] = False
                    self.write_index(data)
        if failure is not None:
            dependency_preflight(self.app, "workspace", recover=True)
        elif self.created:
            self.print_startup_summary()


    @staticmethod
    def is_editor(pane):
        original = pane.get("terminal_command") or ""
        current = pane.get("pane_command") or ""
        return not pane.get("exited") and (original.endswith(" _edit") or
               ("nvim" in current and "/config/nvim/init.lua" in current and "_browse" not in original))

    @staticmethod
    def is_preview(pane):
        return " _view " in (pane.get("terminal_command") or "")

    def client_ids(self, name):
        panes = self.panes(name)
        if panes is None:
            return None
        if not panes:
            return set()
        result = self.zellij("--session", name, "action", "list-clients")
        if result.returncode:
            return None
        lines = result.stdout.strip().splitlines()
        if lines and lines[0].split()[0].upper() == "CLIENT_ID":
            ids = set()
            for line in lines[1:]:
                match = re.match(r"^\s*\*?\s*(\d+)\*?\s+(?:terminal|plugin)_\d+(?:\s|$)", line)
                if not match:
                    return None
                ids.add(match[1])
            return ids
        return None

    def client_count(self, name):
        ids = self.client_ids(name)
        return None if ids is None else len(ids)

    def close_has_clients(self, name, departed=False):
        deadline = time.monotonic() + (.5 if departed else 0)
        while True:
            if self.client_records(name):
                return True
            count = self.client_count(name)
            if count == 0:
                return False
            if time.monotonic() >= deadline:
                if count is None:
                    raise RuntimeError("Cannot verify the project's client count")
                return True
            time.sleep(.05)

    client_process = staticmethod(process_state.process)

    def client_records(self, name):
        records = {}
        for path in self.clients_dir.glob("*/client.json"):
            if not self.valid_identifier(path.parent.name) or path.parent.is_symlink():
                continue
            record = self.read_json(path)
            if not record or record["project"] != name:
                continue
            try:
                process = self.client_process(record["pid"])
                if process.start == record["start"] and process.state not in ("Z", "X"):
                    records[path.parent.name] = record
            except (FileNotFoundError, ProcessLookupError):
                continue
        return records

    def origin(self, workspaces=None):
        origin = os.environ.get("ZELLIJ_SESSION_NAME")
        if not origin and os.environ.get("RENORM_TERMINAL_ID"):
            origin = os.environ.get("RENORM_WORKSPACE")
        if workspaces is not None:
            return origin if origin and origin in workspaces else None
        return origin if origin and self.is_workspace(origin) else None

    def identify_client(self, name, provided=None):
        with self.locked():
            records = self.client_records(name)
            if provided in records:
                return provided
            if not provided and len(records) == 1 and self.client_count(name) == 1:
                return next(iter(records))
        raise RuntimeError("Cannot identify the originating client. Use Ctrl-r w b or Ctrl-r w p to switch, or Ctrl-r w c to close.")

    def open(self, directory):
        # Validate before Zellij discovery uses the configured multiplexer.
        dependency_preflight(self.app, "workspace")
        name = self.project_for(directory, opening=True)
        origin = self.origin()
        if origin:
            if origin != name:
                self.switch(origin, name, self.identify_client(origin))
            return 0
        if os.environ.get("ZELLIJ") or os.environ.get("TMUX"):
            raise RuntimeError("Open the project from the SSH shell outside this terminal multiplexer")
        return self.frontend(name)

    def frontend(self, name):
        fallback = None
        while True:
            try:
                self.ensure_ui(name)
                result, request = self.run_client(name)
            except (RuntimeError, OSError, sp.SubprocessError) as error:
                if fallback is None:
                    raise
                print(f"Could not open project: {error}", file=sys.stderr)
                name, fallback = fallback, None
                continue
            if request is None:
                if result and fallback is not None:
                    print("Could not connect to the selected project. Reopening the previous project.", file=sys.stderr)
                    name, fallback = fallback, None
                    continue
                return result
            if result:
                raise RuntimeError("The project client did not exit cleanly")
            try:
                if request.get("close"):
                    status = self.commit(request["close"])
                    if status:
                        return status
            except (RuntimeError, OSError, sp.SubprocessError) as error:
                print(f"Could not close project: {error}", file=sys.stderr)
                fallback = None
                continue
            if not request.get("next"):
                return 0
            fallback, name = name, request["next"]

    def terminal_shell_baseline(self, newest):
        return self.app.shell_baseline()

    def client_shell_environment(self):
        return {}

    def run_client(self, name):
        self.private(self.clients_dir)
        token = uuid.uuid4().hex
        path = self.clients_dir / token
        self.private(path)
        child = None
        try:
            argv, env = self.app.zellij("attach", name, client_token=token)
            with self.locked() as data:
                record = data["workspaces"].get(name)
                if not record or record.get("operation") or not self.panes(name):
                    raise RuntimeError("Project was closed before the client connected")
                record.update(closed=False, opened=time.time_ns())
                self.write_index(data)
                child = Client(argv, env, record["path"], session=name,
                               title=renorm_title.workspace(record["path"]))
                self.write_json(path / "client.json", {
                    "project": name, "pid": child.pid, "start": self.client_process(child.pid).start,
                    "opened": record["opened"], "tty": os.ttyname(0),
                    "ssh": {key: os.environ[key] for key in SSH_KEYS if key in os.environ},
                    "shell": self.client_shell_environment(),
                })
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as control:
                # Relative binding avoids Linux's 108-byte Unix path limit.
                old_cwd = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.chdir(path)
                    control.bind("control")
                finally:
                    os.fchdir(old_cwd)
                    os.close(old_cwd)
                self.client_ready(name, child)
                result = child.wait(control)
            with self.locked():
                return result, self.read_json(path / "request.json")
        finally:
            if child:
                child.close()
            shutil.rmtree(path)

    def client_ready(self, name, child):
        pass

    def request_detach(self, token, record):
        self.signal_client(record)

    def leave_client(self, name, token, initial_count, payload=None, destination=None):
        with self.locked():
            records = self.client_records(name)
            count = self.client_count(name)
            if token not in records or count is None or (count <= 1 and payload is None):
                raise RuntimeError("Project clients changed. Try again.")
            if count != initial_count or any((self.clients_dir / key / "request.json").exists() for key in records):
                raise RuntimeError("Project clients changed. Try again.")
            record = records[token]
            path = self.clients_dir / token / "request.json"
            if path.exists():
                raise RuntimeError("A project switch or close is already pending")
            self.write_json(path, {"close": payload, "next": destination})
            try:
                self.request_detach(token, record)
            except (OSError, RuntimeError):
                path.unlink(missing_ok=True)
                raise

    def switch(self, origin, destination, token):
        if origin == destination:
            return
        with self.locked() as data:
            project = data["workspaces"].get(destination)
            if not project or project.get("operation"):
                raise RuntimeError("The selected project is not available")
            self.project_path(project["path"])
            if self.panes(destination) is None:
                raise RuntimeError("Cannot verify the selected project UI")
        self.prepare("close", origin, token=token, destination=destination)

    def is_workspace(self, name):
        with self.locked() as data:
            return name in data["workspaces"]

    def workspaces(self, *, all=False):
        self.migrate()
        self.discover()
        with self.locked(write=True) as data:
            have_terminals = bool(data["terminals"])
            available = have_terminals and self.tmux_available()
            live = self.live() if available else None
            if live is not None and self._settle_terminals(data, live):
                self.write_index(data)
            sessions = self.zellij_sessions()
            rows = []
            for name, record in data["workspaces"].items():
                # A known exited or absent session must not revive stale panes.
                running = sessions is not None and sessions.get(name) is True
                panes = [] if sessions is not None and not running else self.panes(name)
                terminals = [row for row in data["terminals"].values() if row["workspace"] == name]
                if panes is None:
                    status = "Unknown"
                elif panes:
                    clients = self.client_count(name)
                    status = "Attached" if clients else "Detached" if clients == 0 else "Unknown"
                elif running:
                    # The session is alive, so its UI may only be temporarily unreadable.
                    status = "Unknown"
                else:
                    status = "Closed"
                if terminals:
                    if not have_terminals or not self.tmux_available():
                        tasks = "persistent terminals unavailable"
                    elif live is None:
                        tasks = "persistent terminal state unverified"
                    else:
                        tasks = f"{len(terminals)} persistent terminal{'s' if len(terminals) > 1 else ''}"
                else:
                    tasks = ""
                rows.append(dict(record, id=name, status=status,
                                 active=running or bool(panes) or bool(terminals), tasks=tasks))
            return rows

    def menu_theme(self):
        return menu_theme(self.app)

    def project_choices(self):
        rows = sorted(self.workspaces(), key=lambda row: (-row.get("opened", 0), row["path"]))
        items = [(row["id"], display.pretty_path(row["path"]), row["status"], row["tasks"], row["path"])
                 for row in rows]
        return rows, items

    def projects(self):
        if not sys.stdin.isatty():
            raise RuntimeError("A terminal is required for the project picker")
        renorm_title.set_title("RenormTerm | Projects")
        self.menu_tty = True
        rows, items = self.project_choices()
        if not items:
            print("No projects yet. Open one with 'renorm <path>'.")
            return 0
        destination = self.pick("Projects", items)
        if not destination:
            return 0
        record = next(row for row in rows if row["id"] == destination)
        try:
            self.project_path(record["path"])
        except (OSError, RuntimeError) as error:
            raise RuntimeError(f"Project folder is unavailable: {record['path']} ({error}). "
                               "The project record was kept.") from error
        origin = self.origin()
        if origin:
            self.switch(origin, destination, self.identify_client(origin))
            return 0
        if os.environ.get("ZELLIJ") or os.environ.get("TMUX"):
            raise RuntimeError("Open the project from the SSH shell outside this terminal multiplexer")
        return self.frontend(destination)

    def pick(self, title, items, default=None, dangerous=()):
        if getattr(self, "menu_tty", False) and sys.stdin.isatty():
            def draw(screen):
                import curses
                curses.raw()
                prompt = renorm_prompt.Prompt(screen, self.menu_theme())
                if default is not None:
                    return prompt.confirm(title, items, default, dangerous)
                return prompt.choose(title, items)
            return renorm_prompt.terminal_ui(draw)
        if not sys.stdin.isatty():
            raise PromptRequired("An interactive confirmation is required")
        if [item[0] for item in items] == ["confirm", "cancel"]:
            keys = {"y": "confirm", "n": "cancel"}
            prompt = f"{title} [y/N] "
        else:
            keys = {item[0][0]: item[0] for item in items}
            choices = "/".join(key.upper() if value == default else key for key, value in keys.items())
            print(title, file=sys.stderr)
            for key, item in zip(keys, items):
                label = "  ".join(filter(None, item[1:])) if len(item) == 5 else item[1]
                print(f"  {key}) {label}", file=sys.stderr)
            prompt = f"Choose an option [{choices}]: "
        while True:
            try:
                answer = input(prompt).strip().lower()
            except EOFError:
                return None
            if not answer:
                return default
            if answer in keys:
                return keys[answer]

    @staticmethod
    def editor_expr(function, argument=None):
        code = "require('renorm.terminals')." + function
        return "luaeval(" + json.dumps(code + ("()" if argument is None else "(_A)")) + (
            "" if argument is None else "," + json.dumps(json.dumps(argument))) + ")"

    def internal_command(self, row):
        """Return the internal RenormTerm command name, after verifying its entry."""
        command = row.get("terminal_command") or ""
        try:
            argv = shlex.split(command)
        except ValueError:
            return None
        if len(argv) < 2 or not argv[1].startswith("_"):
            return None
        try:
            if Path(argv[0]).resolve() != Path(self.entry).resolve():
                return None
        except OSError:
            return None
        return argv[1]

    def is_renorm_internal(self, row):
        """Identify panes whose command is an internal RenormTerm entry point."""
        return self.internal_command(row) is not None

    def manager_panes(self, panes):
        return [row for row in panes if not row.get("exited")
                and self.internal_command(row) in ("_manager", "_manage")]

    def legacy_panes(self, panes):
        return [row for row in panes if not row.get("is_plugin") and not row.get("exited")
                and not self.is_editor(row) and not self.is_preview(row)
                and not self.is_renorm_internal(row)]

    def target(self, data, operation, name):
        live = self.live()
        if operation == "terminal":
            if name not in data["terminals"] or live is None:
                raise RuntimeError("Cannot verify the terminal")
            return {"terminals": [name], "ui": False, "editor": False, "legacy": []}
        if name not in data["workspaces"]:
            raise RuntimeError("Project is no longer registered")
        panes = self.panes(name)
        if panes is None:
            raise RuntimeError("Cannot verify the project UI")
        identifiers = sorted(identifier for identifier, row in data["terminals"].items() if row["workspace"] == name)
        if operation != "close" and identifiers and live is None:
            raise RuntimeError("Cannot verify the private tmux service")
        legacy = [row["id"] for row in self.legacy_panes(panes)]
        if operation == "close" and legacy:
            raise RuntimeError("Project has user shell panes. Exit those shells safely before closing the last client.")
        scope_id, members = None, None
        if operation == "close":
            _, scope_id, members = self.scope_snapshot("workspace", name)
            if panes and not scope_id and self.panes(name) == []:
                panes = []
        instance = self.workspace_instance(name, members) if panes else None
        if operation == "close" and panes and not instance:
            raise RuntimeError("Cannot verify the project UI process instance")
        return {"terminals": identifiers, "ui": bool(panes), "editor": any(self.is_editor(row) for row in panes),
                "instance": instance, "legacy": legacy, "scope_id": scope_id}

    def stop_client_risks(self, name, token):
        ids = self.client_ids(name)
        records = self.client_records(name)
        if ids is None:
            return {"Unverified connected clients"}
        if len(ids) > (1 if token in records and len(records) == len(ids) else 0):
            return {f"Connected client {identifier}" for identifier in ids}
        return set()

    def stop_risks(self, data, operation, name, target, live, token):
        risks = {f"persistent terminal {identifier}" for identifier in target["terminals"]}
        if operation != "terminal":
            risks.update(self.stop_client_risks(name, token))
            risks.update(f"Legacy terminal {identifier}" for identifier in target["legacy"])
        return risks

    def prepare(self, operation, name, token=None, destination=None):
        count = None
        if operation == "close":
            with self.locked():
                count = self.client_count(name)
                if not token and (count is None or count or self.client_records(name)):
                    raise RuntimeError("Use Ctrl-r w c in the project to close the current client")
            if token and count is not None and count > 1:
                self.leave_client(name, token, count, destination=destination)
                return
            if token and count != 1:
                raise RuntimeError("Cannot verify the project's client count")
        with self.locked() as data:
            snapshot = copy.deepcopy(data)
        target = self.target(snapshot, operation, name)
        modified, discard = None, False
        if target["editor"]:
            modified = self.editor(name, self.editor_expr("modified"))
            if modified is None:
                raise RuntimeError("Could not check unsaved files. In a legacy editor, save and quit Neovim first.")
            if json.loads(modified):
                choice = self.pick("Unsaved files", [("save", "Save all"), ("discard", "Discard changes"),
                                                     ("cancel", "Cancel")], "cancel", dangerous=("discard",))
                if choice not in ("save", "discard"):
                    return
                if choice == "save":
                    if self.editor(name, self.editor_expr("save", modified)) != "1":
                        raise RuntimeError("Could not save all modified files")
                    modified = self.editor(name, self.editor_expr("modified"))
                    if modified != "[]":
                        raise RuntimeError("Files changed during save")
                discard = choice == "discard"
        approved = set()
        confirmed_project_stop = False
        while True:
            if operation in ("stop", "forget", "terminal"):
                with self.locked() as data:
                    snapshot = copy.deepcopy(data)
                target = self.target(snapshot, operation, name)
                risks = self.stop_risks(snapshot, operation, name, target, self.live() or {}, token)
                if risks - approved or operation in ("stop", "forget") and not confirmed_project_stop:
                    detail = {
                        "stop": "Stop the project and terminate its persistent terminals",
                        "forget": "Stop the project and delete its records",
                        "terminal": "Close this persistent terminal and terminate its process",
                    }[operation]
                    if risks:
                        groups = Counter(risk.lower().rsplit(" ", 1)[0] if risk != "Unverified connected clients"
                                         else risk.lower() for risk in risks)
                        detail += " (" + ", ".join(f"{amount} {kind}{'s' if amount > 1 else ''}"
                                                  for kind, amount in sorted(groups.items())) + ")"
                    if self.pick("Confirm: " + detail, [("confirm", "Yes"), ("cancel", "Cancel")],
                                 "cancel", dangerous=("confirm",)) != "confirm":
                        return
                    approved = risks
                    confirmed_project_stop = True
            payload = dict(operation=operation, name=name, target=target, modified=modified,
                           discard=discard, approved=sorted(approved), token=token)
            if token and operation == "close":
                self.leave_client(name, token, count, payload=payload, destination=destination)
                return
            try:
                return self.dispatch_commit(payload)
            except process_state.RiskChanged as error:
                with self.locked() as data:
                    snapshot = copy.deepcopy(data)
                current = self.target(snapshot, operation, name)
                risks = self.stop_risks(snapshot, operation, name, current, self.live() or {}, token)
                if current == target and not risks - approved:
                    raise RuntimeError(str(error)) from error

    def dispatch_commit(self, payload):
        if payload["operation"] == "close":
            self.commit(payload)
            return
        argv = self.worker_args("--wait", "--pipe", "--property=RuntimeMaxSec=50s")
        result = sp.run(argv + ["--", self.entry, "_commit", json.dumps(payload)],
                        text=True, errors="replace", capture_output=True, timeout=60)
        if result.returncode == 75:
            raise process_state.RiskChanged(result.stderr.strip() or "The terminal or clients changed")
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "Could not complete the management operation")

    @staticmethod
    def file_layout(layout, stopped=None):
        def keep(ref):
            if not isinstance(ref, dict):
                return False
            if isinstance(ref.get("file"), str) and ref["file"].startswith("/"):
                return True
            return stopped is not None and isinstance(ref.get("id"), str) and ref["id"] not in stopped

        def filter_node(node):
            if not isinstance(node, list) or len(node) < 2:
                return None
            kind, value = node[:2]
            if kind == "leaf":
                if not isinstance(value, dict):
                    return None
                refs = value.get("members")
                remaining = [ref for ref in refs if keep(ref)] if isinstance(refs, list) else []
                active = value if keep(value) else None
                if not active and not remaining:
                    if stopped is not None and not ({"id", "native"} & set(value)):
                        return node
                    return None
                cleaned = dict(active or remaining[0])
                if "members" in value:
                    cleaned["members"] = remaining
                return [kind, cleaned, *node[2:]]
            if kind not in ("row", "col") or not isinstance(value, list):
                return None
            children = [child for raw in value if (child := filter_node(raw)) is not None]
            if len(children) == 1:
                return children[0]
            return [kind, children] if children else None

        if not isinstance(layout, dict):
            layout = {}
        old_tabs = layout.get("tabs")
        old_files = layout.get("files")
        tabs = [tab for item in old_tabs if (tab := filter_node(item)) is not None] if isinstance(old_tabs, list) else []
        files = [path for path in old_files if isinstance(path, str) and path.startswith("/")] if isinstance(old_files, list) else []
        result = {"version": 4, "tabs": tabs, "files": files}
        if isinstance(layout.get("tab_order"), list):
            result["tab_order"] = [ref for ref in layout["tab_order"] if keep(ref)]
        if isinstance(layout.get("tree"), dict):
            result["tree"] = layout["tree"]
        if isinstance(layout.get("previews"), list):
            result["previews"] = layout["previews"]
        return result

    @staticmethod
    def layout_terminal_ids(layout):
        def walk(value):
            if isinstance(value, dict):
                if isinstance(value.get("id"), str):
                    yield value["id"]
                for key, value in value.items():
                    if key != "tree":
                        yield from walk(value)
            elif isinstance(value, list):
                for item in value:
                    yield from walk(item)

        return set(walk(layout))

    def delete_recovery_session(self, name):
        self.zellij("delete-session", name)

    def forget_recovery(self, data, name):
        self.delete_recovery_session(name)
        socket = self.editor_socket(name)
        if socket.is_socket() and not socket.is_symlink() and socket.stat().st_uid == os.getuid():
            socket.unlink()
        for base in (self.store, self.app.CACHE / "workspaces"):
            if base.is_symlink() or self.app.CACHE.is_symlink():
                raise RuntimeError("Unsafe project cache directory")
            path = base / name
            if path.is_symlink():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
        del data["workspaces"][name]

    def commit(self, payload):
        operation, name = (payload[key] for key in ("operation", "name"))
        affected = set()
        with self.locked() as data:
            if operation == "close" and self.close_has_clients(name, departed=bool(payload.get("token"))):
                return
            target = self.target(data, operation, name)
            prepared = payload["target"]
            exited = (operation == "close" and prepared["ui"] and prepared.get("scope_id")
                      and not target["ui"] and not target["scope_id"] and not self.editor(name, "1")
                      and target["terminals"] == prepared["terminals"] and payload["modified"] in (None, "[]"))
            if target != prepared and not exited:
                raise process_state.RiskChanged("The target changed. Review the project and try again.")
            live = self.live()
            if operation != "close" and target["terminals"] and live is None:
                raise RuntimeError("Cannot verify the private tmux service")
            live = live or {}
            if operation == "terminal":
                affected.add(data["terminals"][name]["workspace"])
                self.end_terminal(data, name, live)
                self.write_index(data)
            else:
                project = data["workspaces"][name]
                if operation != "close" and any(self.scope("terminal", identifier) is None
                                                for identifier in target["terminals"]):
                    raise RuntimeError("Cannot verify the terminal process scopes")
                _, scope_id, _ = self.scope_snapshot("workspace", name, target["scope_id"])
                if operation == "close" and self.close_has_clients(name):
                    return
                if target["editor"]:
                    args = {"modified": payload["modified"], "discard": payload["discard"]}
                    if self.editor(name, self.editor_expr("quit", args)) != "1":
                        raise RuntimeError("The editor changed or could not save the project layout.")
                    deadline = time.monotonic() + 4
                    while self.editor(name, "1") and time.monotonic() < deadline:
                        time.sleep(.05)
                    if self.editor(name, "1"):
                        raise RuntimeError("The editor did not exit")
                previous = None
                if operation != "close":
                    layout = self.path(name) / "layout.json"
                    self.private(layout.parent)
                    try:
                        previous = self.read_json(layout)
                    except (ValueError, UnicodeError):
                        previous = None
                    project["operation"] = operation
                    project["closed"] = False
                    self.write_index(data)
                group, final_scope_id, members = self.scope_snapshot("workspace", name, scope_id)
                if scope_id is None and final_scope_id is not None:
                    raise process_state.RiskChanged("The project process scope changed")
                if operation == "close" and group is not None and target["ui"]:
                    current_instance = self.workspace_instance(name, members)
                    if current_instance != target["instance"] and self.panes(name) != []:
                        raise process_state.RiskChanged("The project UI instance changed")
                if operation == "close" and self.close_has_clients(name):
                    return
                if target["ui"] and group is not None:
                    self.zellij("kill-session", name)
                if group is not None:
                    self.stop_scope("workspace", name, expected=scope_id)
                if self.panes(name) != []:
                    raise RuntimeError("Could not verify that the project UI stopped")
                if operation == "close":
                    project["closed"] = True
                else:
                    for identifier in target["terminals"]:
                        self.end_terminal(data, identifier, live)
                        self.write_index(data)
                    if operation == "forget":
                        self.forget_recovery(data, name)
                    else:
                        removed = {ref for ref in self.layout_terminal_ids(previous) if ref not in data["terminals"]}
                        self.write_json(layout, self.file_layout(previous, removed))
                        project.pop("operation", None)
                self.write_index(data)
            self.tidy_backend()
        self.refresh_editors(affected)

    def open_folder(self, origin, directory, token):
        self.switch(origin, self.project_for(directory, opening=True), token)

    def menu(self, action, token=None, origin=None):
        origin = origin or self.origin()
        if origin is None:
            return
        if action.startswith("shortcut:"):
            token = self.identify_client(origin, token)
            pane = os.environ.get("ZELLIJ_ORIGIN_PANE_ID")
            panes = self.panes(origin) or []
            focused = next((row for row in panes
                            if not row.get("is_plugin") and f'terminal_{row["id"]}' == pane), None)
            shortcut = action.removeprefix("shortcut:")
            destination = {}
            if focused is not None and self.is_preview(focused):
                if shortcut == "close_object":
                    # Let the child exit so Zellij can hold the pane until the
                    # workspace plugin has restored a suppressed editor. Mark
                    # this as intentional so a pending replacement closes the
                    # slot instead of restoring its predecessor.
                    try:
                        expression = ('luaeval("require(\'renorm.preview\').mark_close_request(_A)",'
                                      + json.dumps(pane) + ")")
                        self.editor(origin, expression)
                    except (RuntimeError, OSError):
                        pass
                    viewer = (focused.get("terminal_command") or "").split(" _view ", 1)[-1].split(" ", 1)[0]
                    if viewer != "image":
                        self.zellij("--session", origin, "action", "write", "--pane-id", pane, "27")
                    self.zellij("--session", origin, "action", "write", "--pane-id", pane, "113")
                    return
                if shortcut in ("preview_pdf", "preview_markdown", "preview_live"):
                    # Resolve the source file in the editor, even while it is hidden.
                    # Do not focus it: the new preview opens beside the current pane.
                    editor = next((row for row in panes if self.is_editor(row)
                                   and row.get("tab_id") == focused.get("tab_id")), None)
                    if editor:
                        destination = {"source_pane": pane}
                        focused = editor
                    else:
                        return
                elif shortcut == "preview_pin":
                    editor = next((row for row in panes if self.is_editor(row)
                                   and row.get("tab_id") == focused.get("tab_id")), None)
                    if editor:
                        destination = {"preview_pane": pane}
                        focused = editor
                    else:
                        return
                elif shortcut == "compile":
                    # Compilation reports and save prompts belong in the editor,
                    # so reveal it while still resolving the preview's source.
                    editor = next((row for row in panes if self.is_editor(row)
                                   and row.get("tab_id") == focused.get("tab_id")), None)
                    if editor:
                        destination = {"source_pane": pane,
                                       "pane": f'terminal_{editor["id"]}', "from": pane}
                        focused = editor
                    else:
                        return
                elif shortcut in ("next", "previous"):
                    return
                elif shortcut in ("tree", "find", "grep", "help", "switch_tab", "preview_settings", "resize_split"):
                    # These restore the editor so it can handle the shortcut.
                    visible = shortcut != "preview_settings"
                    editor = next((row for row in panes if self.is_editor(row)
                                   and row.get("tab_id") == focused.get("tab_id")
                                   and (not visible or not row.get("is_suppressed"))), None)
                    if editor:
                        destination = {"pane": f'terminal_{editor["id"]}', "from": pane}
                        focused = editor
            if focused is not None and self.is_editor(focused):
                message = json.dumps({"id": shortcut, "token": token, **destination})
                expression = 'luaeval("require(\'renorm.keys\').remote(_A)",' + json.dumps(message) + ")"
                if self.editor(origin, expression) != "1":
                    raise RuntimeError("The workspace editor could not run this shortcut")
            elif shortcut in ("left", "down", "up", "right"):
                self.send_client(token, shortcut)
            else:
                raise RuntimeError("This shortcut requires the Neovim workspace")
            return
        token = self.identify_client(origin, token)
        if action == "resize-pane-enter":
            self.send_client(token, "rzmark")
            pane = os.environ.get("ZELLIJ_ORIGIN_PANE_ID")
            panes = self.panes(origin) or []
            focused = next((row for row in panes
                            if not row.get("is_plugin") and not row.get("exited")
                            and not row.get("is_suppressed")
                            and f'terminal_{row["id"]}' == pane), None)

            def notify(message):
                try:
                    self.editor(origin, 'luaeval("vim.notify(_A, vim.log.levels.WARN)",'
                                + json.dumps(message) + ")")
                except (RuntimeError, OSError):
                    pass

            try:
                self.editor(origin, 'luaeval("require(\'renorm.terminals\').exit_resize()")')
            except (RuntimeError, OSError):
                pass
            if focused is None:
                self.send_client(token, "pcancel")
                return
            tab = [row for row in panes
                   if row.get("tab_id") == focused.get("tab_id")
                   and not row.get("is_plugin") and not row.get("exited")
                   and not row.get("is_suppressed") and not row.get("is_floating")]
            if any(row.get("is_fullscreen") for row in tab):
                notify("Exit Pane Zoom before resizing panes.")
                self.send_client(token, "pcancel")
                return
            if len(tab) < 2:
                notify("Open another tiled pane before resizing.")
                self.send_client(token, "pcancel")
                return
            self.send_client(token, "presize")
            return
        if action == "queued":
            path = self.clients_dir / token / "queued.json"
            with self.locked():
                request = self.read_json(path)
                path.unlink(missing_ok=True)
            if not request:
                return
            action = request["action"]
            if action == "open-project":
                return self.open_folder(origin, request["argument"], token)
            if action == "terminal":
                terminal = request["argument"]
                with self.locked() as data:
                    if data["terminals"].get(terminal, {}).get("workspace") != origin:
                        return
                self.prepare("terminal", terminal, token=token)
                return
        if action == "close":
            self.prepare("close", origin, token=token)
            return
        if action == "recent":
            _, items = self.project_choices()
            destination = self.pick("Projects", items) if items else None
            if destination:
                self.switch(origin, destination, token)
        elif action == "folder":
            with self.locked() as data:
                cwd = data["workspaces"][origin]["path"]
            with tempfile.TemporaryDirectory(prefix="renorm-folder-", dir="/tmp") as directory:
                selection = Path(directory) / "selection"
                result = sp.run([self.entry, "_browse", selection, cwd, "folder"])
                if result.returncode:
                    raise RuntimeError("The folder browser could not open")
                if selection.is_file():
                    verb, path, end = selection.read_bytes().split(b"\0")
                    if verb == b"open" and not end:
                        self.open_folder(origin, os.fsdecode(path), token)

    def send_client(self, token, action):
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as control:
            old_cwd = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.chdir(self.clients_dir / token)
                control.settimeout(1)
                control.sendto(action.encode("ascii"), "control")
            finally:
                os.fchdir(old_cwd)
                os.close(old_cwd)

    def close_terminal(self, identifier, origin, token=None):
        with self.locked() as data:
            record = data["terminals"].get(identifier)
            if not record or (origin and record["workspace"] != origin):
                raise RuntimeError("Terminal is no longer available in this project")
        try:
            self.prepare("terminal", identifier, token=token)
        except PromptRequired:
            if not origin:
                raise
            if not token:
                with self.locked():
                    if len(self.client_records(origin)) > 1:
                        print("choose-client")
                        return
            self.queue_action(origin, "terminal", identifier, token=token)

    def queue_action(self, origin, action, argument=None, *, token=None):
        if action == "detach":
            # Shared Neovim input has no client token. Serialize with managed
            # attaches and close/switch requests while verifying the connection.
            with self.locked() as data:
                project = data["workspaces"].get(origin)
                count = self.client_count(origin)
                records = self.client_records(origin)
                if not project or project.get("operation") or count != 1 or len(records) != 1:
                    raise RuntimeError("Use Ctrl-r w d or optional F8 w d to detach the current client.")
                selected, record = next(iter(records.items()))
                if (token and token != selected) or (self.clients_dir / selected / "request.json").exists():
                    raise RuntimeError("The project connection changed. Try again from the current client.")
                self.request_detach(selected, record)
            return
        token = self.identify_client(origin, token)
        if action in ("left", "down", "up", "right", "zoom",
                      "folder", "recent", "close"):
            self.send_client(token, action)
        elif action == "resize_pane":
            # The client control channel accepts at most eight bytes.
            self.send_client(token, "rzpane")
        elif action in ("terminal", "open-project"):
            if not argument:
                raise RuntimeError("A target is required")
            path = self.clients_dir / token / "queued.json"
            request = {"action": action, "argument": argument}
            with self.locked():
                if path.exists() and self.read_json(path) != request:
                    raise RuntimeError("A workspace prompt is already pending")
                self.write_json(path, request)
                try:
                    self.send_client(token, "popup")
                except OSError:
                    path.unlink(missing_ok=True)
                    raise

    def cli(self, action, args):
        descriptions = {
            "ls": "List live workspaces and projects with persistent terminals.",
            "close": "Close this client or a detached workspace. Keep persistent terminals running.",
            "stop": "Terminate the project's persistent terminals and remove their records. Keep the file layout.",
            "forget": "Terminate the project's persistent terminals and remove project records. Keep project files.",
        }
        safety = ""
        if action in ("close", "stop", "forget"):
            safety = "Close keeps persistent terminals running. Stop and Forget terminate them.\n"
        if action in ("stop", "forget"):
            safety += "Unmanaged or unverifiable external processes may continue running."
        parser = argparse.ArgumentParser(prog=f"renorm {action}",
                                         description=descriptions[action], epilog=safety,
                                         formatter_class=argparse.RawDescriptionHelpFormatter)
        if action == "ls":
            display.listing(parser)
            parser.add_argument("-a", "--all", action="store_true",
                                help="list retained projects that are not active")
            options = parser.parse_args(args)
            rows = [row for row in self.workspaces(all=options.all)
                    if options.all or row["active"]]
            col = display.Column
            columns = (col("path", "Project", minimum=9), col("status", "Status", status=True),
                       col("tasks", "Tasks", minimum=10))
            if display.use_table(options):
                display.table(columns, rows, display.terminal_width())
            else:
                display.tsv("PROJECT\tSTATUS\tTASKS", [column.key for column in columns], rows)
        else:
            parser.add_argument("path", nargs="?", default=".",
                                help="project folder (default: current directory)")
            name = self.project_for(parser.parse_args(args).path)
            token = self.identify_client(name) if action == "close" and self.origin() == name else None
            return self.prepare(action, name, token=token)

    def internal(self, action, args):
        if action == "_terminal_new":
            print(self.new_terminal(*args))
        elif action == "_terminal_client":
            self.client(*args)
        elif action == "_terminal_list":
            print(json.dumps(self.terminals(*args)))
        elif action == "_terminal_close":
            self.close_terminal(args[0], self.origin(), token=args[1] if len(args) > 1 else None)
        elif action == "_terminal_cwd":
            identifier = args[0]
            with self.locked() as data:
                record = data["terminals"].get(identifier)
                if not record or record["workspace"] != self.origin():
                    raise RuntimeError("Terminal is no longer available in this project")
                live = self.live()
                row = live.get(identifier) if live is not None else None
                if not row or row[1]:
                    raise RuntimeError("Could not verify the terminal directory")
                result = self.tmux("display-message", "-p", "-t", "=" + identifier + ":", "#{pane_current_path}")
                if result.returncode:
                    raise RuntimeError("Could not read the terminal directory")
                print(result.stdout, end="")
        elif action in ("_terminal_history", "_terminal_rename"):
            identifier = args[0]
            with self.locked(action != "_terminal_history") as data:
                record = data["terminals"].get(identifier)
                if not record:
                    raise RuntimeError("Terminal is no longer available")
                if action == "_terminal_history":
                    live = self.live()
                    row = live.get(identifier) if live is not None else None
                    if not row or row[1]:
                        raise RuntimeError("Terminal is no longer running")
                    print(self.history(identifier), end="")
                else:
                    label = args[1].strip()
                    if len(label) > 80 or not label.isprintable():
                        raise RuntimeError("Enter a printable terminal name of up to 80 characters")
                    if label:
                        record["name"] = label
                        record["name_auto"] = False
                    else:
                        record["name"] = record.get("default_name") or record["name"]
                        record["name_auto"] = True
        elif action == "_commit":
            payload = json.loads(args[0])
            try:
                self.commit(payload)
            except process_state.RiskChanged as error:
                print(str(error), file=sys.stderr)
                return 75
            except (RuntimeError, OSError, sp.SubprocessError) as error:
                name = payload["name"]
                if payload["operation"] != "terminal":
                    self.zellij("--session", name, "prompt", "notify", "--timeout", "5s", str(error))
                raise
        elif action == "_manage":
            if args[0] == "queue":
                self.queue_action(*args[1:])
                return
            if args[0] == "queue-selected":
                _, origin, token, command, *arguments = args
                if self.origin() != origin:
                    raise RuntimeError("The connection is outside this project")
                self.queue_action(origin, command, *arguments, token=token)
                return
            if args[0] == "shortcut-clients":
                origin = args[1]
                if self.origin() != origin:
                    raise RuntimeError("The connection is outside this project")
                with self.locked():
                    records = self.client_records(origin)
                    print(json.dumps([
                        {"token": token, "label": (record.get("tty") or token[:8]) + "  "
                         + record["ssh"].get("SSH_CONNECTION", "local").split()[0]}
                        for token, record in records.items()
                    ]))
                return
            self.menu_tty = True
            try:
                self.menu(*args)
            except (RuntimeError, OSError, sp.SubprocessError) as error:
                name = args[2] if len(args) == 3 else os.environ.get("ZELLIJ_SESSION_NAME")
                if name:
                    self.zellij("--session", name, "prompt", "notify", "--timeout", "5s", str(error))
                else:
                    raise
        elif action == "_terminal_shell":
            workspace, identifier, venv, shell = args
            env = self.app.terminal_env()
            env.update(RENORM_ROOT=str(self.app.ROOT), RENORM_WORKSPACE=workspace,
                       RENORM_PYTHON_ENV=venv)
            import renorm_validation
            status = renorm_validation.load_status(
                self.app, context=os.environ.get("RENORM_VALIDATION_CONTEXT"))
            approved = (status or {}).get("approved") or {}
            env["RENORM_FZF"] = str(approved.get("fzf") or "")
            env["RENORM_ZOXIDE"] = str(approved.get("zoxide") or "")
            argv, extra = shell_command(self.app.ROOT, shell)
            if "ZDOTDIR" in extra:
                env["RENORM_USER_ZDOTDIR"] = env.get("ZDOTDIR", "")
                env["RENORM_USER_ZDOTDIR_SET"] = str(int("ZDOTDIR" in env))
                env.update(extra)
            self.app.execute(*argv, env=env)

        else:
            raise RuntimeError(f"Unknown internal operation: {action}")
