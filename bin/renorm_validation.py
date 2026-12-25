"""Host-local dependency validation and probe cache.

Installation identity is checked cheaply on every startup.  Behavioural probes
are cached per installation, provider and probe revision.  Effective feature
availability is published only after the captured configuration, environment
and targets are verified again.
"""

import ctypes
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

PROBE_REVISION = 4
STATUS_VERSION = 3
MAX_PROBES = 256
ENV_KEYS = ("PATH", "LC_ALL", "LANG", "HOME", "TERM")
TRANSIENT_MARKERS = ("timed out", "timeout", "temporarily unavailable", "resource busy")

# Existing isolated checks which are cheap enough for a first startup.  Heavier
# acceptance probes stay in doctor --full.
BEHAVIORAL = {"lazygit", "nvim", "pandoc", "termpdf", "typst", "zellij"}

# Install/build prerequisites are catalogued separately from runtime core
# dependencies.  Git remains a runtime dependency for file and editor
# operations.
EDITOR_CORE = {"nvim", "git", "rg", "fd"}
RUNTIME_COMMANDS = {"workspace", "editor", "browse"}


def cache_root(app):
    return app.STATE / "validation" / "probes"


def status_path(app, context):
    if not isinstance(context, str) or not context:
        return None
    return app.STATE / "validation" / (context + ".json")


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
    if (not isinstance(record, dict) or record.get("version") != STATUS_VERSION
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


def _private_integrity(deps, name, path):
    return _private_integrity_check(deps, name, path)[0]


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
                "version": STATUS_VERSION,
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


def execution_target_error(deps, name, target, *, require_established=True):
    """Check that the applied wrapper executes the validated target."""
    import renorm_deps
    commands = deps.app.RUNTIME_DATA / "commands"
    try:
        if commands.is_symlink():
            return "command wrapper directory is unsafe"
        if not commands.is_dir():
            return ("activation is pending; apply the reviewed installation in Manager"
                    if require_established else "")
        script = commands / name
        if not os.path.lexists(script):
            return ("activation is pending; apply the reviewed installation in Manager"
                    if require_established else "")
        if script.is_symlink() or not script.is_file():
            return "command wrapper is unsafe or unverifiable"
        parsed = renorm_deps.command_target(deps.app.RUNTIME_DATA, name)
        if parsed is None:
            return "command wrapper is unverifiable; apply the reviewed installation in Manager"
        try:
            text = script.read_text()
        except (OSError, UnicodeError):
            return "command wrapper is unverifiable; apply the reviewed installation in Manager"
        candidates = [str(parsed)]
        try:
            if parsed.is_relative_to(deps.app.RUNTIME_DATA):
                candidates.append(str(parsed.relative_to(deps.app.RUNTIME_DATA)))
        except (OSError, ValueError):
            pass
        if not any(text == renorm_deps.command_script(name, value)
                   for value in candidates):
            return "command wrapper is unverifiable; apply the reviewed installation in Manager"
        try:
            same = parsed.resolve() == Path(target).resolve()
        except OSError:
            same = False
        if not same:
            return ("activation is pending for the configured provider; "
                    "apply the reviewed installation in Manager")
        return ""
    except OSError as error:
        return f"execution binding could not be verified: {error}"


def binding_state(deps, name, target, *, aliases=None, primary=True):
    """Return (ok, applied_path, error) for the applied execution binding.

    Compatibility is already established by the resolver.  This function only
    reports whether the recorded selection and wrappers execute that target.
    Logical Mason names use their executable aliases as the binding.
    """
    if target is None:
        return False, None, ""
    recorded = (deps.saved().get("selected") or {}).get(name)
    if not isinstance(recorded, str):
        return False, None, "activation is pending; apply the reviewed installation in Manager"
    path = Path(recorded)
    if not path.is_absolute():
        path = deps.app.RUNTIME_DATA / path
    try:
        same = path.resolve() == Path(target).resolve()
    except OSError:
        same = False
    if not same:
        return (False, str(path),
                "activation is pending for the configured provider; "
                "apply the reviewed installation in Manager")
    if not path.is_file() or not os.access(path, os.X_OK):
        return (False, str(path),
                "the applied executable is unavailable; apply the reviewed installation in Manager")
    if primary:
        error = execution_target_error(deps, name, target)
        if error:
            return False, str(path), error
    for alias, alias_target in (aliases or {}).items():
        alias_path = Path(alias_target)
        if not alias_path.is_absolute():
            alias_path = deps.app.RUNTIME_DATA / alias_path
        error = execution_target_error(deps, alias, alias_path)
        if error:
            return False, str(path), f"{alias}: {error}"
    return True, str(path), ""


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


def load_status(app, *, context=None, deps=None):
    if not isinstance(context, str) or not context:
        return None
    value = _read_json(status_path(app, context))
    required = {"version", "config", "context", "environment", "platform",
                "targets", "status", "features", "components", "tools",
                "activation", "approved", "reasons"}
    if (not isinstance(value, dict) or not required <= set(value)
            or value.get("version") != STATUS_VERSION
            or not isinstance(value.get("config"), str)
            or not isinstance(value.get("context"), str)
            or not isinstance(value.get("environment"), dict)
            or not isinstance(value.get("targets"), dict)
            or not isinstance(value.get("approved"), dict)
            or not isinstance(value.get("reasons"), dict)
            or not isinstance(value.get("features"), dict)
            or not isinstance(value.get("components"), dict)
            or not isinstance(value.get("tools"), dict)
            or not isinstance(value.get("activation"), dict)):
        return None
    if value["context"] != context:
        return None
    if deps is not None and value["environment"] != _probe_env(deps):
        return None
    return value


def write_status(app, value):
    context = value.get("context") if isinstance(value, dict) else None
    path = status_path(app, context)
    if path is None:
        raise OSError("validation status has no context")
    _atomic_write(path, value)


def _config_digest(app, config):
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def _activation(catalog, config):
    return {
        "features": {identifier: bool((config.get("features") or {}).get(identifier, True))
                     for identifier in catalog.features},
        "components": {
            identifier: {role: bool(((config.get("languages") or {}).get(identifier) or {})
                                    .get(role, True))
                         for role in language.get("components", {})}
            for identifier, language in catalog.languages.items()
        },
        "providers": dict((config.get("dependencies") or {}).get("providers") or {}),
    }


def _context(config_digest, platform, environment, targets, command=None, approved=None):
    value = {"config": config_digest, "platform": platform,
             "command": command, "environment": environment,
             "targets": dict(sorted(targets.items())),
             "execution": dict(sorted((approved or {}).items()))}
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def runtime_core(catalog, command):
    core = set(catalog.core)
    if command in ("editor", "browse"):
        core &= EDITOR_CORE
    return core


def command_tools(catalog, config, platform, command):
    required = catalog.runtime_tools(config, platform)
    if command in RUNTIME_COMMANDS:
        required = (required - set(catalog.core)) | runtime_core(catalog, command)
    return required


def _serialized_alternative(value):
    if not value:
        return None
    return {key: str(item) if isinstance(item, Path) else item
            for key, item in value.items()}


def _unavailable(app, decision):
    base = decision.get("result") or {}
    return {
        "ok": False,
        "version": base.get("version", "unavailable"),
        "target": None,
        "provider": decision["provider"],
        "status": decision["status"],
        "error": decision["error"],
        "alternative": _serialized_alternative(decision.get("alternative")),
        "cached": bool(base.get("cached")),
        "unverified": bool(base.get("unverified")),
        "invalid_private": bool(base.get("invalid_private")),
    }


def _bound_result(app, decision, *, require_binding, aliases=None, deps=None):
    """Check the applied binding for a resolver decision without re-probing."""
    target = decision["target"]
    ok, applied, error = binding_state(
        deps, decision["name"], target, aliases=aliases, primary=aliases is None)
    usable = ok or not require_binding
    base = decision.get("result") or {}
    return {
        "ok": bool(usable and decision["status"] == "compatible"),
        "version": base.get("version", "unavailable"),
        "target": str(target),
        "provider": decision["provider"],
        "status": ("available" if ok else
                   ("activation" if require_binding else decision["status"])),
        "error": "" if ok or not require_binding else error,
        "binding": applied,
        "binding_ok": ok,
        "binding_error": error,
        "alternative": _serialized_alternative(decision.get("alternative")),
        "cached": bool(base.get("cached")),
    }


def evaluate(app, config, *, command=None, recheck=False,
             platform=None, names=None, require_binding=True, deps=None):
    """Evaluate one configuration through the authoritative resolver."""
    import renorm_config
    import renorm_deps

    catalog = renorm_config.Catalog(app.ROOT)
    platform = platform or ("darwin" if app.host.DARWIN else "linux")
    deps = deps or renorm_deps.Dependencies(app)
    required = command_tools(catalog, config, platform, command)
    ordinary = {name for name in required if name in deps.names}
    mason_names = {name for name in required if name in deps.mason}
    ordinary |= {runtime for name in mason_names
                 for runtime in deps.mason[name].get("runtime", ())
                 if runtime in deps.names}
    if names is not None:
        ordinary &= set(names)
        mason_names &= set(names)
        ordinary |= {runtime for name in mason_names
                     for runtime in deps.mason[name].get("runtime", ())
                     if runtime in deps.names}
    config_digest = _config_digest(app, config)
    environment = _probe_env(deps)
    results, targets, approved, reasons = {}, {}, {}, {}

    for name in sorted(ordinary):
        decision = deps.resolve(name, config, recheck=recheck)
        if decision["status"] != "compatible":
            results[name] = _unavailable(app, decision)
            reasons[name] = decision["error"]
            continue
        result = _bound_result(app, decision, require_binding=require_binding, deps=deps)
        results[name] = result
        targets[name] = str(decision["target"])
        if result["binding_ok"]:
            approved[name] = str(decision["target"])
        elif not result["ok"]:
            reasons[name] = result["error"]

    for name in sorted(mason_names):
        decision = deps.resolve(name, config, recheck=recheck)
        if decision["status"] != "compatible":
            results[name] = _unavailable(app, decision)
            reasons[name] = decision["error"]
            continue
        target = decision["target"]
        aliases = renorm_deps.mason_wrapper_aliases(
            deps, {name: deps.encode(target)}, deps.app.RUNTIME_DATA)
        result = _bound_result(app, decision, require_binding=require_binding,
                               aliases=aliases, deps=deps)
        results[name] = result
        targets[name] = str(target)
        if result["binding_ok"]:
            approved[name] = str(target)
        elif not result["ok"]:
            reasons[name] = result["error"]

    for name in sorted(mason_names):
        result = results.get(name) or {}
        if not result.get("ok"):
            continue
        missing = [item for item in deps.mason[name].get("runtime", ())
                   if not (results.get(item) or {}).get("ok")]
        if missing:
            error = "Mason runtime prerequisite is unavailable: " + ", ".join(missing)
            results[name] = dict(result, ok=False, status="incompatible", error=error)
            reasons[name] = error
            approved.pop(name, None)

    if _probe_env(deps) != environment:
        raise RuntimeError("Environment changed during validation; retry")
    expected = {name: target for name, target in targets.items()}
    expected.update({name: target for name, target in approved.items()})
    for name, target in sorted(expected.items()):
        try:
            current = deps.resolve(name, config, recheck=False)
        except (OSError, RuntimeError):
            raise RuntimeError("Dependency targets changed during validation; retry")
        if current["target"] is None or str(current["target"]) != target:
            raise RuntimeError("Dependency targets changed during validation; retry")
        if name not in approved:
            continue
        ok, _path, _error = binding_state(
            deps, name, current["target"],
            aliases=(renorm_deps.mason_wrapper_aliases(
                deps, {name: deps.encode(current["target"])}, deps.app.RUNTIME_DATA)
                if name in deps.mason else None),
            primary=name not in deps.mason)
        if not ok:
            raise RuntimeError("Execution binding changed during validation; retry")

    core = runtime_core(catalog, command) & set(results)
    core_errors = [f"{name}: {results[name]['error']}" for name in sorted(core)
                   if not results[name]["ok"]]
    features, components, unavailable = feature_status(catalog, config, results, platform)
    context = _context(config_digest, platform, environment, targets, command, approved)
    return {
        "version": STATUS_VERSION,
        "revision": PROBE_REVISION,
        "generated": time.time(),
        "config": config_digest,
        "context": context,
        "environment": environment,
        "targets": targets,
        "approved": approved,
        "reasons": reasons,
        "platform": platform,
        "command": command,
        "status": "error" if core_errors else "ok",
        "core_errors": core_errors,
        "unavailable": unavailable,
        "features": features,
        "components": components,
        "tools": results,
        "activation": _activation(catalog, config),
    }


def validate_startup(app, config=None, *, command=None, recheck=False,
                     platform=None, names=None, require_binding=True):
    """Validate the dependencies needed by the current execution path."""
    import renorm_config
    import renorm_deps

    renorm_deps.require_current_schema(app)
    catalog = renorm_config.Catalog(app.ROOT)
    if config is None:
        config = renorm_config.load(app, catalog)
        if config is None and renorm_config.legacy_evidence(app):
            raise RuntimeError(
                "The RenormTerm configuration is missing but installation state remains. "
                "Restore config.json before opening a workspace.")
    if config is not None and renorm_config.legacy_evidence(app):
        raise RuntimeError(renorm_config.legacy_error())
    if config is None:
        config = catalog.default_config()
    snapshot = renorm_config.snapshot(app)
    value = evaluate(app, config, command=command, recheck=recheck,
                     platform=platform, names=names,
                     require_binding=require_binding)
    if snapshot is not None and renorm_config.snapshot(app) != snapshot:
        raise RuntimeError("Configuration changed during validation; retry")
    try:
        write_status(app, value)
    except OSError:
        pass
    else:
        os.environ["RENORM_VALIDATION_CONTEXT"] = value["context"]
    if value["core_errors"]:
        raise RuntimeError("Required RenormTerm dependencies are unavailable: "
                           + "; ".join(value["core_errors"])
                           + ". Run renorm manage --direct to repair them.")
    return value


def unavailable_reason(catalog, config, status, name):
    """Return the concrete failure reason for one unavailable tool."""
    result = (status.get("tools") or {}).get(name) or {}
    if result.get("error"):
        return result["error"]
    alternative = result.get("alternative")
    if alternative and alternative.get("ok") and not alternative.get("unverified"):
        return (f"{name}: the configured provider is unavailable; "
                f"{alternative['source'].title()} is compatible — switch in Manager")
    decision = result.get("status")
    if decision == "not-checked":
        return f"{name}: compatibility has not been checked; recheck in Manager"
    if decision == "uninstalled":
        return f"{name}: not installed"
    return f"{name}: unavailable"


def unavailable_lines(catalog, config, status):
    """Return concise Catalog-derived lines for unavailable enabled features."""
    lines = []
    results = status.get("tools") or {}
    for item in status.get("unavailable") or []:
        if item.startswith("feature."):
            identifier = item.split(".", 1)[1]
            feature = catalog.features.get(identifier)
            if not feature:
                continue
            reasons = [unavailable_reason(catalog, config, status, tool)
                       for tool in feature.get("tools", [])
                       if not (results.get(tool) or {}).get("ok")]
            for required in feature.get("requires", []):
                if (config.get("features") or {}).get(required, True) is not True:
                    reasons.append(f"{catalog.features.get(required, {}).get('name', required)} is Off")
                elif status.get("features", {}).get(required) is not True:
                    reasons.append(f"{catalog.features.get(required, {}).get('name', required)} is unavailable")
            lines.append(feature["name"] + (": " + "; ".join(reasons) if reasons else ""))
        else:
            language, _, role = item.partition(".")
            info = catalog.languages.get(language) or {}
            tools = (info.get("components") or {}).get(role, [])
            reasons = [unavailable_reason(catalog, config, status, tool)
                       for tool in tools if not (results.get(tool) or {}).get("ok")]
            lines.append(f"{info.get('name', language)} {role.upper()}"
                         + (": " + "; ".join(reasons) if reasons else ""))
    return lines


def _tool_startup_concern(catalog, status, name, seen):
    results = status.get("tools") or {}
    result = results.get(name)
    if not result or result.get("ok"):
        return False
    if result.get("invalid_private"):
        return True
    if result.get("binding_ok") is False or result.get("binding_error"):
        return True
    decision = result.get("status")
    if decision == "activation":
        return True
    if decision == "incompatible":
        info = (getattr(catalog, "mason", {}) or {}).get(name)
        if info and result.get("target") and result.get("binding_ok") is not False:
            runtime = info.get("runtime") or ()
            if runtime:
                if name in seen:
                    return False
                missing = [tool for tool in runtime
                           if not (results.get(tool) or {}).get("ok")]
                if missing:
                    return any(_tool_startup_concern(
                        catalog, status, tool, seen | {name}) for tool in missing)
        return True
    # Uninstalled and ordinary incomplete/not-checked optional dependencies are
    # normal at startup. Invalid Private and binding states were handled above.
    return False


def _startup_item_reportable(catalog, config, status, item, seen=None):
    seen = set(seen or ())
    if item in seen:
        return False
    seen.add(item)
    if item.startswith("feature."):
        identifier = item.split(".", 1)[1]
        feature = catalog.features.get(identifier)
        if not feature or (config.get("features") or {}).get(identifier, True) is not True:
            return False
        if any(_tool_startup_concern(catalog, status, tool, set())
               for tool in feature.get("tools", [])):
            return True
        return any(_startup_item_reportable(
            catalog, config, status, "feature." + required, seen)
            for required in feature.get("requires", []))
    language, _, role = item.partition(".")
    info = catalog.languages.get(language) or {}
    values = (config.get("languages") or {}).get(language) or {}
    if not info or values.get(role, True) is not True:
        return False
    tools = (info.get("components") or {}).get(role, [])
    if any(_tool_startup_concern(catalog, status, tool, set()) for tool in tools):
        return True
    return any(_startup_item_reportable(
        catalog, config, status, f"{language}.{required}", seen)
        for required in catalog.component_requires(language, role))


def startup_unavailable_items(catalog, config, status):
    """Return only actionable unavailable items for startup and Overview."""
    return [
        item for item in status.get("unavailable") or []
        if _startup_item_reportable(catalog, config, status, item)
    ]


def startup_unavailable_lines(catalog, config, status):
    """Return only actionable unavailable items for automatic startup output."""
    filtered = {
        **status,
        "unavailable": startup_unavailable_items(catalog, config, status),
    }
    return unavailable_lines(catalog, config, filtered)


def unavailable_summary(catalog, config, status):
    lines = startup_unavailable_lines(catalog, config, status)
    if not lines:
        return ""
    return ("Unavailable now: " + "; ".join(lines)
            + ". Install or enable them in RenormTerm Manager (renorm manage --direct).")
