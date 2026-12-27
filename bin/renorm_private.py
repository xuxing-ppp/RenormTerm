"""Authoritative Private installation records and derived health.

A record is the user's intent to keep one RenormTerm-managed Private
installation.  It stores the backend, installation location, owned files and
content/receipt proof.  Provider preference, Feature state, execution-plan
references and runtime health are deliberately absent from this format.

Health is a pure classification of the record, its files and the current
application specification.  Nothing here reads configuration or resolves a
Provider.
"""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

SCHEMA_VERSION = 5
RECORD_FILE = "private-installations.json"
BACKEND_RELEASE = "Official Release"
BACKEND_MASON = "Mason"
BACKENDS = (BACKEND_RELEASE, BACKEND_MASON)

NOT_INSTALLED = "not-installed"
RESIDUAL = "residual"
HEALTHY = "healthy"
BROKEN = "broken"
PENDING = "pending"


class FormatError(RuntimeError):
    """The record file is incompatible, corrupt or unsafe (read-only reject)."""


def record_path(app):
    return Path(app.STATE) / RECORD_FILE


def _incompatible(path, detail):
    return FormatError(
        f"Private installation records at {path} use an incompatible or invalid format: "
        f"{detail}. Preserve the file; historical metadata conversion is not supported.")


def digest_key(info):
    return ("private digest", info.st_dev, info.st_ino, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, info.st_mode)


def _sha256(path, observation=None):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        if observation is not None:
            before = digest_key(os.fstat(file.fileno()))
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
        if observation is not None and before == digest_key(os.fstat(file.fileno())):
            observation[before] = digest.hexdigest()
    return digest.hexdigest()


def _valid_relative(value):
    if not isinstance(value, str) or not value or value.startswith("/"):
        return False
    return all(part not in ("", ".", "..") for part in Path(value).parts) or value == "."


