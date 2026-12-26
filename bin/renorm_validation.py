"""Host-local dependency validation and probe cache.

Installation identity is checked cheaply on every startup.  Behavioural probes
are cached per installation, provider and probe revision.  Effective feature
availability is published only after the captured configuration, environment
and targets are verified again.
"""

import ctypes
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

PROBE_REVISION = 4
PROBE_CACHE_VERSION = 3
MAX_PROBES = 256
ENV_KEYS = ("PATH", "LC_ALL", "LANG", "HOME", "TERM")
TRANSIENT_MARKERS = ("timed out", "timeout", "temporarily unavailable", "resource busy")

# Existing isolated checks which are cheap enough for a first startup.  Heavier
# acceptance probes stay in doctor --full.
BEHAVIORAL = {"lazygit", "nvim", "pandoc", "termpdf", "typst", "zellij"}



def cache_root(app):
    return app.STATE / "validation" / "probes"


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


def _file_identity(path):
    # Runtime transactions copy unchanged files, so inode/device identity is
    # intentionally excluded. Content is independently protected by signatures.
    try:
        target = path.stat()
    except OSError:
        return None
    value = {"size": target.st_size, "mtime_ns": target.st_mtime_ns,
             "mode": target.st_mode}
    if path.is_symlink():
        try:
            value["link"] = os.readlink(path)
        except OSError:
            value["link"] = None
    return value


def _library_state(deps):
    result = {}
    for name, library in sorted(getattr(deps, "libraries", {}).items()):
        path = Path(library)
        try:
            ctypes.CDLL(library)
            loadable = True
        except OSError:
            loadable = False
        result[name] = {"path": str(path), "loadable": loadable,
                        "identity": _file_identity(path) if path.is_absolute() else None}
    return result


@lru_cache(maxsize=64)
def _mason_pin(root, name):
    pins = {}
    for filename in ("mason.txt", "mason-optional.txt"):
        path = Path(root) / "deps" / filename
        try:
            for line in path.read_text().splitlines():
                if "@" in line:
                    key, version = line.rsplit("@", 1)
                    pins[key] = version
        except OSError:
            continue
    return pins.get(name)


def _release_pin(deps, name):
    release = deps.releases.get(name)
    return release.get("sha256") if release else None


def _companion_state(deps, name):
    """Cheap identities for relevant files shipped beside a Private release."""
    release = deps.releases.get(name)
    if not release:
        return {}
    root = deps.app.RUNTIME_DATA / "tools" / name
    result = {}
    for member in release.get("members", []):
        path = root / member
        if not path.is_file():
            continue
        result[member] = _file_identity(path)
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
    """Return the installation identity relevant to behavioral compatibility.

    Active selection, command wrappers and ownership evidence are deliberately
    excluded: they are runtime or provenance state, not candidate behavior.
    """
    path = Path(path)
    try:
        target = path.stat()
        link = path.lstat()
    except OSError:
        return None
    import renorm_deps
    try:
        content = renorm_deps.signature(path).get("digest")
    except (OSError, ValueError):
        content = None
    companion = None
    if name in getattr(deps, "mason", {}):
        version_tool = deps.mason[name].get("version_executable")
        if version_tool:
            companion = _file_identity(path.parent / version_tool)
    return {
        "path": str(path),
        "link": os.readlink(path) if path.is_symlink() else None,
        "link_mode": link.st_mode,
        "size": target.st_size,
        "mtime_ns": target.st_mtime_ns,
        "mode": target.st_mode,
        "content": content,
        "mason_companion": companion,
        "libraries": _library_state(deps),
        "receipt": _receipt_digest(deps, name),
        "mason_pin": _mason_pin(str(deps.app.ROOT), name),
        "release_pin": _release_pin(deps, name),
        "companions": _companion_state(deps, name),
    }


