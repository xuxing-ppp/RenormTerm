"""Host-local dependency validation and probe cache.

Only cheap identity checks are repeated on every startup.  Behavioural probes
are cached per installation and probe revision, and reused until the identity
of the executable, its relevant environment, companion libraries or Mason
receipt changes.
"""

import ctypes
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

PROBE_REVISION = 1
STATUS_VERSION = 1
MAX_PROBES = 256
ENV_KEYS = ("PATH", "LC_ALL", "LANG", "HOME", "TERM")
TRANSIENT_MARKERS = ("timed out", "timeout", "temporarily unavailable", "resource busy")


def cache_root(app):
    return app.STATE / "validation" / "probes"


def status_path(app):
    return app.STATE / "validation.json"


def _read_json(path):
    try:
        if path.is_symlink():
            return None
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _atomic_write(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = json.dumps(value, sort_keys=True, indent=2) + "\n"
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".probe-",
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


def _probe_env(deps):
    source = getattr(deps, "env", os.environ)
    return {key: source.get(key) for key in ENV_KEYS if key in source}


def _env_digest(deps):
    env = _probe_env(deps)
    return hashlib.sha256(json.dumps(env, sort_keys=True).encode()).hexdigest()


def _library_state(deps):
    result = {}
    for name, library in sorted(getattr(deps, "libraries", {}).items()):
        try:
            ctypes.CDLL(library)
            result[name] = True
        except OSError:
            result[name] = False
    return result


def _receipt_digest(deps, name):
    if name not in getattr(deps, "mason", {}):
        return None
    path = deps.app.RUNTIME_DATA / "mason/packages" / name / "mason-receipt.json"
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def identity(deps, name, path):
    """Return cheap installation identity used to invalidate cached probes."""
    path = Path(path)
    try:
        target = path.stat()
        link = path.lstat()
    except OSError:
        return None
    return {
        "path": str(path),
        "link": os.readlink(path) if path.is_symlink() else None,
        "link_dev": link.st_dev,
        "link_ino": link.st_ino,
        "link_mode": link.st_mode,
        "dev": target.st_dev,
        "ino": target.st_ino,
        "size": target.st_size,
        "mtime_ns": target.st_mtime_ns,
        "mode": target.st_mode,
        "libraries": _library_state(deps),
        "receipt": _receipt_digest(deps, name),
    }


def _key(deps, name, identity_value):
    value = {
        "revision": PROBE_REVISION,
        "name": name,
        "identity": identity_value,
        "env": _probe_env(deps),
    }
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _record_path(app, key):
    return cache_root(app) / (key + ".json")


def _prune(app):
    try:
        entries = sorted(cache_root(app).glob("*.json"),
                         key=lambda path: path.lstat().st_mtime_ns)
    except OSError:
        return
    for path in entries[:-MAX_PROBES]:
        path.unlink(missing_ok=True)


def load_record(app, key):
    record = _read_json(_record_path(app, key))
    if (not isinstance(record, dict) or record.get("version") != STATUS_VERSION
            or record.get("revision") != PROBE_REVISION):
        return None
    return record


def _transient(error):
    text = (error or "").lower()
    return any(marker in text for marker in TRANSIENT_MARKERS)


def probe_tool(deps, name, path, *, recheck=False):
    """Return {ok, version, error, target, cached} for one installation."""
    before = identity(deps, name, path)
    if before is None:
        return {"ok": False, "version": "unavailable", "target": str(path),
                "error": "installation is missing", "cached": False}
    key = _key(deps, name, before)
    record = None if recheck else load_record(deps.app, key)
    if record is not None and record.get("stable"):
        version, error = record.get("result", ["unavailable", ""])
        return {"ok": not error, "version": version, "error": error,
                "target": str(path), "cached": True}
    version, error = "unavailable", ""
    stable = True
    for attempt in range(2):
        version, error = deps.check(name, path)
        if not _transient(error) or attempt:
            break
    if _transient(error):
        stable = False
    after = identity(deps, name, path)
    if after != before:
        return {"ok": False, "version": version, "target": str(path),
                "error": "installation changed during validation", "cached": False}
    _atomic_write(_record_path(deps.app, key), {
        "version": STATUS_VERSION,
        "revision": PROBE_REVISION,
        "name": name,
        "identity": before,
        "env": _probe_env(deps),
        "checked": time.time(),
        "result": [version, error],
        "stable": stable,
    })
    _prune(deps.app)
    return {"ok": not error, "version": version, "error": error,
            "target": str(path), "cached": False}


def feature_status(catalog, config, results, platform):
    """Return (features, components, unavailable) from tool results."""
    features = {}
    for identifier, feature in catalog.features.items():
        applies = catalog.feature_applies(feature, platform)
        builtin = platform in feature.get("builtin", [])
        tools = feature.get("tools", [])
        satisfied = builtin or all(results.get(tool, {}).get("ok") for tool in tools)
        features[identifier] = bool(applies and satisfied)
    components = {}
    unavailable = []
    for identifier, language in catalog.languages.items():
        values = (config.get("languages") or {}).get(identifier) or {}
        components[identifier] = {}
        for role, tools in language.get("components", {}).items():
            satisfied = all(results.get(tool, {}).get("ok") for tool in tools)
            for required in catalog.component_requires(identifier, role):
                satisfied = satisfied and components[identifier].get(required, True)
            components[identifier][role] = bool(satisfied)
            if values.get(role) is True and not satisfied:
                unavailable.append(f"{identifier}.{role}")
    return features, components, unavailable


def load_status(app):
    value = _read_json(status_path(app))
    if (not isinstance(value, dict) or value.get("version") != STATUS_VERSION
            or not isinstance(value.get("features"), dict)
            or not isinstance(value.get("components"), dict)):
        return None
    if isinstance(value.get("config"), str):
        try:
            data = (app.CONFIG / "config.json").read_bytes().rstrip(b"\n")
        except (OSError, AttributeError):
            return None
        if hashlib.sha256(data).hexdigest() != value["config"]:
            return None
    return value


def write_status(app, value):
    _atomic_write(status_path(app), value)


def _config_digest(app, config):
    import renorm_config
    try:
        data = renorm_config.snapshot(app)
    except (OSError, RuntimeError, ValueError, AttributeError):
        data = None
    if data is None:
        data = json.dumps(config, sort_keys=True).encode()
    return hashlib.sha256(data.rstrip(b"\n")).hexdigest()


def validate_startup(app, config=None, *, recheck=False, platform=None, names=None):
    """Validate the dependencies needed by the current workspace startup."""
    import renorm_config
    import renorm_deps

    catalog = renorm_config.Catalog(app.ROOT)
    platform = platform or ("darwin" if app.host.DARWIN else "linux")
    if config is None:
        config = renorm_config.load(app, catalog)
    if config is None:
        # Missing configuration keeps the historical core set.
        config = catalog.default_config()
    deps = renorm_deps.Dependencies(app)
    required = catalog.required_tools(config, platform)
    required = {name for name in required if name in deps.names}
    if names is not None:
        required &= set(names)
    results = {}
    targets = {}
    for name in sorted(required):
        try:
            targets[name] = deps.resolve_target(name, config)
        except (OSError, RuntimeError) as error:
            results[name] = {"ok": False, "version": "unavailable", "target": None,
                             "error": str(error), "cached": False}
    if targets:
        names = list(targets)
        workers = min(4, len(names))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            values = pool.map(
                lambda name: probe_tool(deps, name, targets[name], recheck=recheck),
                names)
            results.update(zip(names, values))
    core = set(catalog.core) & set(required)
    core_errors = [f"{name}: {results[name]['error']}" for name in sorted(core)
                   if not results[name]["ok"]]
    features, components, unavailable = feature_status(catalog, config, results, platform)
    value = {
        "version": STATUS_VERSION,
        "revision": PROBE_REVISION,
        "generated": time.time(),
        "config": _config_digest(app, config),
        "platform": platform,
        "status": "error" if core_errors else "ok",
        "core_errors": core_errors,
        "unavailable": unavailable,
        "features": features,
        "components": components,
        "tools": results,
    }
    write_status(app, value)
    if core_errors:
        raise RuntimeError("Required RenormTerm dependencies are unavailable: "
                           + "; ".join(core_errors)
                           + ". Run renorm manage doctor for details.")
    return value
