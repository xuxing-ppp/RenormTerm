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
STATUS_VERSION = 2
MAX_PROBES = 256
ENV_KEYS = ("PATH", "LC_ALL", "LANG", "HOME", "TERM")
TRANSIENT_MARKERS = ("timed out", "timeout", "temporarily unavailable", "resource busy")

# Existing isolated checks which are cheap enough for a first startup.  Heavier
# acceptance probes stay in doctor --full.
BEHAVIORAL = {"fzf", "lazygit", "nvim", "pandoc", "termpdf", "typst", "zellij", "zoxide"}

# Install/build prerequisites and optional shell enhancements are catalogued
# separately from runtime core dependencies.  Git remains a runtime dependency
# for file and editor operations.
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
    return {"size": target.st_size, "mtime_ns": target.st_mtime_ns,
            "mode": target.st_mode}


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
    """Validate one Private installation independently of the active provider.

    Returns (error, unavailable).  ``unavailable`` means the evidence needed to
    prove integrity is absent or unverifiable; a confirmed content change is
    reported with ``unavailable`` false.
    """
    if name not in deps.releases or not deps.managed_resolved(path):
        return "", False
    expected = deps.app.RUNTIME_DATA / "tools" / name / deps.release_entry(name)
    try:
        if Path(path).resolve() != expected.resolve():
            return ("private release installation target changed; run renorm manage install",
                    True)
    except OSError:
        return "private release installation target is unverifiable", True
    saved = deps.saved()
    if not isinstance(saved, dict):
        return "private release integrity evidence is unavailable; run renorm manage install", True
    pin = (saved.get("releases") or {}).get(name)
    if not pin:
        return "private release installed pin is unavailable; run renorm manage install", True
    if pin != deps.releases[name]["sha256"]:
        return "private release pin changed; run renorm manage install", True
    expected = (saved.get("verified") or {}).get(name)
    if expected is None:
        return "private release content signature is unavailable; run renorm manage install", True
    try:
        import renorm_deps
        if not renorm_deps.signature_matches(path, expected):
            return "private release content changed; run renorm manage install", False
    except (OSError, RuntimeError, ValueError):
        return "private release integrity could not be verified", True
    return "", False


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
    """Reconcile the validated target with the wrapper consumers will execute."""
    import renorm_deps
    commands = deps.app.RUNTIME_DATA / "commands"
    try:
        if commands.is_symlink():
            return "command wrapper directory is unsafe"
        if not commands.exists():
            # No derived wrapper exists yet; creation is a safe derived repair.
            return ""
        script = commands / name
        if not os.path.lexists(script):
            previous = deps.previous_target(name)
            if previous is None:
                return ("execution target is not established; run renorm manage install"
                        if require_established else "")
            try:
                same = previous.resolve() == Path(target).resolve()
            except OSError:
                same = False
            return "" if same else "execution target changed; run renorm manage install"
        if script.is_symlink() or not script.is_file():
            return "command wrapper is unsafe or unverifiable"
        parsed = renorm_deps.command_target(deps.app.RUNTIME_DATA, name)
        if parsed is None:
            return "command wrapper is unverifiable; run renorm manage install"
        try:
            text = script.read_text()
        except (OSError, UnicodeError):
            return "command wrapper is unverifiable; run renorm manage install"
        candidates = [str(parsed)]
        try:
            if parsed.is_relative_to(deps.app.RUNTIME_DATA):
                candidates.append(str(parsed.relative_to(deps.app.RUNTIME_DATA)))
        except (OSError, ValueError):
            pass
        if not any(text == renorm_deps.command_script(name, value)
                   for value in candidates):
            return "command wrapper is unverifiable; run renorm manage install"
        try:
            same = parsed.resolve() == Path(target).resolve()
        except OSError:
            same = False
        if not same:
            return (f"execution target is {parsed}, not the validated {target}; "
                    "run renorm manage install or switch policy")
        return ""
    except OSError as error:
        return f"execution target could not be verified: {error}"


def _candidate_kind(deps, name, path):
    if name in deps.mason:
        return "mason-private" if deps.managed_resolved(path) else "mason-shared"
    return "compatibility"


def _missing(path, kind):
    return {"ok": False, "version": "unavailable", "target": str(path),
            "error": "installation is missing or not executable", "cached": False,
            "kind": kind, "unverified": False, "missing": True}


def cached_candidate(deps, name, path):
    """Return reusable behavioral evidence for one candidate without probing."""
    path = Path(path)
    kind = _candidate_kind(deps, name, path)
    if not path.is_file() or not os.access(path, os.X_OK):
        return _missing(path, kind)
    integrity, unavailable = _private_integrity_check(deps, name, path)
    if integrity:
        return {"ok": False, "version": "unavailable", "target": str(path),
                "error": integrity, "cached": True, "kind": kind,
                "unverified": unavailable, "invalid_private": True}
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
    if not path.is_file() or not os.access(path, os.X_OK):
        return _missing(path, kind)
    if name in deps.mason:
        if deps.managed_resolved(path):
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