def _key(deps, name, identity_value, kind):
    value = {
        "revision": PROBE_REVISION,
        "name": name,
        "kind": kind,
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
        try:
            path.unlink(missing_ok=True)
        except OSError:
            continue


def load_record(app, key):
    record = _read_json(_record_path(app, key))
    if (not isinstance(record, dict) or record.get("version") != PROBE_CACHE_VERSION
            or record.get("revision") != PROBE_REVISION
            or not isinstance(record.get("identity"), dict)
            or not isinstance(record.get("env"), dict)
            or not isinstance(record.get("stable"), bool)):
        return None
    result = record.get("result")
    if (not isinstance(result, list) or len(result) != 2
            or not all(isinstance(item, str) for item in result)):
        return None
    return record


def _transient(error):
    text = (error or "").lower()
    return any(marker in text for marker in TRANSIENT_MARKERS)


def _private_integrity_check(deps, name, path):
    """Project the authoritative Private record health onto a runtime candidate."""
    if name not in deps.releases or not deps.private_release_candidate(name, path):
        return "", False
    error = deps.private_release_target_error(name, path)
    if error:
        return f"{error}; run renorm manage install", "unverifiable" in error
    import renorm_private
    try:
        state = renorm_private.health(deps.app, name)
    except renorm_private.FormatError as failure:
        return str(failure), True
    if state["status"] == renorm_private.HEALTHY:
        return "", False
    if state["status"] == renorm_private.PENDING:
        return "private release integrity could not be verified: " + state["detail"], True
    return "private release " + state["reason"] + ": " + state["detail"], False


def _run_probe(deps, name, path, kind, probe, *, recheck=False):
    before = identity(deps, name, path)
    if before is None:
        return {"ok": False, "version": "unavailable", "target": str(path),
                "error": "installation is missing", "cached": False}
    key = _key(deps, name, before, kind)
    record = None if recheck else load_record(deps.app, key)
    if record is not None and record.get("stable"):
        version, error = record["result"]
        return {"ok": not error, "version": version, "error": error,
                "target": str(path), "cached": True}
    version, error = "unavailable", ""
    stable = True
    for attempt in range(2):
        try:
            version, error = probe()
        except subprocess.TimeoutExpired as failure:
            version, error = "unavailable", str(failure)
            break
        except (OSError, RuntimeError, ValueError) as failure:
            version, error = "unavailable", str(failure)
        if not _transient(error) or attempt:
            break
    version = str(version or "unavailable")
    error = str(error or "")
    if _transient(error):
        stable = False
    after = identity(deps, name, path)
    if after != before:
        return {"ok": False, "version": version, "target": str(path),
                "error": "installation changed during validation", "cached": False}
    if not getattr(deps.app, "_renorm_ephemeral_probes", False):
        try:
            _atomic_write(_record_path(deps.app, key), {
                "version": PROBE_CACHE_VERSION,
                "revision": PROBE_REVISION,
                "name": name,
                "kind": kind,
                "identity": before,
                "env": _probe_env(deps),
                "checked": time.time(),
                "result": [version, error],
                "stable": stable,
            })
        except OSError:
            pass
        try:
            _prune(deps.app)
        except OSError:
            pass
    return {"ok": not error, "version": version, "error": error,
            "target": str(path), "cached": False}


def _behavioral_probe(deps, name, path):
    def run():
        version, error = deps.check(name, path)
        if not error and name in BEHAVIORAL:
            try:
                deps.verify(name, path)
            except (OSError, RuntimeError, ValueError) as failure:
                error = str(failure)
        return version, error
    return run


def _mason_private_candidate(deps, path):
    try:
        return Path(path).is_relative_to(deps.app.RUNTIME_DATA / "mason")
    except (OSError, RuntimeError):
        return False


def _candidate_kind(deps, name, path):
    if name in deps.mason:
        return "mason-private" if _mason_private_candidate(deps, path) else "mason-shared"
    return "compatibility"


def _missing(path, kind):
    return {"ok": False, "version": "unavailable", "target": str(path),
            "error": "installation is missing or not executable", "cached": False,
            "kind": kind, "unverified": False, "missing": True}


def _private_health_precheck(deps, name, path, kind):
    """Project record health before touching possibly uninspectable files."""
    import renorm_private
    if name in deps.releases and deps.private_release_candidate(name, path):
        error, unavailable = _private_integrity_check(deps, name, path)
        if not error:
            return None
        return {"ok": False, "version": "unavailable", "target": str(path),
                "error": error, "cached": False, "kind": kind,
                "unverified": unavailable, "invalid_private": not unavailable}
    if name in deps.mason and _mason_private_candidate(deps, path):
        state = renorm_private.health(deps.app, name)
        if state["status"] == renorm_private.HEALTHY:
            return None
        pending = state["status"] == renorm_private.PENDING
        return {"ok": False, "version": "unavailable", "target": str(path),
                "error": state["detail"], "cached": False, "kind": kind,
                "unverified": pending, "invalid_private": not pending}
    return None


def cached_candidate(deps, name, path):
    """Return reusable behavioral evidence for one candidate without probing."""
    path = Path(path)
    kind = _candidate_kind(deps, name, path)
    precheck = _private_health_precheck(deps, name, path, kind)
    if precheck is not None:
        return precheck
    if not path.is_file() or not os.access(path, os.X_OK):
        return _missing(path, kind)
    if name in deps.mason and _mason_private_candidate(deps, path):
        error = _mason_probe_target_error(deps, name, path) or _mason_receipt_error(deps, name)
        if error:
            return {"ok": False, "version": "unavailable", "target": str(path),
                    "error": error, "cached": False, "kind": kind,
                    "invalid_private": True, "unverified": False}
    before = identity(deps, name, path)
    if before is None:
        return None
    record = load_record(deps.app, _key(deps, name, before, kind))
    if record is None or not record.get("stable"):
        return None
    version, error = record["result"]
    return {"ok": not error, "version": version, "error": error,
            "cached": True, "checked": record.get("checked"), "kind": kind,
            "unverified": False}


def probe_candidate(deps, name, path, *, recheck=False):
    """Validate an explicit candidate without changing policy or selection."""
    path = Path(path)
    kind = _candidate_kind(deps, name, path)
    precheck = _private_health_precheck(deps, name, path, kind)
    if precheck is not None:
        return precheck
    if not path.is_file() or not os.access(path, os.X_OK):
        return _missing(path, kind)
    if name in deps.mason and _mason_private_candidate(deps, path):
        error = _mason_probe_target_error(deps, name, path) or _mason_receipt_error(deps, name)
        if error:
            return {"ok": False, "version": "unavailable", "target": str(path),
                    "error": error, "cached": False, "kind": kind,
                    "invalid_private": True, "unverified": False}
    if name in deps.mason:
        if _mason_private_candidate(deps, path):
            def run():
                version, ready = deps._mason_probe(name, path)
                return version, "" if ready else "Mason executable is not ready"
        else:
            def run():
                version, ready = deps.external_mason_probe(name, path)
                return version, "" if ready else "Shared Mason installation is incompatible"
    else:
        integrity, unavailable = _private_integrity_check(deps, name, path)
        if integrity:
            return {"ok": False, "version": "unavailable", "target": str(path),
                    "error": integrity, "cached": False, "kind": kind,
                    "unverified": unavailable, "invalid_private": True}
        run = _behavioral_probe(deps, name, path)
    return {**_run_probe(deps, name, path, kind, run, recheck=recheck), "kind": kind,
            "unverified": False}


def _mason_probe_target_error(deps, name, path):
    checker = getattr(deps, "mason_probe_target_error", None)
    if checker is not None:
        return checker(name, path)
    return deps.mason_target_error(name, path)


def _mason_receipt_error(deps, name):
    import renorm_private
    try:
        state = renorm_private.health(deps.app, name)
    except renorm_private.FormatError as failure:
        return str(failure)
    if state["status"] == renorm_private.HEALTHY:
        return ""
    reason = state["reason"]
    detail = state["detail"]
    if reason == "pin-mismatch":
        return "Mason package version does not match its pinned specification: " + detail
    if reason == "receipt-invalid":
        return "Mason receipt is invalid: " + detail
    if reason == "missing" or reason == "incomplete":
        return "Mason package content is missing or incomplete: " + detail
    if reason == "ownership-unknown":
        return "Mason package ownership is unverified: " + detail
    return "Mason package installation is not healthy: " + detail


def _feature_available(catalog, config, results, platform, identifier, features,
                       visiting):
    if identifier in features:
        return features[identifier]
    if identifier in visiting:
        return False
    feature = catalog.features.get(identifier)
    if not feature or not catalog.feature_applies(feature, platform):
        features[identifier] = False
        return False
    visiting.add(identifier)
    builtin = platform in feature.get("builtin", [])
    configured = (config.get("features") or {}).get(identifier, True)
    satisfied = configured is True and (
        builtin or all(results.get(tool, {}).get("ok")
                       for tool in feature.get("tools", [])))
    for required in feature.get("requires", []):
        satisfied = (satisfied
                     and (config.get("features") or {}).get(required, True) is True
                     and _feature_available(
                         catalog, config, results, platform, required,
                         features, visiting))
    visiting.discard(identifier)
    features[identifier] = bool(satisfied)
    return features[identifier]


def _component_available(catalog, config, results, identifier, role, components,
                         visiting):
    key = (identifier, role)
    if role in components.get(identifier, {}):
        return components[identifier][role]
    if key in visiting:
        return False
    visiting.add(key)
    values = (config.get("languages") or {}).get(identifier) or {}
    language = catalog.languages.get(identifier, {})
    satisfied = values.get(role, True) is True and all(
        results.get(tool, {}).get("ok")
        for tool in language.get("components", {}).get(role, []))
    for required in catalog.component_requires(identifier, role):
        satisfied = (satisfied
                     and values.get(required, True) is True
                     and _component_available(
                         catalog, config, results, identifier, required,
                         components, visiting))
    visiting.discard(key)
    components.setdefault(identifier, {})[role] = bool(satisfied)
    return components[identifier][role]


def check_mason_runtimes(catalog, results):
    """Apply the same prerequisite evidence to plans, removal previews and Manager."""
    for name, package in catalog.mason.items():
        if not results.get(name, {}).get("ok"):
            continue
        missing = [runtime for runtime in package.get("runtime", ())
                   if not results.get(runtime, {}).get("ok")]
        if missing:
            results[name].update(ok=False, error=(
                "Mason runtime prerequisite is unavailable: " + ", ".join(missing)))


def feature_status(catalog, config, results, platform):
    """Return (features, components, unavailable) from dependency evidence."""
    features = {}
    components = {}
    for identifier in catalog.features:
        _feature_available(catalog, config, results, platform, identifier,
                           features, set())
    for identifier, language in catalog.languages.items():
        components[identifier] = {}
        for role in language.get("components", {}):
            _component_available(catalog, config, results, identifier, role,
                                 components, set())
    unavailable = []
    for identifier, feature in catalog.features.items():
        if (catalog.feature_applies(feature, platform)
                and (config.get("features") or {}).get(identifier, True) is True
                and not features.get(identifier)):
            unavailable.append("feature." + identifier)
    for identifier, language in catalog.languages.items():
        values = (config.get("languages") or {}).get(identifier) or {}
        for role in language.get("components", {}):
            if values.get(role, True) is True and not components[identifier].get(role):
                unavailable.append(f"{identifier}.{role}")
    return features, components, unavailable
