"""Classify direct RenormTerm activity evidence without Core tools or Manager.

Maintenance uses this reader for independent safety decisions. `renorm ls`
uses normal Zellij/tmux read-only queries and falls back to this reader when
those tools are unavailable. Preview panes live inside the workspace Zellij
session, so workspace and persistent-terminal evidence already covers them;
stale preview resource directories are cleanup artifacts only.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess as sp

import renorm_platform
import renorm_process


ACTIVE = "active"
INACTIVE = "inactive"
UNKNOWN = "unknown"
_ZELLIJ_INFRASTRUCTURE = {"api", "web_server_bus"}


def _valid_pid(value):
    return type(value) is int and value > 0


def _workspace_name(path):
    return "renormterm-" + hashlib.sha256(os.fsencode(path)).hexdigest()[:12]


def validate_index(data):
    """Validate project index records and return independent copies."""
    if not isinstance(data, dict):
        raise ValueError("Invalid management index")
    workspaces = data.get("workspaces", {})
    terminals = data.get("terminals", {})
    if not isinstance(workspaces, dict) or not isinstance(terminals, dict):
        raise ValueError("Invalid management index")
    records, terminal_records = {}, {}
    for name, record in workspaces.items():
        if (not isinstance(record, dict) or not isinstance(record.get("path"), str)
                or not record["path"]):
            raise ValueError("Invalid workspace record")
        path = Path(record["path"])
        if not path.is_absolute() or _workspace_name(path) != name:
            raise ValueError("Invalid workspace record")
        records[name] = dict(record)
    for identifier, record in terminals.items():
        if (not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier)
                or not isinstance(record, dict) or record.get("workspace") not in records
                or not isinstance(record.get("name"), str)
                or not isinstance(record.get("created"), int)):
            raise ValueError("Invalid terminal record")
        terminal_records[identifier] = dict(record)
    return {"workspaces": records, "terminals": terminal_records}


def _socket_root(app, reasons):
    try:
        return renorm_platform.socket_root(
            Path(app.RUNTIME), Path(app.CACHE).parent, False, namespace=Path(app.STATE))
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as error:
        reasons.append(f"runtime socket root could not be verified: {error}")
        return None


def _live_process(pid, start):
    if not renorm_process.valid_start(start):
        return None, "invalid process start identity"
    try:
        identity = renorm_process.process(pid)
    except (ProcessLookupError, FileNotFoundError):
        return False, None
    except (OSError, RuntimeError, ValueError, TypeError, sp.SubprocessError) as error:
        return None, str(error)
    if identity.start != start or identity.state in ("Z", "X"):
        return False, None
    return True, None


def _read_record(path, label):
    """Read a regular owned record, distinguishing missing, unreadable and invalid types."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "missing", None
    except OSError as error:
        return "error", f"{label} is unreadable: {path}: {error}"
    if stat.S_ISLNK(info.st_mode):
        return "invalid", f"{label} is a symlink: {path}"
    if not stat.S_ISREG(info.st_mode):
        return "invalid", f"{label} is not a regular file: {path}"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return "missing", None
    except OSError as error:
        return "error", f"{label} is unreadable: {path}: {error}"
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return "invalid", f"{label} is not a regular file: {path}"
        with os.fdopen(fd, "rb", closefd=False) as handle:
            payload = handle.read()
        return "ok", payload
    except OSError as error:
        return "error", f"{label} is unreadable: {path}: {error}"
    finally:
        os.close(fd)