def probe_tool(deps, name, path, *, recheck=False, verify_execution=True):
    """Return reusable behavioral evidence after authoritative runtime checks."""
    def run():
        return _behavioral_probe(deps, name, path)()

    if verify_execution:
        execution_error = execution_target_error(deps, name, path)
        if execution_error:
            return {"ok": False, "version": "unavailable", "target": str(path),
                    "error": execution_error, "cached": False, "unverified": False}
    integrity, unavailable = _private_integrity_check(deps, name, path)
    if integrity:
        return {"ok": False, "version": "unavailable", "target": str(path),
                "error": integrity, "cached": False, "unverified": unavailable,
                "invalid_private": True}
    kind = "compatibility"
    return {**_run_probe(deps, name, path, kind, run, recheck=recheck),
            "unverified": False}


def _mason_receipt_error(deps, name):
    pin = _mason_pin(str(deps.app.ROOT), name)
    if not pin:
        return "Mason package pin is missing; run renorm manage install"
    receipt = deps.mason_receipt(name)
    if not isinstance(receipt, dict):
        return "Mason receipt is missing or unreadable; reinstall the package"
    source = receipt.get("source")
    identifier = source.get("id") if isinstance(source, dict) else None
    version = identifier.rsplit("@", 1)[1] if isinstance(identifier, str) and "@" in identifier else None
    if version != pin:
        return f"Mason receipt version {version or 'unknown'} does not match pinned {pin}"
    packages = deps.mason_receipts()
    if not deps.mason_owned(name, packages):
        return "Mason ownership record is missing or changed; run renorm manage install"
    return ""


def probe_mason(deps, config, name, *, runtime_results=None, recheck=False,
                applied=None, verify_execution=True):
    """Validate one required Mason tool through the authoritative resolver."""
    if applied is not None:
        target = Path(applied)
        provider = "private" if deps.managed_resolved(target) else "shared"
        result = dict(probe_candidate(deps, name, target, recheck=recheck))
        error = result.get("error") or ""
    else:
        decision = deps.resolve(name, config, recheck=recheck)
        provider = decision["effective"] or "unavailable"
        target = Path(decision["target"]) if decision["target"] is not None else None
        result = dict(decision["result"] or {})
        error = decision["error"]
    if target is None:
        return {"ok": False, "version": "unavailable", "target": None,
                "error": error, "cached": False, "provider": provider,
                "status": decision["status"]}
    import renorm_deps
    if verify_execution:
        aliases = renorm_deps.mason_wrapper_aliases(
            deps, {name: deps.encode(target)}, deps.app.RUNTIME_DATA)
        for alias, alias_target in sorted(aliases.items()):
            alias_path = Path(alias_target)
            if not alias_path.is_absolute():
                alias_path = deps.app.RUNTIME_DATA / alias_path
            execution_error = execution_target_error(deps, alias, alias_path)
            if execution_error:
                return {"ok": False, "version": result.get("version", "unavailable"),
                        "target": str(target), "error": execution_error,
                        "cached": False, "provider": provider}
    if provider == "private":
        receipt_error = _mason_receipt_error(deps, name)
        if receipt_error:
            return {"ok": False, "version": result.get("version", "unavailable"),
                    "target": str(target), "error": receipt_error,
                    "cached": False, "provider": provider}
        runtime = deps.mason.get(name, {}).get("runtime", [])
        missing = [item for item in runtime
                   if not (runtime_results or {}).get(item, {}).get("ok")]
        if missing:
            result = dict(result, ok=False,
                          error="Mason runtime is unavailable: " + ", ".join(missing))
    if not result.get("ok") and not result.get("error"):
        result = dict(result, ok=False, error="Mason executable did not start")
    return {**result, "target": str(target), "provider": provider}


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
                "activation"}
    if (not isinstance(value, dict) or not required <= set(value)
            or value.get("version") != STATUS_VERSION
            or not isinstance(value.get("config"), str)
            or not isinstance(value.get("context"), str)
            or not isinstance(value.get("environment"), dict)
            or not isinstance(value.get("targets"), dict)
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
        "overrides": dict((config.get("dependencies") or {}).get("overrides") or {}),
    }


def _context(config_digest, platform, environment, targets):
    value = {"config": config_digest, "platform": platform,
             "environment": environment, "targets": dict(sorted(targets.items()))}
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