def _validate_content(files, path, name):
    if not isinstance(files, dict) or not files:
        raise _incompatible(path, f"{name} has no health content evidence")
    for relative, entry in files.items():
        if not _valid_relative(relative) or not isinstance(entry, dict):
            raise _incompatible(path, f"{name} contains an invalid file entry")
        kind = entry.get("kind")
        if kind not in ("file", "directory", "symlink"):
            raise _incompatible(path, f"{name} contains an unknown file kind")
        allowed = {"kind", "mode"}
        if kind == "file":
            allowed |= {"size", "sha256"}
            if (not isinstance(entry.get("size"), int) or entry["size"] < 0
                    or not isinstance(entry.get("sha256"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
                raise _incompatible(path, f"{name} contains invalid file content proof")
        elif kind == "symlink":
            allowed.add("link")
            if not isinstance(entry.get("link"), str) or not entry["link"]:
                raise _incompatible(path, f"{name} contains invalid link evidence")
        if type(entry.get("mode")) is not int or not 0 <= entry["mode"] <= 0o777:
            raise _incompatible(path, f"{name} contains invalid file mode")
        if set(entry) != allowed:
            raise _incompatible(path, f"{name} contains unexpected file fields")


def _validate_record(key, record, path):
    fields = {"dependency", "backend", "location", "version", "pin", "content", "receipt"}
    if not isinstance(record, dict) or set(record) != fields:
        raise _incompatible(path, f"{key} has an invalid record shape")
    if record["dependency"] != key or record["backend"] not in BACKENDS:
        raise _incompatible(path, f"{key} has an invalid dependency or backend")
    if not isinstance(record["location"], str) or not Path(record["location"]).is_absolute():
        raise _incompatible(path, f"{key} has an invalid installation location")
    if not isinstance(record["version"], str) or not record["version"]:
        raise _incompatible(path, f"{key} has an invalid version")
    if not isinstance(record["pin"], str) or not record["pin"]:
        raise _incompatible(path, f"{key} has an invalid pin")
    _validate_content(record["content"], path, key)
    receipt = record["receipt"]
    if record["backend"] == BACKEND_RELEASE:
        if receipt is not None:
            raise _incompatible(path, f"{key} must not carry a Mason receipt")
    else:
        if (not isinstance(receipt, dict)
                or set(receipt) != {"path", "source", "version", "sha256"}
                or receipt["path"] != "mason-receipt.json"
                or not isinstance(receipt["source"], str)
                or not isinstance(receipt["version"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", str(receipt["sha256"]))):
            raise _incompatible(path, f"{key} has invalid Mason receipt evidence")


def empty():
    return {"schema": SCHEMA_VERSION, "installations": {}}


def _safe_bytes(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if path.is_symlink() or not stat.S_ISREG(info.st_mode):
        raise FormatError(f"Unsafe Private installation records: {path}")
    if info.st_uid != os.getuid():
        raise FormatError(f"Private installation records have an unexpected owner: {path}")
    if info.st_mode & 0o022:
        raise FormatError(f"Private installation records are group or world writable: {path}")
    return path.read_bytes()


def load(app):
    """Load the current record format strictly; old formats are rejected."""
    path = record_path(app)
    data = _safe_bytes(path)
    if data is None:
        return empty()
    try:
        value = json.loads(data)
    except (UnicodeError, ValueError) as error:
        raise _incompatible(path, f"unreadable JSON: {error}") from error
    if not isinstance(value, dict):
        raise _incompatible(path, "root must be an object")
    if value.get("schema") != SCHEMA_VERSION:
        raise _incompatible(path, f"unsupported schema {value.get('schema')!r}")
    if set(value) != {"schema", "installations"}:
        raise _incompatible(path, "unexpected record fields")
    records = value["installations"]
    if not isinstance(records, dict):
        raise _incompatible(path, "installations must be an object")
    for key, record in records.items():
        _validate_record(key, record, path)
    return value


def serialize(value, path=None):
    _dump_check = json.loads(json.dumps(value))
    if set(_dump_check) != {"schema", "installations"} or _dump_check["schema"] != SCHEMA_VERSION:
        raise FormatError("Invalid Private installation records")
    for key, record in _dump_check["installations"].items():
        _validate_record(key, record, Path(path or RECORD_FILE))
    return json.dumps(_dump_check, indent=2, sort_keys=True) + "\n"


def save(app, value):
    """Atomically write current-format records; never converts old data."""
    path = record_path(app)
    data = serialize(value, path).encode()
    if path.exists():
        # Reject any existing incompatible, corrupt or unsafe file before
        # replacing it.  A valid current file is atomically superseded.
        load(app)
    elif path.is_symlink():
        raise FormatError(f"Unsafe Private installation records: {path}")
    state = Path(app.STATE)
    if state.is_symlink():
        raise RuntimeError(f"Unsafe state directory: {state}")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="wb", dir=state, prefix=".renorm-private-",
                                     delete=False) as staged:
        temporary = Path(staged.name)
        try:
            staged.write(data)
            os.fchmod(staged.fileno(), 0o600)
            staged.flush()
            os.fsync(staged.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    directory = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def snapshot(app):
    path = record_path(app)
    data = _safe_bytes(path)
    return data


def restore(app, data):
    path = record_path(app)
    if data is None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    # Restoring a snapshot is only valid for current-format data.
    try:
        value = json.loads(data)
    except (UnicodeError, ValueError) as error:
        raise FormatError(f"Invalid saved Private installation records: {error}") from error
    if not isinstance(value, dict) or value.get("schema") != SCHEMA_VERSION:
        raise FormatError("Cannot restore incompatible Private installation records")
    for key, record in (value.get("installations") or {}).items():
        _validate_record(key, record, path)
    with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, prefix=".renorm-private-",
                                     delete=False) as staged:
        temporary = Path(staged.name)
        try:
            staged.write(data)
            os.fchmod(staged.fileno(), 0o600)
            staged.flush()
            os.fsync(staged.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _pins(app):
    root = Path(app.ROOT)
    release = {}
    try:
        import renorm_platform
        target = renorm_platform.release_target()
        items = json.loads((root / "deps/tools.json").read_text()).get(target, [])
        release = {item["name"]: item for item in items if isinstance(item, dict) and "name" in item}
    except (OSError, ValueError, KeyError, RuntimeError):
        release = {}
    return release, mason_specs(root)


def mason_specs(root):
    root = Path(root)
    mason = {}
    for filename in ("deps/mason.txt", "deps/mason-optional.txt"):
        try:
            lines = (root / filename).read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            if "@" in line and not line.startswith("#"):
                name, version = line.split("@", 1)
                if name and version:
                    mason[name] = version
    return mason


def mason_targets(app, names=None, *, records=None):
    """Resolve latest only on first installation. Repairs reuse the recorded pin."""
    specs = mason_specs(app.ROOT)
    records = (records or load(app))["installations"]
    if names is None:
        names = [key for key, value in records.items()
                 if value["backend"] == BACKEND_MASON and key in specs]
    targets = {}
    for name in names:
        version = specs.get(name)
        if not version:
            raise RuntimeError(f"No Mason specification for {name}")
        record = records.get(name)
        if version == "latest" and record and record["backend"] == BACKEND_MASON:
            version = record["pin"]
        targets[name] = version
    return targets


def current_pin(app, name, backend):
    release, mason = _pins(app)
    if backend == BACKEND_RELEASE:
        item = release.get(name)
        return item.get("sha256") if item else None
    return mason.get(name)


def expected_location(app, name, backend):
    runtime = Path(app.RUNTIME_DATA)
    if backend == BACKEND_RELEASE:
        return runtime / "tools" / name
    return runtime / "mason/packages" / name


def _entry_for(path):
    info = path.lstat()
    mode = stat.S_IMODE(info.st_mode)
    if stat.S_ISLNK(info.st_mode):
        return {"kind": "symlink", "mode": mode, "link": os.readlink(path)}
    if stat.S_ISDIR(info.st_mode):
        return {"kind": "directory", "mode": mode}
    if stat.S_ISREG(info.st_mode):
        return {"kind": "file", "mode": mode, "size": info.st_size, "sha256": _sha256(path)}
    raise RuntimeError(f"Unsupported managed file type: {path}")


def _capture_files(root):
    root = Path(root)
    if root.is_symlink():
        raise RuntimeError(f"Unsafe Private installation root: {root}")
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise RuntimeError(f"Private installation root is not a directory: {root}")
    files = {".": _entry_for(root)}
    pending = [root]
    while pending:
        directory = pending.pop()
        for child in sorted(directory.iterdir(), key=lambda item: item.name):
            relative = child.relative_to(root).as_posix()
            entry = _entry_for(child)
            files[relative] = entry
            if entry["kind"] == "directory":
                pending.append(child)
    return files


def capture(app, name, backend, source, *, version, location=None):
    """Build one record from installed files; ``source`` may be a staging dir."""
    if backend not in BACKENDS:
        raise ValueError(f"Unsupported Private backend: {backend}")
    source = Path(source)
    location = Path(location) if location is not None else expected_location(app, name, backend)
    pin = current_pin(app, name, backend)
    if not pin:
        raise RuntimeError(f"{name}: current Private specification has no pin for {backend}")
    files = _capture_files(source)
    receipt = None
    if backend == BACKEND_MASON:
        receipt_path = "mason-receipt.json"
        try:
            data = json.loads((source / receipt_path).read_text())
        except (OSError, ValueError) as error:
            raise RuntimeError(f"{name}: Mason receipt is missing or unreadable") from error
        source_info = data.get("source")
        identifier = source_info.get("id") if isinstance(source_info, dict) else None
        source_version = (identifier.rsplit("@", 1)[1]
                          if isinstance(identifier, str) and "@" in identifier else None)
        if pin == "latest":
            if not source_version or source_version in ("latest", "unknown") or source_version != version:
                raise RuntimeError(f"{name}: expected a concrete Mason version matching the receipt")
            pin = source_version
        if not source_version:
            raise RuntimeError(f"{name}: Mason receipt has no source version")
        receipt = {"path": receipt_path, "source": str(identifier),
                   "version": source_version,
                   "sha256": files[receipt_path].get("sha256")}
        if receipt["sha256"] is None:
            raise RuntimeError(f"{name}: Mason receipt must be a regular file")
    return {
        "dependency": name,
        "backend": backend,
        "location": str(location),
        "version": str(version or "unknown"),
        "pin": pin,
        "content": files,
        "receipt": receipt,
    }


def _pending(name, detail, record=None):
    return {"name": name, "status": PENDING, "reason": "uninspectable",
            "detail": detail, "installed": bool(record), "backend": (record or {}).get("backend"),
            "location": (record or {}).get("location"), "version": (record or {}).get("version")}


def _broken(name, reason, detail, record):
    return {"name": name, "status": BROKEN, "reason": reason, "detail": detail,
            "installed": bool(record), "backend": record.get("backend"),
            "location": record.get("location"), "version": record.get("version")}


def _walk_actual(root, observation):
    """Return (actual entries, error). Permission/IO errors are pending."""
    actual = {}
    try:
        info = root.lstat()
    except FileNotFoundError:
        return None, "missing"
    except OSError as error:
        return None, ("pending", f"cannot inspect installation root: {error}")
    mode = stat.S_IMODE(info.st_mode)
    if stat.S_ISLNK(info.st_mode):
        return None, "unsafe-path"
    if not stat.S_ISDIR(info.st_mode):
        return None, "invalid-root"
    actual["."] = {"kind": "directory", "mode": mode}
    pending = [(root, "")]
    try:
        while pending:
            directory, prefix = pending.pop()
            with os.scandir(directory) as entries:
                for child in entries:
                    relative = prefix + child.name
                    info = child.stat(follow_symlinks=False)
                    child_mode = stat.S_IMODE(info.st_mode)
                    if stat.S_ISLNK(info.st_mode):
                        actual[relative] = {"kind": "symlink", "mode": child_mode,
                                            "link": os.readlink(child)}
                    elif stat.S_ISDIR(info.st_mode):
                        actual[relative] = {"kind": "directory", "mode": child_mode}
                        pending.append((child.path, relative + "/"))
                    elif stat.S_ISREG(info.st_mode):
                        actual[relative] = {"kind": "file", "mode": child_mode,
                                            "size": info.st_size,
                                            "sha256": _sha256(child, observation if child_mode & 0o111 else None)}
                    else:
                        actual[relative] = {"kind": "other", "mode": child_mode}
    except FileNotFoundError:
        return None, "missing"
    except PermissionError as error:
        return None, ("pending", f"cannot inspect installation files: {error}")
    except OSError as error:
        return None, ("pending", f"cannot inspect installation files: {error}")
    return actual, None


def _classify_without_record(app, name):
    locations = []
    release, mason = _pins(app)
    if name in release:
        locations.append((BACKEND_RELEASE, expected_location(app, name, BACKEND_RELEASE)))
    if name in mason:
        locations.append((BACKEND_MASON, expected_location(app, name, BACKEND_MASON)))
    for backend, location in locations:
        try:
            if not os.path.lexists(location):
                continue
            unsafe = location.is_symlink() or not location.is_dir()
            reason = "unsafe-path" if unsafe else "unrecorded-directory"
            detail = (f"dedicated Private installation path is unsafe: {location}"
                      if unsafe else
                      f"unrecorded Private installation directory: {location}")
            return {"name": name, "status": RESIDUAL, "reason": reason,
                    "detail": detail, "installed": False, "backend": backend,
                    "location": str(location), "version": None}
        except OSError as error:
            return {"name": name, "status": PENDING, "reason": "uninspectable",
                    "detail": f"cannot inspect {location}: {error}", "installed": False,
                    "backend": backend, "location": str(location), "version": None}
    return {"name": name, "status": NOT_INSTALLED, "reason": "no-record",
            "detail": "no Private record and no dedicated installation directory",
            "installed": False, "backend": None, "location": None, "version": None}


def classify(app, name, records=None, observation=None):
    """Classify health from the record, content digests and current spec.

    Ownership is the dedicated installation directory boundary. Content
    digests are health evidence only and never gate overwrite or deletion.
    """
    if records is None:
        records = load(app)
    record = records["installations"].get(name)
    if record is None:
        return _classify_without_record(app, name)
    backend = record["backend"]
    location = Path(record["location"])
    if location != expected_location(app, name, backend):
        return _broken(name, "unsafe-path",
                       f"record location is outside the dedicated Private location: {location}",
                       record)
    if location.is_symlink():
        return _broken(name, "unsafe-path",
                       f"dedicated Private installation directory is a symlink: {location}",
                       record)
    actual, error = _walk_actual(location, observation)
    if error is not None:
        if isinstance(error, tuple) and error[0] == "pending":
            return _pending(name, error[1], record)
        reason = "unsafe-path" if error in ("unsafe-path", "invalid-root") else "missing"
        return _broken(name, reason, f"{reason.replace('-', ' ')}: {location}", record)
    expected = record["content"]
    for relative, entry in expected.items():
        receipt_file = backend == BACKEND_MASON and relative == "mason-receipt.json"
        if relative not in actual:
            if receipt_file:
                return _broken(name, "receipt-invalid",
                               "Mason receipt is missing", record)
            return _broken(name, "missing" if relative == "." else "incomplete",
                           f"recorded content is missing: {relative}", record)
        observed = actual[relative]
        if observed["kind"] != entry["kind"]:
            return _broken(name, "unsafe-path" if observed["kind"] == "symlink" else "corrupt",
                           f"installation entry changed type: {relative}", record)
        if entry["kind"] == "symlink":
            if observed.get("link") != entry.get("link"):
                return _broken(name, "receipt-invalid" if receipt_file else "corrupt",
                               f"installation symlink target changed: {relative}", record)
        elif entry["kind"] == "file":
            if (observed.get("size") != entry.get("size")
                    or observed.get("sha256") != entry.get("sha256")):
                return _broken(name, "receipt-invalid" if receipt_file else "corrupt",
                               f"installation content changed: {relative}", record)
        if observed.get("mode") != entry.get("mode"):
            return _broken(name, "receipt-invalid" if receipt_file else "corrupt",
                           f"installation entry mode changed: {relative}", record)
    extra = sorted(set(actual) - set(expected))
    if extra:
        return _broken(name, "corrupt",
                       "unexpected content in dedicated installation directory: "
                       + ", ".join(extra), record)
    pin = current_pin(app, name, backend)
    if backend == BACKEND_MASON and pin == "latest":
        pin = record["version"] if record["version"] not in ("latest", "unknown") else None
    if pin is None or record["pin"] != pin:
        return _broken(name, "pin-mismatch",
                       f"recorded pin {record['pin']!r} does not match current pin {pin!r}", record)
    if backend == BACKEND_MASON:
        receipt = record.get("receipt") or {}
        try:
            data = json.loads((location / "mason-receipt.json").read_text())
        except (OSError, ValueError):
            return _broken(name, "receipt-invalid", "Mason receipt is unreadable", record)
        source = data.get("source")
        identifier = source.get("id") if isinstance(source, dict) else None
        version = (identifier.rsplit("@", 1)[1]
                   if isinstance(identifier, str) and "@" in identifier else None)
        if (not isinstance(identifier, str) or version != receipt.get("version")
                or identifier != receipt.get("source")
                or version != pin or record["pin"] != pin):
            return _broken(name, "receipt-invalid",
                           "Mason receipt source or version does not match record/spec", record)
        if record["content"].get("mason-receipt.json", {}).get("sha256") != receipt.get("sha256"):
            return _broken(name, "receipt-invalid", "Mason receipt digest mismatch", record)
    return {"name": name, "status": HEALTHY, "reason": "valid",
            "detail": f"{backend} installation content matches record and current specification",
            "installed": True, "backend": backend, "location": str(location),
            "version": record["version"]}


def health(app, name, records=None, observation=None):
    try:
        return classify(app, name, records, observation)
    except FormatError:
        raise
    except PermissionError as error:
        record = (records or {}).get("installations", {}).get(name)
        return _pending(name, f"cannot inspect Private installation: {error}", record)
    except OSError as error:
        record = (records or {}).get("installations", {}).get(name)
        return _pending(name, f"cannot inspect Private installation: {error}", record)


def has_record(app, name, backend=None, records=None):
    records = records or load(app)
    record = records["installations"].get(name)
    return bool(record and (backend is None or record["backend"] == backend))


def record(app, name, records=None):
    records = records or load(app)
    return records["installations"].get(name)


def set_record(records, name, value):
    updated = json.loads(json.dumps(records))
    updated["installations"][name] = value
    return updated


def drop_record(records, name):
    if name not in records["installations"]:
        return records
    updated = json.loads(json.dumps(records))
    updated["installations"].pop(name, None)
    return updated


def records_with_changes(app, current, stage, installs=(), removed=()):
    """Capture changed installations from a staged runtime.

    ``installs`` is a mapping ``name -> (backend, version)``.  Other records
    are retained unchanged; their content proof survives runtime copies
    because it is content based rather than inode based.
    """
    updated = json.loads(json.dumps(current))
    for name in sorted(set(removed)):
        updated = drop_record(updated, name)
    for name in sorted(installs):
        backend, version = installs[name]
        root = Path(stage) / ("tools" if backend == BACKEND_RELEASE else "mason/packages") / name
        value = capture(app, name, backend, root, version=version)
        updated = set_record(updated, name, value)
    serialize(updated)
    return updated