def _read_clients(socket_root, reasons):
    if socket_root is None:
        return set(), False
    clients = socket_root / "clients"
    try:
        info = clients.lstat()
    except FileNotFoundError:
        return set(), True
    except OSError as error:
        reasons.append(f"client records directory is unreadable: {clients}: {error}")
        return set(), False
    if stat.S_ISLNK(info.st_mode):
        reasons.append(f"client records directory is a symlink: {clients}")
        return set(), False
    if not stat.S_ISDIR(info.st_mode):
        reasons.append(f"client records path is not a directory: {clients}")
        return set(), False
    try:
        entries = sorted(clients.iterdir())
    except OSError as error:
        reasons.append(f"client records directory is unreadable: {clients}: {error}")
        return set(), False
    projects, complete = set(), True

    def fault(message):
        nonlocal complete
        reasons.append(message)
        complete = False

    for entry in entries:
        if not re.fullmatch(r"[0-9a-f]{32}", entry.name):
            fault(f"unexpected client record entry: {entry}")
            continue
        try:
            entry_info = entry.lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            fault(f"client record entry is unreadable: {entry}: {error}")
            continue
        if stat.S_ISLNK(entry_info.st_mode):
            fault(f"client record directory is a symlink: {entry}")
            continue
        if not stat.S_ISDIR(entry_info.st_mode):
            fault(f"client record entry is not a directory: {entry}")
            continue
        record_path = entry / "client.json"
        kind, payload = _read_record(record_path, "client record")
        if kind == "missing":
            continue
        if kind != "ok":
            fault(payload)
            continue
        try:
            record = json.loads(payload.decode("utf-8"))
        except (UnicodeError, ValueError) as error:
            fault(f"client record is invalid: {record_path}: {error}")
            continue
        if not isinstance(record, dict) or not record:
            fault(f"client record is invalid: {record_path}")
            continue
        if (not isinstance(record.get("project"), str) or not record["project"]
                or not _valid_pid(record.get("pid"))
                or not isinstance(record.get("start"), str)
                or not renorm_process.valid_start(record["start"])):
            fault(f"client record is invalid: {record_path}")
            continue
        live, error = _live_process(record["pid"], record["start"])
        if error:
            fault(f"client record {record_path}: cannot verify process {record['pid']}: {error}")
        elif live:
            projects.add(record["project"])
    return projects, complete


def read_index(app, reasons):
    empty = {"workspaces": {}, "terminals": {}, "error": None, "legacy": False}
    store = Path(app.STATE) / "managed"
    try:
        info = store.lstat()
    except FileNotFoundError:
        return empty
    except OSError as error:
        message = f"managed project store is unreadable: {store}: {error}"
        reasons.append(message)
        return dict(empty, error=message)
    if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o077):
        message = f"managed project store is unsafe: {store}"
        reasons.append(message)
        return dict(empty, error=message)
    index = store / "index.json"
    try:
        import renorm_managed
    except ImportError as error:
        message = f"managed project index reader is unavailable: {error}"
        reasons.append(message)
        return dict(empty, error=message)

    def invalid(error, *, legacy=False):
        message = f"managed project index is unreadable or invalid: {index}: {error}"
        reasons.append(message)
        return dict(empty, error=message, legacy=legacy)

    try:
        data = renorm_managed.read_project_index(index)
    except renorm_managed.LegacyProjectIndex as error:
        return invalid(error, legacy=True)
    except (OSError, ValueError, UnicodeError, RuntimeError) as error:
        return invalid(error)
    if data is None:
        return empty
    try:
        records = validate_index(data)
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        return invalid(error)
    return {"workspaces": records["workspaces"], "terminals": records["terminals"],
            "error": None, "legacy": False}


def _session_endpoint_live(path):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.2)
            probe.connect(str(path))
        return True
    except (ConnectionRefusedError, FileNotFoundError):
        return False
    except OSError:
        return None


def _zellij_server_names(socket_root):
    """Return socket-path -> session-name mappings from live server processes."""
    if getattr(renorm_platform, "DARWIN", False):
        return _darwin_zellij_server_names(socket_root)
    return _linux_zellij_server_names(socket_root)


