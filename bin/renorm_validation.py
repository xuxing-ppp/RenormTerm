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

PROBE_REVISION = 3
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
    try:
        target = path.stat()
    except OSError:
        return None
    return {"dev": target.st_dev, "ino": target.st_ino, "size": target.st_size,
            "mtime_ns": target.st_mtime_ns, "mode": target.st_mode}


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


def _wrapper_state(deps, name):
    path = deps.app.RUNTIME_DATA / "commands" / name
    try:
        if path.is_symlink():
            return {"symlink": os.readlink(path)}
        if not path.is_file():
            return None
        return {"digest": hashlib.sha256(path.read_bytes()).hexdigest()}
    except OSError:
        return {"unreadable": True}


def _saved_evidence(deps, name):
    try:
        saved = deps.saved()
    except (OSError, RuntimeError, ValueError, AttributeError):
        return None
    if not isinstance(saved, dict):
        return None
    selected = (saved.get("selected") or {}).get(name)
    pin = (saved.get("releases") or {}).get(name)
    verified = (saved.get("verified") or {}).get(name)
    record = (getattr(deps, "records", {}).get("mason") or {}).get(name)
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest() if value is not None else None
    return {"selected": selected, "pin": pin,
            "verified": digest(verified), "record": digest(record)}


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
        "mason_pin": _mason_pin(str(deps.app.ROOT), name),
        "release_pin": _release_pin(deps, name),
        "companions": _companion_state(deps, name),
        "wrapper": _wrapper_state(deps, name),
        "executable_wrapper": (_wrapper_state(deps, deps.mason[name]["executable"])
                               if name in getattr(deps, "mason", {}) else None),
        "saved": _saved_evidence(deps, name),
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


def _private_integrity(deps, name, path):
    """Verify the approved Private installation evidence; fail closed."""
    if name not in deps.releases or not deps.managed_resolved(path):
        return ""
    saved = deps.saved()
    if not isinstance(saved, dict):
        return "private release integrity is unverified; run renorm manage install"
    selected = saved.get("selected") or {}
    recorded = selected.get(name)
    if not isinstance(recorded, str):
        return "private release installation record is missing; run renorm manage install"
    recorded_path = Path(recorded)
    if not recorded_path.is_absolute():
        recorded_path = deps.app.RUNTIME_DATA / recorded_path
    try:
        if recorded_path.resolve() != Path(path).resolve():
            return "private release installation target changed; run renorm manage install"
    except OSError:
        return "private release installation target is unverifiable"
    pin = (saved.get("releases") or {}).get(name)
    if not pin:
        return "private release installed pin is missing; run renorm manage install"
    if pin != deps.releases[name]["sha256"]:
        return "private release pin changed; run renorm manage install"
    expected = (saved.get("verified") or {}).get(name)
    if expected is None:
        return "private release content signature is missing; run renorm manage install"
    try:
        import renorm_deps
        if not renorm_deps.signature_matches(path, expected):
            return "private release content changed; run renorm manage install"
    except (OSError, RuntimeError, ValueError):
        return "private release integrity could not be verified"
    return ""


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
        return ("candidate-mason-private" if deps.managed_resolved(path)
                else "candidate-mason-shared")
    return "candidate"


def cached_candidate(deps, name, path):
    """Return complete cached evidence for one candidate without probing."""
    path = Path(path)
    kind = _candidate_kind(deps, name, path)
    before = identity(deps, name, path)
    if before is None:
        return None
    record = load_record(deps.app, _key(deps, name, before, kind))
    if record is None or not record.get("stable"):
        return None
    version, error = record["result"]
    return {"ok": not error, "version": version, "error": error,
            "cached": True, "checked": record.get("checked"), "kind": kind}


def probe_candidate(deps, name, path, *, recheck=False):
    """Validate an explicit candidate without changing policy or selection."""
    path = Path(path)
    kind = _candidate_kind(deps, name, path)
    if name in deps.mason:
        if not path.is_file() or not os.access(path, os.X_OK):
            return {"ok": False, "version": "unavailable", "target": str(path),
                    "error": "Mason executable is missing or not executable",
                    "cached": False, "kind": kind}
        if deps.managed_resolved(path):
            def run():
                version, ready = deps._mason_probe(name, path)
                return version, "" if ready else "Mason executable is not ready"
        else:
            def run():
                version, ready = deps.external_mason_probe(name, path)
                return version, "" if ready else "Shared Mason installation is incompatible"
    else:
        def run():
            integrity = _private_integrity(deps, name, path)
            if integrity:
                return "unavailable", integrity
            return _behavioral_probe(deps, name, path)()
    return {**_run_probe(deps, name, path, kind, run, recheck=recheck), "kind": kind}