def _applied_target(deps, name):
    value = (deps.saved().get("selected") or {}).get(name)
    if not isinstance(value, str):
        return None
    path = Path(value)
    if not path.is_absolute():
        path = deps.app.RUNTIME_DATA / path
    try:
        return path if path.is_file() and os.access(path, os.X_OK) else None
    except OSError:
        return None


def evaluate(app, config, *, command=None, recheck=False,
             platform=None, names=None, applied_targets=(), verify_execution=True):
    """Evaluate one configuration through the authoritative resolver."""
    import renorm_config
    import renorm_deps

    catalog = renorm_config.Catalog(app.ROOT)
    platform = platform or ("darwin" if app.host.DARWIN else "linux")
    deps = renorm_deps.Dependencies(app)
    required = command_tools(catalog, config, platform, command)
    ordinary = {name for name in required if name in deps.names}
    mason_names = {name for name in required if name in deps.mason}
    ordinary |= {runtime for name in mason_names
                 for runtime in deps.mason[name].get("runtime", ())
                 if runtime in deps.names}
    if names is not None:
        ordinary &= set(names)
        mason_names &= set(names)
    config_digest = _config_digest(app, config)
    environment = _probe_env(deps)
    results = {}
    targets = {}
    for name in sorted(ordinary):
        if name in applied_targets:
            path = _applied_target(deps, name)
            if path is None:
                results[name] = {"ok": False, "version": "unavailable",
                                 "target": None,
                                 "error": "applied execution target is unavailable",
                                 "cached": False}
                continue
            targets[name] = str(path)
            continue
        decision = deps.resolve(name, config, recheck=recheck)
        if decision["target"] is None:
            base = decision.get("result") or {}
            results[name] = {"ok": False,
                             "version": base.get("version", "unavailable"),
                             "target": None, "error": decision["error"],
                             "cached": False, "status": decision["status"],
                             "unverified": bool(base.get("unverified")),
                             "invalid_private": bool(base.get("invalid_private"))}
            continue
        targets[name] = str(decision["target"])
    if targets:
        names_to_probe = list(targets)
        with ThreadPoolExecutor(max_workers=min(4, len(names_to_probe))) as pool:
            values = pool.map(
                lambda name: probe_tool(deps, name, targets[name], recheck=False,
                                        verify_execution=verify_execution),
                names_to_probe)
            results.update(zip(names_to_probe, values))
    for name in sorted(mason_names):
        applied = None
        if name in applied_targets:
            applied = _applied_target(deps, name)
            if applied is None:
                results[name] = {"ok": False, "version": "unavailable",
                                 "target": None,
                                 "error": "applied Mason execution target is unavailable",
                                 "cached": False, "provider": None}
                continue
        results[name] = probe_mason(deps, config, name,
                                    runtime_results=results, recheck=recheck,
                                    applied=applied,
                                    verify_execution=verify_execution)
        if results[name].get("target"):
            targets[name] = results[name]["target"]
    if _probe_env(deps) != environment:
        raise RuntimeError("Environment changed during validation; retry")
    for name, target in list(targets.items()):
        if name in mason_names:
            continue
        try:
            if name in applied_targets:
                current = _applied_target(deps, name)
            else:
                current = deps.resolve(name, config, recheck=False)["target"]
        except (OSError, RuntimeError):
            raise RuntimeError("Dependency targets changed during validation; retry")
        if current is None or str(current) != target:
            raise RuntimeError("Dependency targets changed during validation; retry")
    for result in results.values():
        if "status" not in result:
            result["status"] = (
                "available" if result.get("ok")
                else "not-checked" if result.get("unverified")
                else "incompatible")
    changed = [name for name, result in results.items()
               if "changed during validation" in result.get("error", "")]
    if changed:
        raise RuntimeError("Dependency installation changed during validation: "
                           + ", ".join(sorted(changed)) + "; retry")
    core = runtime_core(catalog, command) & set(results)
    core_errors = [f"{name}: {results[name]['error']}" for name in sorted(core)
                   if not results[name]["ok"]]
    features, components, unavailable = feature_status(catalog, config, results, platform)
    context = _context(config_digest, platform, environment, targets)
    return {
        "version": STATUS_VERSION,
        "revision": PROBE_REVISION,
        "generated": time.time(),
        "config": config_digest,
        "context": context,
        "environment": environment,
        "targets": targets,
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
                     platform=None, names=None, applied_targets=()):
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
    if config is None:
        config = catalog.default_config()
    snapshot = renorm_config.snapshot(app)
    value = evaluate(app, config, command=command, recheck=recheck,
                     platform=platform, names=names,
                     applied_targets=applied_targets)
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
                           + ". Run renorm manage doctor for details.")
    return value