def _linux_zellij_server_names(socket_root):
    names, errors = {}, {}
    root = os.path.normpath(str(socket_root))
    try:
        entries = list(Path("/proc").iterdir())
    except OSError as error:
        return None, f"zellij server processes are unreadable: /proc: {error}"
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            arguments = (entry / "cmdline").read_bytes().split(b"\0")
        except (FileNotFoundError, ProcessLookupError, NotADirectoryError):
            continue
        except OSError:
            continue
        paths = []
        for index, value in enumerate(arguments[:-1]):
            if value != b"--server":
                continue
            path = os.path.normpath(os.fsdecode(arguments[index + 1]))
            if path.startswith(root + os.sep):
                paths.append(path)
        if not paths:
            continue
        try:
            environ = (entry / "environ").read_bytes().split(b"\0")
        except (FileNotFoundError, ProcessLookupError, NotADirectoryError):
            continue
        except OSError as error:
            for path in paths:
                errors.setdefault(
                    path, f"zellij server environment is unreadable: "
                          f"/proc/{entry.name}/environ: {error}")
            continue
        session = None
        for item in environ:
            if item.startswith(b"ZELLIJ_SESSION_NAME="):
                try:
                    session = item.split(b"=", 1)[1].decode("utf-8")
                except UnicodeError:
                    session = None
                break
        if not session or any(char in session for char in ("\0", "\n", "\r")):
            for path in paths:
                errors.setdefault(
                    path, f"zellij server session name is unavailable: "
                          f"/proc/{entry.name}/environ")
            continue
        for path in paths:
            previous = names.get(path)
            if previous is None:
                names[path] = session
            elif previous != session:
                errors.setdefault(
                    path, f"conflicting Zellij session names for {path}: "
                          f"{previous}, {session}")
    return names, errors


def _darwin_zellij_server_names(socket_root):
    names, errors = {}, {}
    root = os.path.normpath(str(socket_root))
    try:
        listing = sp.run(
            ["/bin/ps", "-axww", "-o", "pid=,command="],
            capture_output=True, text=True, timeout=15, env=dict(os.environ, LC_ALL="C"))
    except (OSError, sp.SubprocessError) as error:
        return None, f"zellij server processes are unreadable: /bin/ps: {error}"
    if listing.returncode:
        return None, f"zellij server processes are unreadable: /bin/ps: {listing.stderr.strip()}"
    matches = []
    for line in listing.stdout.splitlines():
        pid, separator, command = line.strip().partition(" ")
        if not separator or not pid.isdigit():
            continue
        arguments = command.split()
        for index, value in enumerate(arguments[:-1]):
            if value != "--server":
                continue
            path = os.path.normpath(arguments[index + 1])
            if path.startswith(root + os.sep):
                matches.append((pid, path))
    for pid, path in matches:
        try:
            result = sp.run(
                ["/bin/ps", "eww", "-p", pid, "-o", "command="],
                capture_output=True, text=True, timeout=15, env=dict(os.environ, LC_ALL="C"))
        except (OSError, sp.SubprocessError) as error:
            errors.setdefault(path, f"zellij server environment is unreadable: /bin/ps: {error}")
            continue
        if result.returncode:
            errors.setdefault(
                path, f"zellij server environment is unreadable: "
                      f"/bin/ps -p {pid}: {result.stderr.strip()}")
            continue
        match = re.search(r"(?:^|\s)ZELLIJ_SESSION_NAME=([^\s]+)", result.stdout)
        if not match:
            errors.setdefault(path, f"zellij server session name is unavailable: /bin/ps -p {pid}")
            continue
        session = match.group(1)
        previous = names.get(path)
        if previous is None:
            names[path] = session
        elif previous != session:
            errors.setdefault(
                path, f"conflicting Zellij session names for {path}: {previous}, {session}")
    return names, errors