def probe_tool(deps, name, path, *, recheck=False):
    """Return the cached validation result for one ordinary installation."""
    def run():
        execution_error = execution_target_error(deps, name, path)
        if execution_error:
            return "unavailable", execution_error
        integrity = _private_integrity(deps, name, path)
        if integrity:
            return "unavailable", integrity
        return _behavioral_probe(deps, name, path)()
    return _run_probe(deps, name, path, "check", run, recheck=recheck)


def _mason_target(deps, config, name):
    """Return the policy-selected target without running a compatibility probe."""
    policy = deps.configured_policy(config, name)
    executable = deps.mason.get(name, {}).get("executable", name)
    if policy == "private":
        path = deps.app.RUNTIME_DATA / "mason/bin" / executable
        try:
            if path.is_file() and os.access(path, os.X_OK):
                return "private", path
        except OSError:
            pass
        return "mason", None
    if policy == "shared":
        paths = (directory / executable for directory in deps.base_path)
        if name == "clangd":
            paths = deps._clangd_paths(paths)
        runtime = deps.app.RUNTIME_DATA.resolve()
        seen = set()
        for path in paths:
            try:
                if not path.is_file() or not os.access(path, os.X_OK):
                    continue
                resolved = path.resolve()
                if (path.is_relative_to(deps.app.RUNTIME_DATA)
                        or resolved.is_relative_to(runtime) or resolved in seen):
                    continue
                seen.add(resolved)
                return "shared", path
            except (OSError, RuntimeError):
                continue
        return "unavailable", None
    return "unavailable", None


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


def probe_mason(deps, config, name, *, runtime_results=None, recheck=False):
    """Validate one required Mason tool through its authoritative provider."""
    provider, path = _mason_target(deps, config, name)
    target = Path(path) if path is not None else None
    if target is not None:
        executable = deps.mason.get(name, {}).get("executable", name)
        for key in {name, executable}:
            execution_error = execution_target_error(
                deps, key, target, require_established=False)
            if execution_error:
                return {"ok": False, "version": "unavailable", "target": str(target),
                        "error": execution_error, "cached": False,
                        "provider": provider}
    if provider == "private":
        receipt_error = _mason_receipt_error(deps, name)
        if receipt_error:
            result = {"ok": False, "version": "unavailable", "target": str(target),
                      "error": receipt_error, "cached": False}
        else:
            def run_private():
                version, ready = deps._mason_probe(name, target)
                return version, "" if ready else "Mason executable did not start"
            result = _run_probe(deps, name, target, "mason-private",
                                run_private, recheck=recheck)
        if result["ok"]:
            runtime = deps.mason.get(name, {}).get("runtime", [])
            missing = [item for item in runtime
                       if not (runtime_results or {}).get(item, {}).get("ok")]
            if missing:
                result = dict(result, ok=False, version=result["version"],
                              error="Mason runtime is unavailable: " + ", ".join(missing))
    elif provider == "shared":
        def run_shared():
            version, ready = deps.external_mason_probe(name, target)
            return version, "" if ready else "Shared Mason installation is incompatible"
        result = _run_probe(deps, name, target, "mason-shared",
                            run_shared, recheck=recheck)
    else:
        reason = (f"no compatible Shared {name} installation is installed"
                  if provider == "unavailable"
                  else f"{name} is unavailable; run renorm manage install")
        result = {"ok": False, "version": "unavailable", "target": None,
                  "error": reason, "cached": False}
    return {**result, "provider": provider}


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
    satisfied = builtin or all(results.get(tool, {}).get("ok")
                               for tool in feature.get("tools", []))
    for required in feature.get("requires", []):
        satisfied = (satisfied
                     and (config.get("features") or {}).get(required) is True
                     and _feature_available(
                         catalog, config, results, platform, required,
                         features, visiting))
    visiting.discard(identifier)
    features[identifier] = bool(satisfied)
    return features[identifier]


def _component_available(catalog, results, identifier, role, components, visiting):
    key = (identifier, role)
    if role in components.get(identifier, {}):
        return components[identifier][role]
    if key in visiting:
        return False
    visiting.add(key)
    language = catalog.languages.get(identifier, {})
    satisfied = all(results.get(tool, {}).get("ok")
                    for tool in language.get("components", {}).get(role, []))
    for required in catalog.component_requires(identifier, role):
        satisfied = satisfied and _component_available(
            catalog, results, identifier, required, components, visiting)
    visiting.discard(key)
    components.setdefault(identifier, {})[role] = bool(satisfied)
    return components[identifier][role]


