"""Manage the RenormTerm workspace and terminal lifecycle."""

import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess as sp
import sys
import tempfile
import time
import uuid

from renorm_client import Client
import renorm_display as display
import renorm_prompt
import renorm_reclaim as reclaim
import renorm_test


SSH_KEYS = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY", "SSH_AUTH_SOCK")


class PromptRequired(RuntimeError):
    pass


def command(args, **kwargs):
    return sp.run(args, text=True, errors="replace", capture_output=True, timeout=15, **kwargs)


class Manager:
    def __init__(self, app):
        self.app = app
        self.store = app.STATE / "managed"
        self.index = self.store / "index.json"
        self.entry = str(app.ROOT / "bin/renorm")
        self.tag = hashlib.sha256(os.fsencode(app.STATE)).hexdigest()[:10]
        self.socket = Path(app.zellij_env(False)["ZELLIJ_SOCKET_DIR"]) / "tmux"
        self.clients_dir = self.socket.parent / "clients"
        self.reaper = f"renorm-{self.tag}-reap"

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
                if data.get("version", 1) not in (1, 2):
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
        self.write_json(self.index, data)

    @staticmethod
    def valid_identifier(identifier):
        return bool(re.fullmatch("[0-9a-f]{32}", identifier))

    def migrate(self):
        with self.locked() as data:
            version = data.get("version", 1)
            if version == 2:
                return
            if version != 1:
                raise RuntimeError("Unsupported project index version")
            if self.index.exists():
                backup = self.store / "index-v1.json"
                if not backup.exists():
                    self.write_json(backup, data)
            data["version"] = 2
            self.write_index(data)

    @staticmethod
    def workspace_name(path):
        return "renormterm-" + hashlib.sha256(os.fsencode(path)).hexdigest()[:12]

    def unit(self, kind, key=""):
        return f"renorm-{self.tag}-{kind}{'-' + key if key else ''}.scope"

    def systemctl(self, *args, timeout=15):
        return sp.run([self.app.tool_command("systemctl"), "--user", *args], text=True,
                      capture_output=True, timeout=timeout)

    def scope_info(self, kind, key=""):
        result = self.systemctl("show", self.unit(kind, key), "-p", "LoadState",
                                "-p", "ActiveState", "-p", "ControlGroup", "-p", "InvocationID")
        fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        if fields.get("LoadState") == "not-found":
            return None, None
        if result.returncode or fields.get("LoadState") != "loaded":
            raise RuntimeError(f"Cannot verify process scope for {key or kind}")
        group = fields.get("ControlGroup")
        if fields.get("ActiveState") in ("inactive", "failed") and not group:
            return None, None
        if not group or not fields.get("InvocationID"):
            raise RuntimeError(f"Cannot verify process scope for {key or kind}")
        path = Path("/sys/fs/cgroup") / group.lstrip("/")
        return path, f'{fields["InvocationID"]}:{path.stat().st_ino}'

    def scope_snapshot(self, kind, key="", expected=None):
        identity = expected
        for attempt in range(5):
            try:
                path, instance = self.scope_info(kind, key)
                if path is None:
                    return None, None, set()
                if identity is not None and identity != instance:
                    raise reclaim.TerminalRiskChanged(f"Process scope changed for {key or kind}")
                identity = instance
                members = set()
                for directory, _, _ in os.walk(path, onerror=self.raise_walk_error):
                    members.update(int(pid) for pid in (Path(directory) / "cgroup.procs").read_text().split())
                events = dict(line.split() for line in (path / "cgroup.events").read_text().splitlines())
                if self.scope_info(kind, key) == (path, instance):
                    if members or events.get("populated") == "0":
                        return path, instance, members
            except FileNotFoundError:
                # systemd may collect the cgroup between show, stat and the walk.
                pass
            if attempt < 4:
                time.sleep(.05)
        raise RuntimeError(f"Cannot verify process ownership for {key or kind}")

    def scope(self, kind, key=""):
        try:
            return self.scope_snapshot(kind, key)[2]
        except (OSError, ValueError, KeyError, RuntimeError, sp.SubprocessError):
            return None

    @staticmethod
    def raise_walk_error(error):
        raise error

    def scoped(self, kind, key="", stop_timeout="2s"):
        argv = [self.app.tool_command("systemd-run"), "--user", "--scope", "--quiet", "--collect"]
        if path := renorm_test.current():
            argv += ["--slice", renorm_test.slice_name(path)]
        return argv + ["-p", f"TimeoutStopSec={stop_timeout}", "--unit", self.unit(kind, key), "--"]

    def stop_scope(self, kind, key="", expected=None):
        group, instance, members = self.scope_snapshot(kind, key, expected)
        if members:
            try:
                if reclaim.frozen(group):
                    self.systemctl("thaw", self.unit(kind, key))
                    if reclaim.frozen(group):
                        raise RuntimeError(f"Could not thaw {key or kind} before explicit stop")
            except FileNotFoundError:
                pass
            if not self.scope_snapshot(kind, key, instance)[2]:
                return
            result = self.systemctl("stop", self.unit(kind, key))
            if self.scope_snapshot(kind, key, instance)[2]:
                raise RuntimeError(result.stderr.strip() or f"Could not stop {key or kind}")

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
        self.app.zellij_env(True)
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
        return command(argv + list(args), env=env)

    def live(self):
        if not self.socket.exists():
            return {} if self.scope("backend") == set() else None
        result = self.tmux("list-panes", "-a", "-F",
                           "#{session_name}\t#{session_attached}\t#{pane_dead}\t#{pane_pid}\t#{pane_tty}\t#{pane_input_off}")
        if result.returncode:
            if any(msg in result.stderr for msg in ("no server running", "Connection refused", "No such file or directory")
                   ) and self.scope("backend") == set():
                return {}
            return None
        rows = {}
        for line in result.stdout.splitlines():
            try:
                identifier, attached, dead, pid, tty, input_off = line.split("\t")
                if identifier in rows:
                    return None
                rows[identifier] = (attached != "0", dead == "1", int(pid), tty, input_off == "1")
            except ValueError:
                return None
        return rows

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

    def terminal_marker(self, identifier):
        return self.store / f"terminal-{identifier}"

    def history_path(self, identifier):
        return self.store / f"history-{identifier}"

    def capture(self, identifier):
        result = self.tmux("capture-pane", "-p", "-S", "-", "-t", "=" + identifier + ":")
        if result.returncode:
            raise RuntimeError(f"Could not read history for terminal {identifier}")
        return result.stdout

    def save_history(self, identifier):
        self.write_file(self.history_path(identifier), self.history(identifier))

    def history(self, identifier, live=True):
        path = self.history_path(identifier)
        previous = path.read_text() if path.is_file() and not path.is_symlink() else ""
        if not live:
            return previous
        current = self.capture(identifier)
        if current.startswith(previous):
            return "".join(current.splitlines(keepends=True)[-10000:])
        # Successive captures of the same instance can overlap after scrollback wraps.
        old, new = previous.splitlines(keepends=True), current.splitlines(keepends=True)
        # Find the previous suffix matching the new prefix without scanning
        # the potentially full scrollback once for every candidate line.
        prefix = [0] * len(new)
        match = 0
        for index in range(1, len(new)):
            while match and new[index] != new[match]:
                match = prefix[match - 1]
            if new[index] == new[match]:
                match += 1
            prefix[index] = match
        match = 0
        if new:
            for line in old:
                while match and (match == len(new) or line != new[match]):
                    match = prefix[match - 1]
                if line == new[match]:
                    match += 1
        return "".join((old + new[match:])[-10000:])

    def new_terminal(self, workspace, venv=None, identifier=None):
        with self.locked() as data:
            project = data["workspaces"].get(workspace)
            live = self.live()
            if not project or project.get("operation") or project.get("closed"):
                raise RuntimeError("Project is not open")
            if live is None:
                raise RuntimeError("Cannot verify the private tmux service")
            if identifier is None:
                identifier = uuid.uuid4().hex
                names = {item["name"] for item in data["terminals"].values() if item["workspace"] == workspace}
                label = next(f"Terminal {number}" for number in range(1, len(names) + 2)
                             if f"Terminal {number}" not in names)
                record = {"workspace": workspace, "name": label, "created": time.time_ns(),
                          "cwd": project["path"], "environment": venv or "", "saved": True}
            else:
                record = data["terminals"].get(identifier)
                if not record or record["workspace"] != workspace:
                    raise RuntimeError("Terminal is no longer available")
                row = live.get(identifier)
                if row and not row[1]:
                    return identifier
                if self.scope("terminal", identifier) != set():
                    raise RuntimeError("Terminal still has processes or its process state is unknown")
                if row:
                    self.save_history(identifier)
                    self.remove_pane(identifier, live)
                    live = self.live()
                    if live is None:
                        raise RuntimeError("Cannot verify the private tmux service")
            cwd = record.get("cwd") or project["path"]
            if not Path(cwd).is_dir():
                print(f"Previous terminal directory unavailable: {cwd}", file=sys.stderr)
                cwd = project["path"]
            clients = self.client_records(workspace)
            newest = max(clients.values(), key=lambda client: client.get("opened", 0), default=None)
            connection = newest.get("ssh", {}) if newest else os.environ
            args = ["new-session", "-d", "-E", "-s", identifier, "-c", cwd,
                    "-e", f"{self.app.SHELL_BASELINE}={self.app.shell_baseline()}"]
            for key in SSH_KEYS:
                if key in connection:
                    args += ["-e", f"{key}={connection[key]}"]
            args += self.scoped("terminal", identifier)
            args += [self.entry, "_terminal_shell", workspace, identifier, record.get("environment", "")]
            args = ["set-hook", "-g", "pane-died",
                    "run-shell -b " + shlex.quote(shlex.join([self.entry, "_schedule_reap"])), ";"] + args
            if not live:
                self.tidy_backend(wait=True)
            self.terminal_marker(identifier).unlink(missing_ok=True)
            data["terminals"][identifier] = record
            self.write_index(data)
            result = self.tmux(*args, start=not live)
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or "Could not start the terminal")
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                running = self.live()
                if running and identifier in running and not running[identifier][1] and self.scope("terminal", identifier):
                    record["saved"] = False
                    self.write_index(data)
                    return identifier
                time.sleep(.05)
            raise RuntimeError("Terminal did not enter its process scope")

    def client(self, identifier):
        with self.locked() as data:
            record = data["terminals"].get(identifier)
            if not record:
                raise RuntimeError("Terminal is no longer available")
            workspace = record["workspace"]
        self.new_terminal(workspace, identifier=identifier)
        env = self.app.editor_env()
        env.pop("TMUX", None)
        env.pop("TMUX_PANE", None)
        # Attachment is only possible while the project is open. The collector
        # verifies no tmux clients again after freezing.
        self.app.execute("tmux", "-N", "-S", self.socket, "attach-session", "-E", "-t", "=" + identifier, env=env)

    def reap(self, dry=False, automatic=False):
        affected = set()
        pending = False
        with self.locked() as data:
            if not dry:
                reclaim.thaw(self)
            live = self.live()
            if live is None:
                return
            enabled = automatic and reclaim.supervised(self) and reclaim.status(self)[0]
            deadline = time.monotonic() + 5
            for identifier, record in list(data["terminals"].items()):
                project = data["workspaces"][record["workspace"]]
                if project.get("operation"):
                    continue
                row = live.get(identifier)
                scope = self.scope("terminal", identifier)
                if not row and record.get("saved") and scope == set():
                    continue
                if not scope and scope is not None and (not row or row[1]):
                    if dry:
                        print(f"Remove ended terminal backend {identifier}")
                        continue
                    if row:
                        try:
                            self.save_history(identifier)
                            self.remove_pane(identifier, live)
                        except (OSError, RuntimeError, sp.SubprocessError) as error:
                            print(f"Terminal history cleanup deferred: {error}", file=sys.stderr)
                            pending = pending or enabled
                            continue
                    if project.get("closed") or not row or record.get("pinned"):
                        record["saved"] = True
                    else:
                        self.delete_terminal(data, identifier)
                    self.write_index(data)
                    affected.add(record["workspace"])
                elif enabled and project.get("closed") and not record.get("pinned"):
                    pending = True
                    if time.monotonic() >= deadline:
                        break
                    try:
                        collected = reclaim.collect(self, identifier, record, row, deadline)
                    except (OSError, RuntimeError, sp.SubprocessError) as error:
                        print(f"Terminal retained: {error}", file=sys.stderr)
                        collected = False
                    if collected:
                        self.write_index(data)
                        # A tmux death event or the next pass releases the dead pane.
                        break
            if not dry:
                self.tidy_backend()
            if automatic and not pending:
                self.systemctl("stop", self.reaper + ".timer", timeout=3)
        self.refresh_editors(affected)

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
        self.terminal_marker(identifier).unlink(missing_ok=True)

    def delete_terminal(self, data, identifier):
        self.history_path(identifier).unlink(missing_ok=True)
        del data["terminals"][identifier]

    def end_terminal(self, data, identifier, live):
        self.stop_scope("terminal", identifier)
        self.remove_pane(identifier, live)
        self.delete_terminal(data, identifier)

    def working(self, identifier, row):
        return reclaim.evidence(self, identifier, row)[0]

    def terminals(self, workspace=None):
        with self.locked() as data:
            live = self.live()
            result = []
            for identifier, record in sorted(data["terminals"].items(), key=lambda item: item[1]["created"]):
                if workspace is not None and record["workspace"] != workspace:
                    continue
                row = live.get(identifier) if live is not None else None
                saved = live is not None and not row and self.scope("terminal", identifier) == set()
                result.append(dict(record, id=identifier, task="Saved" if saved else self.working(identifier, row)))
            return result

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
                if opening:
                    self.import_legacy_layout(names[0], path)
                return names[0]
            name = self.workspace_name(path)
            if name in data["workspaces"]:
                raise RuntimeError(f"Project identity collision for {path}")
            if not opening:
                raise RuntimeError(f"No project record for {path}")
            self.import_legacy_layout(name, path)
            data["workspaces"][name] = {"path": str(path)}
            self.write_index(data)
            return name

    def legacy_layout(self, project):
        return self.app.STATE / "nvim" / "workspaces" / (hashlib.sha256(os.fsencode(project)).hexdigest() + ".vim")

    def import_legacy_layout(self, name, project):
        old = self.legacy_layout(project)
        target = self.path(name) / "layout.json"
        if not old.is_file() or old.is_symlink() or target.exists():
            return

        def file_path(value):
            if re.search(r"(?<!\\)[|*?%#\[\]<>]", value):
                return None
            value = re.sub(r"\\([ \\#%|])", r"\1", value)
            path = Path(value).expanduser()
            path = path if path.is_absolute() else project / path
            return str(path) if path.is_file() else None

        files, tabs, leaves, splits = [], [], [], []

        def finish_tab():
            if leaves:
                # A generated Vim session with a uniform group of splits has
                # an unambiguous static layout. Keep all its files either way.
                if len(set(splits)) == 1 and len(leaves) == len(splits) + 1:
                    tabs.append(["row" if splits[0] == "vsplit" else "col", leaves.copy()])
                else:
                    tabs.append(leaves[0])
            leaves.clear()
            splits.clear()

        for line in old.read_text(errors="replace").splitlines():
            if line == "tabnext":
                finish_tab()
            elif line in ("split", "vsplit"):
                splits.append(line)
            elif match := re.fullmatch(r"badd \+(\d+) (.+)", line):
                path = file_path(match[2])
                if path and path not in files:
                    files.append(path)
            elif match := re.fullmatch(r"(edit|tabedit) (.+)", line):
                if match[1] == "tabedit":
                    finish_tab()
                if path := file_path(match[2]):
                    leaves.append(["leaf", {"file": path}])
            elif match := re.fullmatch(r'if bufexists\(fnamemodify\(".+", ":p"\)\) \| buffer (.+) \| else \| edit \1 \| endif', line):
                if path := file_path(match[1]):
                    leaves.append(["leaf", {"file": path}])
        finish_tab()
        for tab in tabs:
            leaves = tab[1] if tab[0] in ("row", "col") else [tab]
            for leaf in leaves:
                path = leaf[1]["file"]
                if path not in files:
                    files.append(path)
        if files:
            self.private(target.parent)
            self.write_json(target, {"version": 2, "tabs": tabs or [["leaf", {"file": files[0]}]], "files": files})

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
                    git = command(["git", "-C", path, "rev-parse", "--show-toplevel"])
                    if git.returncode == 0:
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

    def editor(self, name, expression):
        path = self.editor_socket(name)
        if not path.is_socket():
            return None
        env = self.app.nvim_env()
        result = command(["nvim", "--server", path, "--remote-expr", expression], env=env, stdin=sp.DEVNULL)
        if result.returncode:
            return None
        return result.stdout.strip()

    def ensure_ui(self, name):
        with self.locked() as data:
            record = data["workspaces"].get(name)
            if not record:
                raise RuntimeError(f"Unknown project: {name}")
            if record.get("operation"):
                raise RuntimeError("Finish the pending project operation before reopening")
            reclaim.thaw(self)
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
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    panes = self.panes(name)
                    if panes:
                        break
                    time.sleep(.05)
                else:
                    raise RuntimeError(f"Project UI did not initialize: {name}")
            elif not any(self.is_editor(pane) for pane in panes):
                result = self.zellij("--session", name, "action", "new-pane", "--close-on-exit",
                                     "--cwd", record["path"], "--", self.entry, "_edit")
                if result.returncode:
                    raise RuntimeError(result.stderr.strip() or "Could not reopen the editor")
            record["closed"] = False
            self.write_index(data)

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

    def client_records(self, name):
        records = {}
        for path in self.clients_dir.glob("*/client.json"):
            if not self.valid_identifier(path.parent.name) or path.parent.is_symlink():
                continue
            record = self.read_json(path)
            if not record or record["project"] != name:
                continue
            try:
                process = reclaim.process(record["pid"])
                if process.start == record["start"] and process.state not in ("Z", "X"):
                    records[path.parent.name] = record
            except (FileNotFoundError, ProcessLookupError):
                continue
        return records

    def origin(self):
        origin = os.environ.get("ZELLIJ_SESSION_NAME")
        if not origin and os.environ.get("RENORM_TERMINAL_ID"):
            origin = os.environ.get("RENORM_WORKSPACE")
        return origin if origin and self.is_workspace(origin) else None

    def identify_client(self, name, provided=None):
        with self.locked():
            records = self.client_records(name)
            if provided in records:
                return provided
            if not provided and len(records) == 1 and self.client_count(name) == 1:
                return next(iter(records))
        raise RuntimeError("Cannot identify the originating client. Use Ctrl-r w o or Ctrl-r w p to switch, or Ctrl-r w q to close.")

    def open(self, directory):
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
                    self.commit(request["close"])
            except (RuntimeError, OSError, sp.SubprocessError) as error:
                print(f"Could not close project: {error}", file=sys.stderr)
                fallback = None
                continue
            if not request.get("next"):
                return 0
            fallback, name = name, request["next"]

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
                child = Client(argv, env, record["path"])
                self.write_json(path / "client.json", {
                    "project": name, "pid": child.pid, "start": reclaim.process(child.pid).start,
                    "opened": record["opened"], "tty": os.ttyname(0), "ssh": {key: os.environ[key] for key in SSH_KEYS if key in os.environ},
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
                result = child.wait(control)
            with self.locked():
                return result, self.read_json(path / "request.json")
        finally:
            if child:
                child.close()
            shutil.rmtree(path)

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
                with self.process_handle(record) as fd:
                    signal.pidfd_send_signal(fd, signal.SIGTERM)
            except (OSError, RuntimeError):
                path.unlink(missing_ok=True)
                raise

    @staticmethod
    @contextmanager
    def process_handle(record):
        fd = os.pidfd_open(record["pid"])
        try:
            if reclaim.process(record["pid"]).start != record["start"]:
                raise RuntimeError("The project client is no longer available")
            yield fd
        finally:
            os.close(fd)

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

    def workspaces(self):
        self.migrate()
        self.discover()
        with self.locked() as data:
            live = self.live()
            groups = {}
            for identifier, terminal in data["terminals"].items():
                row = live.get(identifier) if live is not None else None
                if live is not None and not row and self.scope("terminal", identifier) == set():
                    continue
                task = self.working(identifier, row)
                if task == "IDLE":
                    continue
                names = []
                if task == "BUSY":
                    for pid in self.scope("terminal", identifier) or ():
                        try:
                            names.append((Path("/proc") / str(pid) / "comm").read_text().strip())
                        except OSError:
                            continue
                label = ", ".join(sorted(set(names) - {"bash", "systemd-run"}))
                groups.setdefault(terminal["workspace"], []).append(
                    f'{terminal["name"]} {task}' + (f' ({label})' if label else ""))
            rows = []
            for name, record in data["workspaces"].items():
                panes = self.panes(name)
                if panes is None:
                    status = "Unknown"
                elif panes:
                    clients = self.client_count(name)
                    status = "Attached" if clients else "Detached" if clients == 0 else "Unknown"
                    if self.legacy_panes(panes):
                        groups.setdefault(name, []).append("Legacy pane UNKNOWN")
                else:
                    status = "Closed" if record.get("closed") else "Stopped"
                tasks = groups.get(name, [])
                rows.append(dict(record, id=name, status=status, active=bool(tasks), tasks="; ".join(tasks)))
            return rows

    def menu_theme(self):
        theme = os.environ.get("RENORM_MENU_THEME")
        if not theme:
            try:
                theme = (self.app.CONFIG / "menu-theme").read_text().strip()
            except (OSError, UnicodeError):
                pass
        return theme if theme in renorm_prompt.PALETTES else "dark"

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
        if [value for value, _ in items] == ["confirm", "cancel"]:
            keys = {"y": "confirm", "n": "cancel"}
            prompt = f"{title} [y/N] "
        else:
            keys = {value[0]: value for value, _ in items}
            choices = "/".join(key.upper() if value == default else key for key, value in keys.items())
            print(title, file=sys.stderr)
            for key, (_, label) in zip(keys, items):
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

    def workspace_instance(self, name, members=None):
        if members is None:
            members = self.scope("workspace", name)
        for pid in sorted(members or ()):
            process = Path("/proc") / str(pid)
            try:
                args = (process / "cmdline").read_bytes().split(b"\0")
                if args and Path(os.fsdecode(args[0])).name == "zellij" and b"--server" in args:
                    start = (process / "stat").read_text().rsplit(")", 1)[1].split()[19]
                    return f"{pid}:{start}"
            except (OSError, IndexError):
                continue
        return None

    def legacy_panes(self, panes):
        return [row for row in panes if not row.get("is_plugin") and not row.get("exited")
                and not self.is_editor(row) and not self.is_preview(row)
                and " _manage " not in (row.get("terminal_command") or "")]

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
            raise RuntimeError("Project has legacy shell panes. Leave those shells safely before closing the last client.")
        instances = {}
        if operation in ("stop", "forget"):
            for identifier in identifiers:
                row = live.get(identifier)
                if row and not row[1]:
                    try:
                        instances[identifier] = f"{row[2]}:{reclaim.process(row[2]).start}"
                    except FileNotFoundError:
                        raise RuntimeError("A terminal changed. Review the project and try again.") from None
        scope_id, members = None, None
        if operation == "close":
            _, scope_id, members = self.scope_snapshot("workspace", name)
            if panes and not scope_id and self.panes(name) == []:
                panes = []
        instance = self.workspace_instance(name, members) if panes else None
        if operation == "close" and panes and not instance:
            raise RuntimeError("Cannot verify the project UI process instance")
        return {"terminals": identifiers, "ui": bool(panes), "editor": any(self.is_editor(row) for row in panes),
                "instance": instance, "legacy": legacy,
                "terminal_instances": instances, "scope_id": scope_id}

    def stop_client_risks(self, name, token):
        ids = self.client_ids(name)
        records = self.client_records(name)
        if ids is None:
            return {"Unverified connected clients"}
        if len(ids) > (1 if token in records and len(records) == len(ids) else 0):
            return {f"Connected client {identifier}" for identifier in ids}
        return set()

    def stop_risks(self, data, operation, name, target, live, token):
        risks = set()
        idle = []
        for identifier in target["terminals"]:
            scope = self.scope("terminal", identifier)
            row = live.get(identifier)
            task = "Saved" if not row and scope == set() else reclaim.idle_shell(self, identifier, row)[0]
            instance = target.get("terminal_instances", {}).get(identifier)
            tagged = identifier if not instance else f"{identifier}@{instance}"
            if task == "IDLE":
                idle.append(identifier)
            elif task != "Saved":
                risks.add(f"{task} terminal {tagged}")
            if data["terminals"][identifier].get("pinned"):
                risks.add(f"Pinned terminal {tagged}")
        if operation != "terminal":
            risks.update(self.stop_client_risks(name, token))
            risks.update(f"Legacy terminal {identifier}" for identifier in target["legacy"])
        return risks, idle

    def prepare(self, operation, name, token=None, destination=None):
        count = None
        if operation == "close":
            with self.locked():
                count = self.client_count(name)
                if not token and (count is None or count or self.client_records(name)):
                    raise RuntimeError("Use Ctrl-r w q in the project to close the current client")
            if token and count is not None and count > 1:
                self.leave_client(name, token, count, destination=destination)
                return
            if token and count != 1:
                raise RuntimeError("Cannot verify the project's client count")
        with self.locked() as data:
            target = self.target(data, operation, name)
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
                    target = self.target(data, operation, name)
                    risks, _ = self.stop_risks(data, operation, name, target, self.live() or {}, token)
                if risks - approved or operation in ("stop", "forget") and not confirmed_project_stop:
                    detail = {
                        "stop": "Stop the project and remove its terminal recovery records",
                        "forget": "Stop the project and delete its recovery records",
                        "terminal": "Close this terminal and remove its recovery records",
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
                self.dispatch_commit(payload)
                return
            except reclaim.TerminalRiskChanged as error:
                with self.locked() as data:
                    current = self.target(data, operation, name)
                    risks, _ = self.stop_risks(data, operation, name, current, self.live() or {}, token)
                if current == target and not risks - approved:
                    raise RuntimeError(str(error)) from error

    def dispatch_commit(self, payload):
        if payload["operation"] == "close":
            self.commit(payload)
            return
        post = shlex.quote(str(self.entry))
        argv = self.worker_args("--wait", "--pipe", "--property=RuntimeMaxSec=50s",
                                f"--property=ExecStopPost=:{post} _thaw_explicit")
        result = sp.run(argv + ["--", self.entry, "_commit", json.dumps(payload)],
                        text=True, errors="replace", capture_output=True, timeout=60)
        if result.returncode == 75:
            raise reclaim.TerminalRiskChanged(result.stderr.strip() or "The terminal or clients changed")
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "Could not complete the management operation")

    def worker_args(self, *options):
        argv = [self.app.tool_command("systemd-run"), "--user", "--quiet", "--collect", *options]
        if path := renorm_test.current():
            argv += ["--slice", renorm_test.slice_name(path)]
            if any(option.startswith("--on-") for option in options):
                argv += [f"--timer-property=Description={renorm_test.description(path)}"]
        for key in ("RENORM_TEST_RUN", "TMPDIR", "PATH", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
                    "RENORM_ORIGINAL_XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
            if key in os.environ:
                argv += ["--setenv", f"{key}={os.environ[key]}"]
        return argv

    def worker(self, *args, options=()):
        argv = self.worker_args("--no-block", *options)
        result = command(argv + ["--", self.entry, *args])
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "Could not start the management operation")

    def reap_service(self, periodic=False):
        if not reclaim.status(self)[0]:
            if not periodic:
                self.worker("_reap_terminals")
            return
        timer = self.reaper + ".timer"
        service = self.reaper + ".service"
        if self.systemctl("is-active", timer).returncode:
            post = shlex.join([self.entry.replace("%", "%%"), "_thaw_terminal"])
            options = ["--unit", self.reaper, "--property=Type=exec", "--property=RuntimeMaxSec=8s",
                       "--property=TimeoutStopSec=2s", f"--property=ExecStopPost=:{post}",
                       "--on-active=30s", "--on-unit-inactive=30s", "--timer-property=AccuracySec=1s"]
            try:
                self.worker("_reap_terminals", "automatic", options=options)
            except RuntimeError:
                if self.systemctl("is-active", timer).returncode:
                    raise
        result = self.systemctl("start", "--no-block", service)
        if result.returncode and self.systemctl("is-active", service).returncode:
            raise RuntimeError(result.stderr.strip() or "Could not start reaper")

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
                    if stopped is not None and "id" not in value:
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
        result = {"version": 3 if layout.get("version") == 3 else 2, "tabs": tabs, "files": files}
        if isinstance(layout.get("tab_order"), list):
            result["tab_order"] = [ref for ref in layout["tab_order"] if keep(ref)]
        if isinstance(layout.get("tree"), dict):
            result["tree"] = layout["tree"]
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

    def forget_recovery(self, data, name):
        self.zellij("delete-session", name)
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
        project_path = data["workspaces"][name]["path"]
        for path in {project_path, str(self.project_path(project_path, opening=False))}:
            layout = self.legacy_layout(path)
            if not any(parent.is_symlink() for parent in (layout.parent, layout.parent.parent)):
                layout.unlink(missing_ok=True)
        old = self.store / "index-v1.json"
        backup = self.read_json(old)
        if backup:
            backup["workspaces"].pop(name, None)
            backup["terminals"] = {key: value for key, value in backup["terminals"].items()
                                   if value["workspace"] != name}
            self.write_json(old, backup)
        del data["workspaces"][name]

    def commit(self, payload):
        operation, name = (payload[key] for key in ("operation", "name"))
        affected = set()
        schedule = False
        with self.locked() as data, ExitStack() as guards:
            reclaim.thaw(self)
            if operation == "close" and self.close_has_clients(name, departed=bool(payload.get("token"))):
                return
            target = self.target(data, operation, name)
            prepared = payload["target"]
            exited = (operation == "close" and prepared["ui"] and prepared.get("scope_id")
                      and not target["ui"] and not target["scope_id"] and not self.editor(name, "1")
                      and target["terminals"] == prepared["terminals"] and payload["modified"] in (None, "[]"))
            if target != prepared and not exited:
                raise reclaim.TerminalRiskChanged("The target changed. Review the project and try again.")
            live = self.live()
            stop_idle = None
            keep_recovery = operation == "close"
            if operation != "close":
                if live is None and target["terminals"]:
                    raise RuntimeError("Cannot verify the private tmux service")
                live = live or {}
                risks, idle = self.stop_risks(data, operation, name, target, live, payload.get("token"))
                if risks - set(payload["approved"]):
                    raise reclaim.TerminalRiskChanged("The terminal or clients changed")
                stop_idle = guards.enter_context(reclaim.guard_idle(self, live, idle))
                if operation != "terminal":
                    clients = self.stop_client_risks(name, payload.get("token"))
                    if clients - set(payload["approved"]):
                        raise reclaim.TerminalRiskChanged("Connected clients changed")
                    keep_recovery = (operation == "stop" and not target["terminals"] and not target["legacy"]
                                     and not clients and not data["workspaces"][name].get("operation"))
            if operation == "terminal":
                stop_idle()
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
                if stop_idle is not None:
                    stop_idle()
                if not keep_recovery:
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
                    raise reclaim.TerminalRiskChanged("The project process scope changed")
                if operation == "close" and group is not None and target["ui"]:
                    current_instance = self.workspace_instance(name, members)
                    if current_instance != target["instance"] and self.panes(name) != []:
                        raise reclaim.TerminalRiskChanged("The project UI instance changed")
                if operation == "close" and self.close_has_clients(name):
                    return
                if target["ui"] and group is not None:
                    self.zellij("kill-session", name)
                if group is not None:
                    self.stop_scope("workspace", name, expected=scope_id)
                if self.panes(name) != []:
                    raise RuntimeError("Could not verify that the project UI stopped")
                if keep_recovery:
                    project["closed"] = True
                    for identifier in target["terminals"]:
                        if live and identifier in live:
                            try:
                                mark = reclaim.checkpoint(self.terminal_marker(identifier))
                                if mark.pid in (self.scope("terminal", identifier) or ()):
                                    data["terminals"][identifier].update(cwd=mark.cwd, environment=mark.environment)
                            except (OSError, ValueError):
                                pass
                            try:
                                self.save_history(identifier)
                            except (OSError, RuntimeError, sp.SubprocessError) as error:
                                print(f"Could not checkpoint terminal history: {error}", file=sys.stderr)
                    schedule = any(not data["terminals"][identifier].get("pinned")
                                   for identifier in target["terminals"])
                else:
                    for identifier in target["terminals"]:
                        self.end_terminal(data, identifier, live)
                        self.write_index(data)
                        if operation == "stop":
                            previous = self.file_layout(previous, {identifier})
                            self.write_json(layout, previous)
                    if operation == "forget":
                        self.forget_recovery(data, name)
                    else:
                        # A retry also reconciles a layout left by an interrupted Stop.
                        removed = {ref for ref in self.layout_terminal_ids(previous) if ref not in data["terminals"]}
                        self.write_json(layout, self.file_layout(previous, removed))
                        project.pop("operation", None)
                self.write_index(data)
            self.tidy_backend()
        self.refresh_editors(affected)
        if schedule:
            try:
                self.reap_service(periodic=True)
            except (RuntimeError, OSError, sp.SubprocessError) as error:
                print(f"Automatic terminal reclamation unavailable: {error}", file=sys.stderr)

    def open_folder(self, origin, directory, token):
        self.switch(origin, self.project_for(directory, opening=True), token)

    def menu(self, action, token=None, origin=None):
        origin = origin or self.origin()
        if origin is None:
            return
        if action.startswith("shortcut:"):
            token = self.identify_client(origin, token)
            pane = os.environ.get("ZELLIJ_ORIGIN_PANE_ID")
            focused = next((row for row in self.panes(origin) or []
                            if not row.get("is_plugin") and f'terminal_{row["id"]}' == pane), None)
            shortcut = action.removeprefix("shortcut:")
            if focused is not None and self.is_editor(focused):
                message = json.dumps({"id": shortcut, "token": token})
                expression = 'luaeval("require(\'renorm.keys\').remote(_A)",' + json.dumps(message) + ")"
                if self.editor(origin, expression) != "1":
                    raise RuntimeError("The workspace editor could not run this shortcut")
            elif shortcut in ("left", "down", "up", "right"):
                self.send_client(token, shortcut)
            elif shortcut == "close_object" and focused is not None and self.is_preview(focused):
                self.zellij("--session", origin, "action", "close-pane", "--pane-id", pane)
            elif shortcut not in ("next", "previous") or focused is None or not self.is_preview(focused):
                raise RuntimeError("This shortcut requires the Neovim workspace")
            return
        token = self.identify_client(origin, token)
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
        if action in ("close", "stop"):
            self.prepare(action, origin, token=token)
            return
        if action == "recent":
            rows = sorted(self.workspaces(), key=lambda row: (-row.get("opened", 0), row["path"]))
            items = [(row["id"], " | ".join(filter(None, (row["path"], row["status"], row["tasks"]))))
                     for index, row in enumerate(rows) if index < 10 or row["active"]]
            destination = self.pick("Recent Projects", items) if items else None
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
        token = self.identify_client(origin, token)
        if action in ("left", "down", "up", "right", "zoom", "folder", "recent", "close", "stop"):
            self.send_client(token, action)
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
        parser = argparse.ArgumentParser(prog=f"renorm {action}")
        if action in ("ls", "la"):
            display.listing(parser)
            if action == "ls":
                parser.add_argument("-a", "--all", action="store_true")
            options = parser.parse_args(args)
            rows = [row for row in self.workspaces() if action == "la" or options.all or row["active"]]
            col = display.Column
            columns = (col("path", "Project", minimum=9), col("status", "Status", status=True),
                       col("tasks", "Tasks", minimum=10))
            if display.use_table(options):
                display.table(columns, rows, display.terminal_width())
            else:
                display.tsv("PROJECT\tSTATUS\tTASKS", [column.key for column in columns], rows)
        else:
            parser.add_argument("path", nargs="?", default=".")
            name = self.project_for(parser.parse_args(args).path)
            token = self.identify_client(name) if action == "close" and self.origin() == name else None
            self.prepare(action, name, token=token)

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
                scope = self.scope("terminal", identifier)
                if live is None or scope is None:
                    raise RuntimeError("Could not verify the terminal")
                row = live.get(identifier)
                if row and not row[1] and row[2] in scope:
                    result = self.tmux("display-message", "-p", "-t", "=" + identifier + ":", "#{pane_current_path}")
                    if result.returncode:
                        raise RuntimeError("Could not read the terminal directory")
                    print(result.stdout, end="")
                elif not row and scope == set():
                    print(record.get("cwd") or data["workspaces"][record["workspace"]]["path"])
                else:
                    raise RuntimeError("Could not verify the terminal directory")
        elif action in ("_terminal_history", "_terminal_rename", "_terminal_pin"):
            identifier = args[0]
            with self.locked(action != "_terminal_history") as data:
                record = data["terminals"].get(identifier)
                if not record:
                    raise RuntimeError("Terminal is no longer available")
                if action == "_terminal_history":
                    live = self.live()
                    print(self.history(identifier, live=bool(live and identifier in live)), end="")
                elif action == "_terminal_pin":
                    record["pinned"] = not record.get("pinned")
                else:
                    label = args[1].strip()
                    if not label or len(label) > 80 or not label.isprintable():
                        raise RuntimeError("Enter a printable terminal name of up to 80 characters")
                    record["name"] = label
        elif action == "_schedule_reap":
            self.reap_service()
        elif action == "_reap_terminals":
            self.reap(automatic=args == ["automatic"])
        elif action == "_thaw_terminal":
            invocation = os.environ.get("INVOCATION_ID")
            if invocation:
                reclaim.thaw(self, invocation=invocation)
        elif action == "_thaw_explicit":
            invocation = os.environ.get("INVOCATION_ID")
            if invocation:
                with self.locked():
                    reclaim.thaw_explicit(self, invocation)
        elif action == "_commit":
            payload = json.loads(args[0])
            try:
                self.commit(payload)
            except reclaim.TerminalRiskChanged as error:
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
            workspace, identifier, venv = args
            env = self.app.terminal_env()
            env.update(RENORM_ROOT=str(self.app.ROOT), RENORM_WORKSPACE=workspace, RENORM_TERMINAL_ID=identifier,
                       RENORM_TERMINAL_MARKER=str(self.terminal_marker(identifier)), RENORM_PYTHON_ENV=venv)
            self.app.execute("bash", "--rcfile", self.app.ROOT / "config/shell/rc.bash", "-i", env=env)
        else:
            raise RuntimeError(f"Unknown internal operation: {action}")