def _zellij_activity(socket_root, reasons):
    """Return (session states, unverifiable) from direct Zellij sockets."""
    if socket_root is None:
        return {}, True
    try:
        root_info = socket_root.lstat()
    except FileNotFoundError:
        return {}, False
    except OSError as error:
        reasons.append(f"zellij socket directory is unreadable: {socket_root}: {error}")
        return {}, True
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        reasons.append(f"zellij socket directory is unsafe: {socket_root}")
        return {}, True
    try:
        entries = list(socket_root.iterdir())
    except OSError as error:
        reasons.append(f"zellij socket directory is unreadable: {socket_root}: {error}")
        return {}, True
    directories, unverifiable = [], False
    for entry in entries:
        if not entry.name.startswith("contract_version_"):
            continue
        try:
            info = entry.lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            reasons.append(f"zellij socket directory is unreadable: {entry}: {error}")
            unverifiable = True
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            reasons.append(f"zellij socket directory is unsafe: {entry}")
            unverifiable = True
            continue
        directories.append(entry)
    live = []
    for directory in directories:
        try:
            children = list(directory.iterdir())
        except FileNotFoundError:
            continue
        except OSError as error:
            reasons.append(f"zellij socket directory is unreadable: {directory}: {error}")
            unverifiable = True
            continue
        for path in children:
            if path.name in _ZELLIJ_INFRASTRUCTURE or path.name.startswith("."):
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            except OSError as error:
                reasons.append(f"zellij socket is unreadable: {path}: {error}")
                unverifiable = True
                continue
            if not stat.S_ISSOCK(info.st_mode):
                continue
            state = _session_endpoint_live(path)
            if state is None:
                reasons.append(f"zellij session socket cannot be verified: {path}")
                unverifiable = True
            elif state:
                live.append(path)
    if not live:
        return {}, unverifiable
    names, errors = _zellij_server_names(socket_root)
    if names is None:
        reasons.append(errors)
        return {}, True
    states = {}
    for path in live:
        key = os.path.normpath(str(path))
        if key in errors:
            reasons.append(errors[key])
            unverifiable = True
            continue
        session = names.get(key)
        if session:
            states[session] = ACTIVE
        elif re.fullmatch(r"[0-9a-f]{12}", path.name):
            reasons.append(f"zellij session name cannot be verified for socket: {path}")
            unverifiable = True
    return states, unverifiable


def _tmux_socket_state(socket_root, reasons):
    if socket_root is None:
        return UNKNOWN
    path = socket_root / "tmux"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return INACTIVE
    except OSError as error:
        reasons.append(f"private tmux socket is unreadable: {path}: {error}")
        return UNKNOWN
    if not stat.S_ISSOCK(info.st_mode):
        reasons.append(f"private tmux path is not a Unix socket: {path}")
        return UNKNOWN
    live = _session_endpoint_live(path)
    if live is None:
        reasons.append(f"private tmux socket cannot be verified: {path}")
        return UNKNOWN
    return ACTIVE if live else INACTIVE


def backend_owner(socket_path, *, reasons=None):
    """Return whether tmux-owner.json proves a live Darwin private backend.

    ``True`` is a matching live owner, ``False`` is verified stale evidence and
    ``None`` means ownership is pending or cannot be verified.
    """

    def unknown(message):
        if reasons is not None:
            reasons.append(message)
        return None

    socket_path = Path(socket_path)
    try:
        if socket_path.is_symlink():
            return unknown(f"private tmux socket is a symlink: {socket_path}")
        owner = socket_path.parent / "tmux-owner.json"
        kind, payload = _read_record(owner, "private tmux owner record")
        if kind == "missing":
            try:
                info = socket_path.lstat()
            except FileNotFoundError:
                return False
            except OSError as error:
                return unknown(f"private tmux socket is unreadable: {socket_path}: {error}")
            if not stat.S_ISSOCK(info.st_mode):
                return unknown(f"private tmux path is not a Unix socket: {socket_path}")
            live = _session_endpoint_live(socket_path)
            if live is False:
                return False
            if live is None:
                return unknown(f"private tmux socket cannot be verified: {socket_path}")
            return unknown(f"private tmux socket has no owner record: {socket_path}")
        if kind != "ok":
            return unknown(payload)
        try:
            record = json.loads(payload.decode("utf-8"))
        except (UnicodeError, ValueError) as error:
            return unknown(f"private tmux owner record is invalid: {owner}: {error}")
        if (not isinstance(record, dict) or not record
                or not renorm_process.valid_boot_id(record.get("boot"))):
            return unknown(f"private tmux owner record is invalid: {owner}")
        try:
            boot = renorm_process.boot_id()
        except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
            return unknown(f"current boot identity could not be verified for {owner}: {error}")
        if not renorm_process.valid_boot_id(boot):
            return unknown(f"current boot identity is invalid for {owner}")
        if record["boot"].lower() != boot.lower():
            return False
        if record.get("pending"):
            return unknown(f"private tmux owner record is pending: {owner}")
        pid, start = record.get("pid"), record.get("start")
        if (not _valid_pid(pid) or not isinstance(start, str)
                or not renorm_process.valid_start(start)):
            return unknown(f"private tmux owner record is invalid: {owner}")
        live, error = _live_process(pid, start)
        if error:
            return unknown(f"cannot verify private tmux owner process {pid} for {owner}: {error}")
        return live is True
    except OSError as error:
        return unknown(f"private tmux owner evidence is unreadable for {socket_path}: {error}")