def feature_status(catalog, config, results, platform):
    """Return (features, components, unavailable) from tool results."""
    features = {}
    components = {}
    for identifier in catalog.features:
        _feature_available(catalog, config, results, platform, identifier,
                           features, set())
    for identifier, language in catalog.languages.items():
        components[identifier] = {}
        for role in language.get("components", {}):
            _component_available(catalog, results, identifier, role, components, set())
    unavailable = []
    for identifier, feature in catalog.features.items():
        if (catalog.feature_applies(feature, platform)
                and (config.get("features") or {}).get(identifier) is True
                and not features.get(identifier)):
            unavailable.append("feature." + identifier)
    for identifier, language in catalog.languages.items():
        values = (config.get("languages") or {}).get(identifier) or {}
        for role in language.get("components", {}):
            if values.get(role) is True and not components[identifier].get(role):
                unavailable.append(f"{identifier}.{role}")
    return features, components, unavailable


def load_status(app, *, context=None, deps=None):
    if not isinstance(context, str) or not context:
        return None
    value = _read_json(status_path(app, context))
    required = {"version", "config", "context", "environment", "platform",
                "targets", "status", "features", "components", "tools"}
    if (not isinstance(value, dict) or not required <= set(value)
            or value.get("version") != STATUS_VERSION
            or not isinstance(value.get("config"), str)
            or not isinstance(value.get("context"), str)
            or not isinstance(value.get("environment"), dict)
            or not isinstance(value.get("targets"), dict)
            or not isinstance(value.get("features"), dict)
            or not isinstance(value.get("components"), dict)
            or not isinstance(value.get("tools"), dict)):
        return None
    if value["context"] != context:
        return None
    if deps is not None and value["environment"] != _probe_env(deps):
        return None
    try:
        data = (app.CONFIG / "config.json").read_bytes().rstrip(b"\n")
    except (OSError, AttributeError):
        return None
    if hashlib.sha256(data).hexdigest() != value["config"]:
        return None
    return value


def write_status(app, value):
    context = value.get("context") if isinstance(value, dict) else None
    path = status_path(app, context)
    if path is None:
        raise OSError("validation status has no context")
    _atomic_write(path, value)


def _config_digest(app, config):
    import renorm_config
    try:
        data = renorm_config.snapshot(app)
    except (OSError, RuntimeError, ValueError, AttributeError):
        data = None
    if data is None:
        data = json.dumps(config, sort_keys=True).encode()
    return hashlib.sha256(data.rstrip(b"\n")).hexdigest()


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


def validate_startup(app, config=None, *, command=None, recheck=False,
                     platform=None, names=None):
    """Validate the dependencies needed by the current execution path."""
    import renorm_config
    import renorm_deps

    catalog = renorm_config.Catalog(app.ROOT)
    platform = platform or ("darwin" if app.host.DARWIN else "linux")
    if config is None:
        config = renorm_config.load(app, catalog)
        if config is None and renorm_config.legacy_evidence(app):
            raise RuntimeError(
                "The RenormTerm configuration is missing but installation state remains. "
                "Restore config.json before opening a workspace.")
    if config is None:
        config = catalog.default_config()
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
        try:
            path = deps.resolve_target(name, config)
        except (OSError, RuntimeError) as error:
            results[name] = {"ok": False, "version": "unavailable", "target": None,
                             "error": str(error), "cached": False}
            continue
        targets[name] = str(path)
    if targets:
        names_to_probe = list(targets)
        with ThreadPoolExecutor(max_workers=min(4, len(names_to_probe))) as pool:
            values = pool.map(
                lambda name: probe_tool(deps, name, targets[name], recheck=recheck),
                names_to_probe)
            results.update(zip(names_to_probe, values))
    for name in sorted(mason_names):
        results[name] = probe_mason(deps, config, name,
                                    runtime_results=results, recheck=recheck)
        if results[name].get("target"):
            targets[name] = results[name]["target"]
    if (_config_digest(app, config) != config_digest
            or _probe_env(deps) != environment):
        raise RuntimeError("Configuration or environment changed during validation; retry")
    for name, target in list(targets.items()):
        if name in mason_names:
            continue
        try:
            current = str(deps.resolve_target(name, config))
        except (OSError, RuntimeError):
            raise RuntimeError("Dependency targets changed during validation; retry")
        if current != target:
            raise RuntimeError("Dependency targets changed during validation; retry")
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
    value = {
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
    }
    try:
        write_status(app, value)
    except OSError:
        pass
    else:
        os.environ["RENORM_VALIDATION_CONTEXT"] = context
    if core_errors:
        raise RuntimeError("Required RenormTerm dependencies are unavailable: "
                           + "; ".join(core_errors)
                           + ". Run renorm manage doctor for details.")
    return value
