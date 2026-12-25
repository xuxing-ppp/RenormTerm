"""Read direct runtime activity evidence without Core tools or Manager loading.

Every evidence source is read from owned sockets, process identities, owner
records, preview resources, the project index or platform process data.  Missing
or broken managed commands are never executed or treated as evidence.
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


_ZELLIJ_INFRASTRUCTURE = {"api", "web_server_bus"}


def _valid_pid(value):
    return type(value) is int and value > 0


def _unknown(reasons, message):
    reasons.append(message)


def _socket_root(app, reasons):
    try:
        return renorm_platform.socket_root(
            Path(app.RUNTIME), Path(app.CACHE).parent, False, namespace=Path(app.STATE))
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as error:
        _unknown(reasons, f"runtime socket root could not be verified: {error}")
        return None


def _live_process(pid, start, reasons, description):
    try:
        identity = renorm_process.process(pid)
    except (ProcessLookupError, FileNotFoundError):
        return False
    except (OSError, RuntimeError, ValueError, TypeError, sp.SubprocessError) as error:
        _unknown(reasons, f"{description}: cannot verify process {pid}: {error}")
        return None
    if identity.start != start:
        return False
    if identity.state in ("Z", "X"):
        return False
    return True


def _read_clients(socket_root, reasons):
    clients = socket_root / "clients"
    if not os.path.lexists(clients):
        return set()
    if clients.is_symlink():
        _unknown(reasons, f"client records directory is a symlink: {clients}")
        return set()
    try:
        info = clients.lstat()
    except OSError as error:
        _unknown(reasons, f"client records directory is unreadable: {clients}: {error}")
        return set()
    if not stat.S_ISDIR(info.st_mode):
        _unknown(reasons, f"client records path is not a directory: {clients}")
        return set()
    try:
        entries = sorted(clients.iterdir())
    except OSError as error:
        _unknown(reasons, f"client records directory is unreadable: {clients}: {error}")
        return set()
    projects = set()
    for entry in entries:
        if not re.fullmatch(r"[0-9a-f]{32}", entry.name):
            _unknown(reasons, f"unexpected client record entry: {entry}")
            continue
        try:
            entry_info = entry.lstat()
        except OSError as error:
            _unknown(reasons, f"client record entry is unreadable: {entry}: {error}")
            continue
        if stat.S_ISLNK(entry_info.st_mode):
            _unknown(reasons, f"client record directory is a symlink: {entry}")
            continue
        if not stat.S_ISDIR(entry_info.st_mode):
            _unknown(reasons, f"client record entry is not a directory: {entry}")
            continue
        record_path = entry / "client.json"
        if not os.path.lexists(record_path):
            _unknown(reasons, f"client record is missing: {record_path}")
            continue
        try:
            if record_path.is_symlink():
                raise RuntimeError("symlink")
            record = json.loads(record_path.read_text())
        except FileNotFoundError:
            continue
        except (OSError, ValueError, UnicodeError, RuntimeError) as error:
            _unknown(reasons, f"client record is unreadable: {record_path}: {error}")
            continue
        if not isinstance(record, dict):
            _unknown(reasons, f"client record is invalid: {record_path}")
            continue
        if not record:
            continue
        if (not isinstance(record.get("project"), str) or not record["project"]
                or not _valid_pid(record.get("pid"))
                or not isinstance(record.get("start"), str) or not record["start"]):
            _unknown(reasons, f"client record is invalid: {record_path}")
            continue
        state = _live_process(record["pid"], record["start"], reasons,
                              f"client record {record_path}")
        if state is True:
            projects.add(record["project"])
    return projects


def _workspace_name(path):
    return "renormterm-" + hashlib.sha256(os.fsencode(path)).hexdigest()[:12]


def _read_index(app, reasons):
    empty = {"workspaces": {}, "terminals": {}, "operations": []}
    store = Path(app.STATE) / "managed"
    if not os.path.lexists(store):
        return empty
    try:
        info = store.lstat()
    except OSError as error:
        _unknown(reasons, f"managed project store is unreadable: {store}: {error}")
        return empty
    if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o077):
        _unknown(reasons, f"managed project store is unsafe: {store}")
        return empty
    index = store / "index.json"
    if not os.path.lexists(index):
        return empty
    try:
        import renorm_managed
        data = renorm_managed.read_project_index(index)
    except (OSError, ValueError, UnicodeError, RuntimeError) as error:
        _unknown(reasons, f"managed project index is unreadable or invalid: {index}: {error}")
        return empty
    if data is None:
        return empty
    try:
        workspaces = data.get("workspaces", {})
        terminals = data.get("terminals", {})
        if not isinstance(workspaces, dict) or not isinstance(terminals, dict):
            raise ValueError("Invalid management index")
        registry, operations = {}, []
        for name, record in workspaces.items():
            if (not isinstance(record, dict) or not isinstance(record.get("path"), str)
                    or not record["path"]):
                raise ValueError("Invalid workspace record")
            path = Path(record["path"])
            if not path.is_absolute() or _workspace_name(path) != name:
                raise ValueError("Invalid workspace record")
            registry[name] = record["path"]
            if record.get("operation"):
                operations.append(name)
        records = {}
        for identifier, record in terminals.items():
            if (not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier)
                    or not isinstance(record, dict) or record.get("workspace") not in registry
                    or not isinstance(record.get("name"), str)
                    or not isinstance(record.get("created"), int)):
                raise ValueError("Invalid terminal record")
            records[identifier] = dict(record)
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        _unknown(reasons, f"managed project index is unreadable or invalid: {index}: {error}")
        return empty
    return {"workspaces": registry, "terminals": records, "operations": operations}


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


def _zellij_activity(socket_root, reasons):
    states = {}
    if socket_root is None:
        return states
    try:
        root_info = socket_root.lstat()
    except FileNotFoundError:
        return states
    except OSError as error:
        _unknown(reasons, f"zellij socket directory is unreadable: {socket_root}: {error}")
        return states
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        _unknown(reasons, f"zellij socket directory is unsafe: {socket_root}")
        return states
    try:
        entries = list(socket_root.iterdir())
    except OSError as error:
        _unknown(reasons, f"zellij socket directory is unreadable: {socket_root}: {error}")
        return states
    directories = [socket_root]
    for entry in entries:
        if not entry.name.startswith("contract_version_"):
            continue
        try:
            info = entry.lstat()
        except OSError as error:
            _unknown(reasons, f"zellij socket directory is unreadable: {entry}: {error}")
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            _unknown(reasons, f"zellij socket directory is unsafe: {entry}")
            continue
        directories.append(entry)
    exclude = socket_root / "tmux"
    for directory in directories:
        try:
            children = list(directory.iterdir())
        except OSError as error:
            _unknown(reasons, f"zellij socket directory is unreadable: {directory}: {error}")
            continue
        for path in children:
            if path == exclude:
                continue
            if path.name in _ZELLIJ_INFRASTRUCTURE or path.name.startswith("."):
                continue
            try:
                info = path.lstat()
            except OSError as error:
                _unknown(reasons, f"zellij socket is unreadable: {path}: {error}")
                continue
            if not stat.S_ISSOCK(info.st_mode):
                continue
            live = _session_endpoint_live(path)
            if live is None:
                _unknown(reasons, f"zellij session socket cannot be verified: {path}")
            elif live:
                states[path.name] = True
            else:
                states.setdefault(path.name, False)
    return states


def _endpoint_state(path, reasons, label):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError as error:
        _unknown(reasons, f"{label} socket is unreadable: {path}: {error}")
        return False
    if not stat.S_ISSOCK(info.st_mode):
        _unknown(reasons, f"{label} path is not a Unix socket: {path}")
        return False
    live = _session_endpoint_live(path)
    if live is None:
        _unknown(reasons, f"{label} socket cannot be verified: {path}")
        return False
    return bool(live)


def backend_owner(socket_path, boot=None, *, reasons=None):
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
        try:
            if owner.is_symlink():
                return unknown(f"private tmux owner record is a symlink: {owner}")
            text = owner.read_text()
        except FileNotFoundError:
            if not os.path.lexists(socket_path):
                return False
            try:
                info = socket_path.lstat()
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
        except (OSError, UnicodeError) as error:
            return unknown(f"private tmux owner record is unreadable: {owner}: {error}")
        try:
            record = json.loads(text)
        except ValueError as error:
            return unknown(f"private tmux owner record is invalid: {owner}: {error}")
        if not isinstance(record, dict) or not record or not isinstance(record.get("boot"), str):
            return unknown(f"private tmux owner record is invalid: {owner}")
        if boot is None:
            try:
                boot = renorm_process.boot_id()
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                return unknown(f"current boot identity could not be verified for {owner}: {error}")
        if record.get("boot") != boot:
            return False
        if record.get("pending"):
            return unknown(f"private tmux owner record is pending: {owner}")
        pid, start = record.get("pid"), record.get("start")
        if not _valid_pid(pid) or not isinstance(start, str) or not start:
            return unknown(f"private tmux owner record is invalid: {owner}")
        try:
            identity = renorm_process.process(pid)
        except (ProcessLookupError, FileNotFoundError):
            return False
        except (OSError, RuntimeError, ValueError, TypeError, sp.SubprocessError) as error:
            return unknown(f"cannot verify private tmux owner process {pid} for {owner}: {error}")
        return identity.start == start and identity.state not in ("Z", "X")
    except OSError as error:
        return unknown(f"private tmux owner evidence is unreadable for {socket_path}: {error}")


def _terminal_label(records, identifier):
    record = records.get(identifier) or {}
    return record.get("name") or identifier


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


def preview_roots(app, reasons=None):
    cache = Path(app.CACHE)
    roots = [cache / "preview"]
    workspaces = cache / "workspaces"
    try:
        if workspaces.is_symlink():
            if reasons is not None:
                _unknown(reasons, f"preview workspace directory is a symlink: {workspaces}")
            return roots
        if workspaces.exists():
            for path in workspaces.iterdir():
                if path.name.startswith(str(app.APP) + "-") and not path.is_symlink():
                    roots.append(path / "preview")
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError as error:
        if reasons is not None:
            _unknown(reasons, f"preview workspace directory is unreadable: {workspaces}: {error}")
    return roots


def preview_state(path, reasons=None):
    """Return True for a live preview, False when ended or stale, None unknown."""
    path = Path(path)

    def unknown(message):
        if reasons is not None:
            _unknown(reasons, message)
        return None

    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError as error:
        return unknown(f"preview resource is unreadable: {path}: {error}")
    if stat.S_ISLNK(info.st_mode):
        return unknown(f"preview resource is a symlink: {path}")
    if not stat.S_ISDIR(info.st_mode):
        return False
    try:
        pid = int(path.name)
    except ValueError:
        return False
    if pid < 1:
        return False
    try:
        identity = renorm_process.process(pid)
    except (ProcessLookupError, FileNotFoundError):
        return False
    except (OSError, RuntimeError, ValueError, TypeError, sp.SubprocessError) as error:
        return unknown(f"preview process {pid} could not be verified for {path}: {error}")
    if identity.state in ("Z", "X"):
        return False
    try:
        started = renorm_process.start_epoch(identity)
    except (OSError, RuntimeError, ValueError, TypeError) as error:
        return unknown(f"preview process start identity could not be verified for {path}: {error}")
    # A directory older than the owning process was left by a reused PID.
    # /proc/stat btime can differ from the real start time by up to one second.
    if started > info.st_mtime + 1:
        return False
    return True


def _previews(app, reasons):
    live = []
    for root in preview_roots(app, reasons):
        try:
            info = root.lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            _unknown(reasons, f"preview directory is unreadable: {root}: {error}")
            continue
        if stat.S_ISLNK(info.st_mode):
            _unknown(reasons, f"preview directory is a symlink: {root}")
            continue
        if not stat.S_ISDIR(info.st_mode):
            continue
        try:
            entries = sorted(root.iterdir())
        except OSError as error:
            _unknown(reasons, f"preview directory is unreadable: {root}: {error}")
            continue
        for path in entries:
            if not path.name.isdecimal():
                continue
            state = preview_state(path, reasons)
            if state is True:
                live.append(str(path))
    return live


def _origin(workspaces):
    origin = os.environ.get("ZELLIJ_SESSION_NAME")
    if not origin and os.environ.get("RENORM_TERMINAL_ID"):
        origin = os.environ.get("RENORM_WORKSPACE")
    return origin if origin and origin in workspaces else None


def activity(app):
    """Describe running components from direct evidence without changing them."""
    reasons = []
    host = getattr(app, "host", renorm_platform)
    socket_root = _socket_root(app, reasons)
    index = _read_index(app, reasons)
    states = _zellij_activity(socket_root, reasons)
    if socket_root is not None:
        for project in _read_clients(socket_root, reasons):
            states[project] = True
    sessions = {name for name, live in states.items() if live}
    terminals = []
    if getattr(host, "DARWIN", False) and socket_root is not None:
        owner = backend_owner(socket_root / "tmux", reasons=reasons)
        if owner is True:
            terminals.append("private backend")
    elif getattr(host, "MANAGED", False):
        try:
            import renorm_linux
            tag = hashlib.sha256(os.fsencode(Path(app.STATE))).hexdigest()[:10]
            workspaces, identifiers, backend, uncertain = renorm_linux.activity_scopes(tag)
        except (ImportError, OSError, RuntimeError, ValueError, AttributeError, TypeError) as error:
            _unknown(reasons, f"owned process scopes could not be inspected: {error}")
        else:
            sessions.update(workspaces)
            if backend:
                terminals.append("private backend")
            for identifier in sorted(identifiers):
                label = _terminal_label(index["terminals"], identifier)
                if label not in terminals:
                    terminals.append(label)
            if uncertain:
                _unknown(reasons, f"owned process scope evidence in /proc is unreadable "
                                  f"(renorm-{tag}-*.scope)")
    if socket_root is not None and _endpoint_state(socket_root / "tmux", reasons, "private tmux"):
        labels = [_terminal_label(index["terminals"], identifier)
                  for identifier in sorted(index["terminals"])]
        for label in labels or ["private backend"]:
            if label not in terminals:
                terminals.append(label)
    previews = _previews(app, reasons)
    registry = index["workspaces"]
    _labels, workspaces = _session_labels(app, registry, _origin(registry), sorted(sessions))
    return {
        "sessions": sorted(sessions),
        "terminals": terminals,
        "previews": previews,
        "workspaces": workspaces,
        "operations": index["operations"],
        "unknown": bool(reasons),
        "evidence": reasons,
    }


def active(activity_result, include_previews=True):
    return bool(activity_result.get("sessions") or activity_result.get("terminals")
                or activity_result.get("operations")
                or activity_result.get("unknown")
                or (include_previews and activity_result.get("previews")))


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
    operations = activity_result.get("operations") or []
    if operations:
        labels = []
        for item in operations:
            if isinstance(item, dict):
                label = item.get("workspace") or "workspace"
                if item.get("operation"):
                    label += f" ({item['operation']})"
            else:
                label = str(item)
            labels.append(label)
        parts.append("operations: " + ", ".join(labels))
    unresolved = [name for name in activity_result.get("sessions") or [] if name not in known]
    if unresolved:
        parts.append("sessions: " + ", ".join(unresolved))
    if activity_result.get("terminals"):
        parts.append("terminals: " + ", ".join(activity_result["terminals"]))
    if activity_result.get("previews"):
        parts.append("previews: " + str(len(activity_result["previews"])))
    if activity_result.get("unknown"):
        evidence = [str(item) for item in activity_result.get("evidence") or []]
        parts.append("unverified process state"
                     + (": " + "; ".join(evidence) if evidence else ""))
    return "; ".join(parts)