def _linux_scopes(app, host, reasons):
    if not getattr(host, "MANAGED", False):
        return set(), set(), False, False
    try:
        tag = hashlib.sha256(os.fsencode(Path(app.STATE))).hexdigest()[:10]
        import renorm_linux
        workspaces, identifiers, backend, uncertain = renorm_linux.activity_scopes(tag)
    except (ImportError, OSError, RuntimeError, ValueError, AttributeError, TypeError) as error:
        reasons.append(f"owned process scopes could not be inspected: {error}")
        return set(), set(), False, True
    if uncertain:
        reasons.append(
            f"owned process scope evidence in /proc is unreadable (renorm-{tag}-*.scope)")
    return workspaces, identifiers, backend, uncertain


def _terminal_label(records, identifier):
    record = records.get(identifier) or {}
    return record.get("name") or identifier


def _terminal_evidence(index, socket_root, host, scope_terminals,
                       scope_backend, scope_unverifiable, reasons):
    records = index["terminals"]
    socket_state = _tmux_socket_state(socket_root, reasons)
    owner_state = INACTIVE
    if getattr(host, "DARWIN", False):
        if socket_root is None:
            owner_state = UNKNOWN
        else:
            owner = backend_owner(socket_root / "tmux", reasons=reasons)
            owner_state = ACTIVE if owner is True else (UNKNOWN if owner is None else INACTIVE)
    backend_active = (socket_state == ACTIVE or owner_state == ACTIVE or bool(scope_backend))
    unknown = (socket_state == UNKNOWN or owner_state == UNKNOWN
               or bool(scope_unverifiable))
    labels, by_workspace = [], {}

    def add(label, workspace=None):
        if label not in labels:
            labels.append(label)
        if workspace:
            workspace_labels = by_workspace.setdefault(workspace, [])
            if label not in workspace_labels:
                workspace_labels.append(label)

    live_ids = sorted(scope_terminals)
    if live_ids:
        for identifier in live_ids:
            record = records.get(identifier)
            add(_terminal_label(records, identifier), record.get("workspace") if record else None)
    elif backend_active:
        add("private backend")
    return {"active": backend_active or bool(live_ids), "labels": labels,
            "by_workspace": by_workspace, "unknown": unknown}


def display_project_path(app, value):
    try:
        path = Path(value).expanduser().resolve()
        home = Path(app.HOME).expanduser().resolve()
    except (OSError, RuntimeError):
        return str(value)
    if path == home:
        return "~"
    if path.is_relative_to(home):
        return "~/" + str(path.relative_to(home))
    return str(path)


def _session_labels(app, registry, origin, sessions):
    labels, details = [], []
    for session in sessions:
        path = registry.get(session)
        current = bool(origin and session == origin)
        if path:
            label = display_project_path(app, path)
            if current:
                label += " (Current)"
        else:
            label = session
        labels.append(label)
        details.append({"session": session, "path": path,
                        "display": display_project_path(app, path) if path else None,
                        "current": current})
    return labels, details


def _origin(workspaces):
    origin = os.environ.get("ZELLIJ_SESSION_NAME")
    if not origin and os.environ.get("RENORM_TERMINAL_ID"):
        origin = os.environ.get("RENORM_WORKSPACE")
    return origin if origin and origin in workspaces else None


def activity(app):
    """Describe direct activity evidence for maintenance and workspace listing."""
    reasons = []
    host = getattr(app, "host", renorm_platform)
    socket_root = _socket_root(app, reasons)
    index = read_index(app, reasons)
    zellij_states, zellij_unverifiable = _zellij_activity(socket_root, reasons)
    client_projects, clients_complete = _read_clients(socket_root, reasons)
    scope_workspaces, scope_terminals, scope_backend, scope_unverifiable = _linux_scopes(
        app, host, reasons)
    terminal = _terminal_evidence(
        index, socket_root, host, scope_terminals, scope_backend, scope_unverifiable, reasons)
    active_sessions = {name for name, state in zellij_states.items() if state == ACTIVE}
    active_sessions.update(scope_workspaces)
    active_sessions.update(client_projects)
    workspace_states = {}
    for name in index["workspaces"]:
        socket_state = zellij_states.get(name, INACTIVE)
        workspace_live = (socket_state == ACTIVE or name in scope_workspaces
                          or name in client_projects)
        live_terms = terminal["by_workspace"].get(name, [])
        has_terminals = any(item.get("workspace") == name
                            for item in index["terminals"].values())
        terminal_unknown = bool(not live_terms and terminal["unknown"] and has_terminals)
        if workspace_live:
            state = ACTIVE
            attached = (name in client_projects) if clients_complete else None
        elif live_terms:
            state, attached = ACTIVE, False
        elif (socket_state == UNKNOWN or zellij_unverifiable or scope_unverifiable
              or not clients_complete or terminal_unknown):
            state, attached = UNKNOWN, None
        else:
            state, attached = INACTIVE, False
        workspace_states[name] = {
            "state": state,
            "workspace_live": workspace_live,
            "attached": attached,
            "terminals": list(live_terms),
            "terminal_unknown": terminal_unknown,
            "has_terminals": has_terminals,
        }
    unknown = bool(reasons)
    active = bool(active_sessions) or terminal["active"]
    status = ACTIVE if active else (UNKNOWN if unknown else INACTIVE)
    registry = {name: record["path"] for name, record in index["workspaces"].items()}
    _labels, workspaces = _session_labels(app, registry, _origin(registry), sorted(active_sessions))
    return {
        "status": status,
        "sessions": sorted(active_sessions),
        "terminals": terminal["labels"],
        "workspaces": workspaces,
        "unknown": unknown,
        "evidence": reasons,
        "workspace_states": workspace_states,
        "workspace_records": index["workspaces"],
        "terminal_records": index["terminals"],
        "index_error": index["error"],
        "index_legacy": index["legacy"],
    }


def status_of(activity_result):
    status = activity_result.get("status")
    if status in (ACTIVE, INACTIVE, UNKNOWN):
        return status
    if activity_result.get("sessions") or activity_result.get("terminals"):
        return ACTIVE
    if activity_result.get("unknown"):
        return UNKNOWN
    return INACTIVE


def blocks(activity_result):
    return status_of(activity_result) != INACTIVE


def activity_message(activity_result):
    parts = []
    workspaces = activity_result.get("workspaces") or []
    known = {item.get("session") for item in workspaces if item.get("path")}
    labeled = [item for item in workspaces if item.get("path")]
    if labeled:
        labels = []
        for item in labeled:
            path = item.get("path")
            label = item.get("display") or path
            if item.get("current") and not label.endswith(" (Current)"):
                label += " (Current)"
            labels.append(label)
        parts.append("workspaces: " + ", ".join(labels))
    unresolved = [name for name in activity_result.get("sessions") or [] if name not in known]
    if unresolved:
        parts.append("sessions: " + ", ".join(unresolved))
    if activity_result.get("terminals"):
        parts.append("terminals: " + ", ".join(activity_result["terminals"]))
    if activity_result.get("unknown"):
        evidence = [str(item) for item in activity_result.get("evidence") or []]
        parts.append("unverified process state"
                     + (": " + "; ".join(evidence) if evidence else ""))
    return "; ".join(parts)
