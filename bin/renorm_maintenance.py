"""Plan and apply dependency, cleanup and uninstall operations.

The CLI and the future Manager use these functions so that review, ownership
and safety checks stay identical. Additive operations run inside the runtime
swap transaction; removal operations are planned first and rechecked before
they touch the filesystem.
"""

from contextlib import ExitStack, contextmanager, redirect_stdout, suppress
import ctypes
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess as sp
import sys
import time
from types import SimpleNamespace
import uuid

import renorm_config
import renorm_deps
import renorm_deployment
import renorm_deployment as deployment
import renorm_managed
import renorm_python
import renorm_reclaim as reclaim


DEFAULT_REMOVE = {"links", "runtime", "cache", "state"}
CATEGORIES = {"links", "application", "runtime", "cache", "state", "recovery", "config", "ownership",
              "manual-mason"}
PACKAGE_JOURNAL = "package-transaction.json"
PACKAGE_TOKEN = "package-install.json"
PACKAGE_JOURNAL_VERSION = 1
PACKAGE_TRANSACTION_PREFIX = ".package-txn-"
PACKAGE_STATES = {"staging", "staged", "installing", "installed", "cleanup", "committed"}
PACKAGE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._+-]*$")


@contextmanager
def locked(app, *, deploying=False):
    """Serialize every operation that can change a deployment."""
    if app.STATE.is_symlink():
        raise RuntimeError(f"Unexpected symlink: {app.STATE}")
    app.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(app.STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if hasattr(app, "MANIFEST"):
            renorm_managed.recover(app)
        if hasattr(app, "manifest") and not deploying:
            current = app.manifest()
            deployment = renorm_deployment.inspect(app, current)
            if deployment["artifact"] or current.get("artifact_id") or deployment["owner"] == "external":
                renorm_deployment.check_install(app, current, deployment)
        # A killed package removal must be resolved before any other writer
        # continues.  Recovery is deliberately conservative: if it cannot
        # prove that a path was restored, it keeps the backups and journal.
        _recover_package_transaction(app)
        yield
    finally:
        os.close(fd)


class Context:
    def __init__(self, app, config=None, *, deps=None):
        self.app = app
        self.deps = deps if deps is not None else renorm_deps.Dependencies(app)
        self.catalog = self.deps.catalog
        self.platform = "darwin" if app.host.DARWIN else "linux"
        if config is None:
            self.config, self.config_source = renorm_config.load_or_migrate(
                app, self.catalog, self.platform)
        else:
            self.config, self.config_source = config, "staged"
        self.required = self.catalog.required_tools(self.config, self.platform)
        self.required_names = {name for name in self.required if name in self.deps.names}
        self.required_mason = {name for name in self.required if name in self.deps.mason}
        self.usage = self.catalog.tool_usage(self.config)
        self.saved = self.deps.saved()
        self.choices = dict(self.saved.get("selected", {}) or {})
        self._inventory = None
        self._policies = {}

    def policy(self, name):
        """Resolve Configured/Effective policy through the dependency service."""
        if name not in self._policies:
            self._policies[name] = self.deps.policy_resolution(self.config, name)
        return self._policies[name]

    def inventory(self):
        if self._inventory is None:
            names = sorted(self.required_names | set(self.deps.private_tools()))
            self._inventory = self.deps.inventory(names)
        return self._inventory

    def selected_path(self, name):
        value = self.choices.get(name)
        if value is None:
            return None
        path = Path(value)
        return path if path.is_absolute() else self.app.RUNTIME_DATA / path

    def selection_policies(self):
        result = {}
        for name, value in self.choices.items():
            if value is None:
                continue
            path = Path(value)
            result[name] = ("private" if (not path.is_absolute()
                                          or path.is_relative_to(self.app.RUNTIME_DATA))
                            else "shared")
        return result

    def installed(self):
        states = self.deps.selected_state(self.choices)
        names = {name for name, state in states.items() if state.get("compatible")}
        policies = self.selection_policies()
        for name in self.required_names - names:
            found, _ = self.deps.scan(self.choices, quiet=True, names=[name],
                                      policies=policies)
            names.update(found)
        mason = {}
        for name in self.required_mason:
            path = self.choices.get(name) if name == "clangd" else None
            state = self.deps.mason_state(name, path) if path else self.deps.mason_state(name)
            if path:
                # An existing command wrapper takes precedence over Mason's bin.
                state = dict(state, private=None, version=state["shared_version"])
                if not renorm_deps.command_matches(self.app.RUNTIME_DATA, name, path):
                    state["shared"] = None
                if not state["shared"]:
                    names.discard(name)
            mason[name] = state
            if state["private"] or state["shared"]:
                names.add(name)
        return names, mason



def python_status(app, config=None):
    """Return discovery and selection evidence for the Python runtime entry."""
    try:
        if getattr(app, "MANIFEST", None) is not None and app.MANIFEST.is_symlink():
            manifest = {}
        else:
            manifest = app.manifest()
    except (OSError, ValueError, RuntimeError, AttributeError):
        manifest = {}
    recorded = manifest.get("python") if isinstance(manifest, dict) else None
    config_path = renorm_config.config_path(app)
    if config is None:
        try:
            config, _ = renorm_config.load_or_migrate(app)
        except (OSError, RuntimeError, AttributeError):
            config = None
    selection = (config or {}).get("python", {"mode": "auto", "path": None})
    probes = {}

    def probe(path):
        # Python inherits the process environment even when discovery uses an
        # explicit search path. Keep the invoked entry so venv prefixes survive.
        key = (str(Path(path)), tuple(sorted(os.environ.items())), os.getcwd())
        if key not in probes:
            probes[key] = renorm_python.probe_python(path)
        return dict(probes[key])

    candidates = renorm_python.discover(recorded, probe=probe, distinct_venvs=True)
    try:
        resolved = renorm_python.resolve_python(recorded, config_path, probe=probe)
        error = None
    except (OSError, RuntimeError) as failure:
        resolved = {"path": None, "source": None, "configured_error": None,
                    "override": bool(os.environ.get("RENORM_PYTHON"))}
        error = str(failure)
    effective = None
    if resolved["path"]:
        detail = probe(resolved["path"])
        origin = renorm_python.path_source(resolved["path"])
        effective = {
            "path": resolved["path"],
            "source": resolved["source"],
            "origin": origin,
            "backend": ("Homebrew" if origin == "homebrew" else
                        "System" if origin == "system" else "External"),
            "ownership": "system" if origin == "system" else "user",
            "version": detail.get("version_text"),
            "compatible": bool(detail.get("compatible")),
            "stable": bool(detail.get("stable")),
            "policy": "managed",
            "used_by": ["RenormTerm launcher"],
            "size": None,
        }
    return _json({
        "minimum": renorm_python.REQUIREMENT,
        "configuration": {
            "path": str(config_path),
            "mode": selection.get("mode", "auto"),
            "selected": selection.get("path"),
        },
        "environment": os.environ.get("RENORM_PYTHON"),
        "recorded": recorded,
        "effective": effective,
        "configured_error": resolved.get("configured_error"),
        "error": error,
        "candidates": candidates,
    })


def set_python(app, value, dry_run=False):
    """Validate and persist Auto or an explicit interpreter path."""
    catalog = renorm_config.Catalog(app.ROOT)
    config, _ = renorm_config.load_or_migrate(app, catalog)
    recorded = None
    try:
        recorded = app.manifest().get("python")
    except (OSError, ValueError, RuntimeError, AttributeError):
        pass
    if value == "auto":
        selected = renorm_python.auto_python(recorded)
        info = selected
        choice = {"mode": "auto", "path": None}
    else:
        info = renorm_python.set_python(value)
        choice = {"mode": "explicit", "path": info["path"]}
    if not dry_run:
        config["python"] = choice
        renorm_config.save(app, config)
        try:
            if (app.MANIFEST.is_file() and not app.MANIFEST.is_symlink()
                    and renorm_deployment.inspect(app)["registered"]):
                manifest = app.manifest()
                manifest["python"] = info["path"]
                app.Manager.write_file(app.MANIFEST, json.dumps(manifest, indent=2) + "\n")
        except (OSError, ValueError, RuntimeError):
            pass
    return {"choice": choice, "interpreter": info, "dry_run": dry_run}


def print_python(report):
    configuration = report["configuration"]
    print(f"Python runtime: {configuration['path']} | mode {configuration['mode']}"
          + (f" | configured {configuration['selected']}" if configuration.get("selected") else ""))
    if report.get("effective"):
        effective = report["effective"]
        print(f"Effective: {effective['path']} | {effective['version']}"
              f" | {effective['source']} | backend {effective['backend']}"
              f" | {'compatible' if effective['compatible'] else 'incompatible'}"
              f" | {'stable' if effective['stable'] else 'unstable'}")
    else:
        print("Effective: unavailable" + (f" | {report['error']}" if report.get("error") else ""))
    if report.get("recorded"):
        print("Deployment record:", report["recorded"])
    if report.get("environment"):
        print("RENORM_PYTHON override:", report["environment"])
    if report.get("configured_error"):
        print("Configured selection fallback:", report["configured_error"])
    for candidate in report["candidates"]:
        flags = []
        for key in ("current", "recorded", "environment"):
            if candidate.get(key):
                flags.append(key)
        print(f"  {candidate['path']} | {candidate['version_text']} | {candidate['source']}"
              f" | {'compatible' if candidate['compatible'] else 'incompatible'}"
              f" | {'stable' if candidate['stable'] else 'unstable'}"
              + (f" | {', '.join(flags)}" if flags else "")
              + (f" | {candidate['error']}" if candidate["error"] else ""))


def _json(value):
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json(item) for item in value]
    return value


def _size(path):
    try:
        return renorm_deps.path_size(path)
    except OSError:
        return 0


def _used_by(context, name):
    return list(context.usage.get(name, []))


def _package_category(catalog, name):
    if name in catalog.core:
        return "core"
    if name in catalog.mason:
        return "language-tools"
    for language in catalog.languages.values():
        for tools in language.get("components", {}).values():
            if name in tools:
                return "language-tools"
    return "optional"


def _package_relations(catalog, config, platform):
    """Map packages to features, language components and runtime relationships."""
    usage = catalog.tool_usage(config)
    features, components = {}, {}
    for identifier in catalog.enabled_features(config):
        feature = catalog.features[identifier]
        if not catalog.feature_applies(feature, platform):
            continue
        for tool in feature.get("tools", []):
            features.setdefault(tool, []).append(
                {"id": identifier, "name": feature["name"]})
    for identifier, roles in catalog.enabled_components(config).items():
        language = catalog.languages[identifier]
        for role in sorted(roles):
            for tool in language.get("components", {}).get(role, []):
                components.setdefault(tool, []).append({
                    "language": identifier, "language_name": language["name"],
                    "role": role, "label": f"{language['name']} {role.upper()}",
                })
    return {"usage": usage, "features": features, "components": components}


def _catalog_relations(catalog, platform):
    """Static Catalog associations used for impact analysis and search."""
    features, components = {}, {}
    for feature in catalog.features.values():
        if not catalog.feature_applies(feature, platform):
            continue
        for tool in feature.get("tools", []):
            features.setdefault(tool, []).append(
                {"id": feature["id"], "name": feature["name"]})
    for identifier, language in catalog.languages.items():
        for role, tools in language.get("components", {}).items():
            for tool in tools:
                components.setdefault(tool, []).append({
                    "language": identifier, "language_name": language["name"],
                    "role": role, "label": f"{language['name']} {role.upper()}",
                })
    return {"features": features, "components": components}


def _runtime_links(catalog, name):
    return list(catalog.mason.get(name, {}).get("runtime", []))


def _dependent_packages(catalog, name):
    result = []
    for package, info in catalog.mason.items():
        if name in info.get("runtime", []) and package not in result:
            result.append(package)
    return sorted(result)


def _mason_package_executable(deps, name, directory):
    """Return a declared Mason executable inside an installed package.

    A catalogued package is only ready when one of its declared entry points is
    present. Any other executable in the package directory may be a helper and
    must never be treated as the installed tool.
    """
    directory = Path(directory)
    info = deps.mason.get(name) or {}
    names = [value for value in (info.get("executable"),
                                 info.get("version_executable")) if value]
    receipt = deps.mason_receipt(name) or {}
    links = receipt.get("links") or {}
    bin_links = links.get("bin") if isinstance(links, dict) else None
    for executable in names:
        relative = bin_links.get(executable) if isinstance(bin_links, dict) else None
        if isinstance(relative, str):
            path = directory / relative
            try:
                if (path.resolve().is_relative_to(directory.resolve()) and
                        path.is_file() and os.access(path, os.X_OK)):
                    return path
            except (OSError, RuntimeError):
                pass
    for base in (directory, directory / "bin", directory / "node_modules/.bin"):
        for executable in names:
            path = base / executable
            try:
                if path.is_file() and os.access(path, os.X_OK):
                    return path
            except OSError:
                continue
    return None


def _mason_package_ready(deps, name, directory):
    """Probe the declared entry point and report runtime readiness."""
    info = deps.mason.get(name) or {}
    entry = _mason_package_executable(deps, name, directory)
    if entry is None:
        return False, "declared Mason executable is missing"
    probe_path = entry
    version_executable = info.get("version_executable")
    if version_executable:
        sibling = entry.parent / version_executable
        try:
            if sibling.is_file() and os.access(sibling, os.X_OK):
                probe_path = sibling
        except OSError:
            pass
    try:
        _version, ready = deps._mason_probe(name, probe_path)
    except (OSError, RuntimeError, sp.SubprocessError) as failure:
        return False, str(failure)
    return (True, "") if ready else (False, "Mason executable is not ready")


def _same_install(first, second):
    if not first or not second:
        return False
    left, right = Path(first), Path(second)
    try:
        if left.resolve() == right.resolve():
            return True
        return left.samefile(right)
    except (OSError, RuntimeError):
        return False


def _installation_path(runtime, name, backend, path):
    if backend == "Mason":
        root = runtime / "mason/packages" / name
    elif backend == "Official Release":
        root = runtime / "tools" / name
    else:
        return str(path)
    try:
        if Path(path).resolve().is_relative_to(root.resolve()):
            return str(root)
    except (OSError, RuntimeError):
        pass
    return str(path)


def _planned_provider(deps, name, resolution):
    """Describe the provider the target policy explicitly requires.

    Auto and Manual do not predict a provider here. The Manager reads the real
    dependency plan for those cases instead of running a second selection rule
    next to the installer.
    """
    if name in deps.mason:
        try:
            return deps.mason_provider(name, resolution["effective"],
                                       stable=False)["provider"]
        except (OSError, RuntimeError):
            return None
    effective = resolution["effective"]
    if effective in ("shared", "private"):
        return effective if resolution["capabilities"].get(effective) else None
    return None


def inventory(app, config=None, base_config=None, context=None, *, observe=False):
    """Return one logical record per supported, installed or retained package.

    Actual installation, provider, version and ownership are observed from the
    runtime selection and installed artefacts. Applied and staged requirements
    only decide usage and the target provider; they never rewrite observation.
    """
    if context is not None or not observe:
        return _inventory(context or Context(app, config), base_config)
    deps = renorm_deps.Dependencies(app)
    with deps.observation():
        return _inventory(Context(app, config, deps=deps), base_config)


def _inventory(context, base_config, report=None, *, names=None):
    app = context.app
    active_config = context.config
    if base_config is None:
        try:
            base_config, _source = renorm_config.load_or_migrate(
                app, context.catalog, context.platform)
        except (OSError, RuntimeError, AttributeError):
            base_config = active_config
    platform = context.platform
    catalog = context.catalog
    deps = context.deps
    runtime = Path(app.RUNTIME_DATA)
    if report is None:
        report = _status(context, include_python=False)
    applied_required = catalog.required_tools(base_config, platform)
    staged_required = catalog.required_tools(active_config, platform)
    applied_links = _package_relations(catalog, base_config, platform)
    staged_links = _package_relations(catalog, active_config, platform)
    catalog_links = _catalog_relations(catalog, platform)
    refresh_private = set(report.get("update", {}).get("refresh_private", []))
    refresh_shared = set(report.get("update", {}).get("refresh_shared", []))
    refresh_names = refresh_private | refresh_shared

    supported_names = (set(deps.names) | set(deps.mason) | set(deps.releases)
                       | set(deps.libraries))
    applied_required = {name for name in applied_required if name in supported_names}
    staged_required = {name for name in staged_required if name in supported_names}
    private_tools = deps.private_tools(with_size=True)
    mason_packages = deps.mason_receipts(with_size=True)
    unknown_mason = set(deps.mason_unknown())
    shared_records = {item["name"]: item for item in report.get("shared", [])}
    choices = dict(deps.saved().get("selected") or {})
    actual_states = deps.selected_state(choices)
    if names is not None:
        private_tools = {key: item for key, item in private_tools.items() if key in names}
        mason_packages = {key: item for key, item in mason_packages.items() if key in names}
        shared_records = {key: item for key, item in shared_records.items() if key in names}
        unknown_mason &= names
        actual_states = {key: item for key, item in actual_states.items() if key in names}
    mason_selection = set(deps.mason_selection() or [])
    mason_states = {}
    for name in (deps.mason if names is None else deps.mason.keys() & names):
        try:
            mason_states[name] = deps.mason_state(name)
        except (OSError, RuntimeError):
            mason_states[name] = None

    records = {}

    def ensure(name):
        if name in records:
            return records[name]
        resolution = context.policy(name)
        record = {
            "name": name,
            "label": deps.mason.get(name, {}).get("label", name),
            "category": _package_category(catalog, name),
            "supported": name in supported_names,
            "applied_required": bool(name in applied_required and name in supported_names),
            "staged_required": bool(name in staged_required and name in supported_names),
            "installed": False,
            "compatible": True,
            "evidence": False,
            "damaged": False,
            "missing": False,
            "unused": False,
            "unverified": False,
            "retained": bool(name in catalog.retained_tools(active_config)),
            "retained_applied": bool(name in catalog.retained_tools(base_config)),
            "policy_satisfied": False,
            "policy_pending": False,
            "selected": False,
            "source": None,
            "backend": None,
            "ownership": None,
            "path": None,
            "version": None,
            "size": None,
            "error": "",
            "actual_provider": None,
            "provider_active": False,
            "planned_provider": _planned_provider(deps, name, resolution),
            "policy": resolution,
            "candidates": [],
            "runtime_dependencies": _runtime_links(catalog, name),
            "dependents": _dependent_packages(catalog, name),
            "features": [],
            "components": [],
            "catalog_features": list(catalog_links["features"].get(name, [])),
            "catalog_components": list(catalog_links["components"].get(name, [])),
            "used_by": [],
            "used_by_applied": list(applied_links["usage"].get(name, [])),
            "used_by_staged": list(staged_links["usage"].get(name, [])),
            "policy_incompatible": False,
            "needs_update": name in refresh_names,
            "refresh_reason": None,
            "refresh_label": None,
            "duplicate": False,
            "needs_attention": False,
        }
        records[name] = record
        return record

    catalog_names = (set(catalog.tool_names()) | set(catalog.mason)) & supported_names
    if names is not None:
        catalog_names &= names
    observed = (private_tools.keys() | mason_packages.keys() | unknown_mason
                | shared_records.keys() | actual_states.keys())
    for name in sorted(catalog_names | observed):
        ensure(name)

    def add_candidate(record, source, backend, ownership, version, path,
                      ready=True, active=False, evidence=True, size=None, error="",
                      unverified=False, selected=False):
        if not path:
            return
        installation = _installation_path(runtime, record["name"], backend, path)
        if backend == "Official Release" and source == "shared":
            shared = shared_records.get(record["name"]) or {}
            directory = shared.get("directory")
            if directory:
                try:
                    if Path(path).resolve().is_relative_to(Path(directory).resolve()):
                        installation = directory
                except (OSError, RuntimeError):
                    pass
        candidate = {
            "source": source, "backend": backend, "ownership": ownership,
            "installation": str(installation),
            "version": version, "path": str(path), "ready": bool(ready),
            "active": bool(active), "selected": bool(selected), "evidence": bool(evidence),
            "unverified": bool(unverified),
            "size": size, "error": error,
        }
        for item in record["candidates"]:
            if not (_same_install(item["installation"], installation) or
                    _same_install(item["path"], path)):
                continue
            stronger_owner = (ownership == "renormterm" and item["ownership"] != "renormterm"
                              or bool(ownership and item["ownership"] in (None, "unknown")))
            if active:
                item.update(active=True, ready=bool(ready), path=str(path), error=error)
            if stronger_owner:
                item.update(source=source, backend=backend, ownership=ownership,
                            installation=str(installation))
            if not item["active"]:
                item["ready"] = item["ready"] or bool(ready)
            item["selected"] = item["selected"] or selected
            item["unverified"] = bool(item["unverified"] and unverified)
            if version is not None and (item["version"] is None or active):
                item["version"] = version
            if size is not None:
                item["size"] = size
            item["evidence"] = item["evidence"] or bool(evidence)
            return
        record["candidates"].append(candidate)

    # Observed private releases. A directory alone is not a healthy install.
    for name, item in private_tools.items():
        record = ensure(name)
        path = Path(item["path"])
        size = item.get("size")
        version, error, ready = None, "", False
        try:
            if path.is_file() and os.access(path, os.X_OK):
                version, error = deps.check(name, path)
                ready = not error
            else:
                error = "private executable is missing or not executable"
        except (OSError, RuntimeError, sp.SubprocessError) as failure:
            error = str(failure)
        add_candidate(record, "private", "Official Release", "renormterm",
                      version, item["path"], ready=ready, size=size, error=error)

    # Observed private Mason packages. Unselected packages are checked inside
    # their package directory; ownership requires a matching RenormTerm record.
    for name, item in mason_packages.items():
        record = ensure(name)
        directory = Path(item["path"])
        version = item.get("version")
        owned = deps.mason_owned(name, mason_packages)
        ownership = "renormterm" if owned else "user"
        ready, error = _mason_package_ready(deps, name, directory)
        entry = _mason_package_executable(deps, name, directory)
        add_candidate(record, "private", "Mason", ownership, version,
                      entry or directory, ready=ready, size=item.get("size"), error=error)

    for name in unknown_mason:
        record = ensure(name)
        directory = runtime / "mason/packages" / name
        # Without a Catalog entry or a valid receipt the entry point cannot be
        # verified. Keep the installation evidence but do not claim readiness.
        add_candidate(record, "private", "Mason", "unknown", "unverified",
                      directory, ready=False, unverified=True,
                      size=deps.observed_size(directory),
                      error="Mason package entry is unverified")

    # Observed RenormTerm-owned shared releases.
    for name, item in shared_records.items():
        record = ensure(name)
        directory = Path(item["directory"]) if item.get("directory") else None
        link = app.ENTRY.parent / name
        owned = bool(item["owned"] if "owned" in item else deps.bundle_unchanged(name))
        ownership = "renormterm" if owned else "unknown"
        version, error, ready = None, "", False
        if link.is_file() and os.access(link, os.X_OK):
            try:
                version, error = deps.check(name, link)
                ready = not error
            except (OSError, RuntimeError, sp.SubprocessError) as failure:
                error = str(failure)
        else:
            error = "shared executable is missing or not executable"
        evidence_path = (link if (link.exists() or link.is_symlink())
                         else directory)
        add_candidate(record, "shared", item.get("backend") or "Official Release",
                      ownership, version, evidence_path,
                      ready=ready, size=item.get("size"), error=error)

    # Actual runtime selection for non-Mason tools. This is the only source of
    # the active provider; target policy is not consulted here.
    for name, state in actual_states.items():
        if name in deps.mason:
            continue
        record = ensure(name)
        ready = bool(state.get("compatible"))
        error = state.get("error") or ""
        active = name in applied_required
        if (ready and active and (runtime / "commands").is_dir()
                and not renorm_deps.command_matches(runtime, name, choices[name])):
            ready, error = False, "selected command wrapper is missing or changed"
        record["selected"] = True
        add_candidate(record, state.get("source"), state.get("backend"),
                      state.get("ownership"), state.get("version"),
                      state.get("path"), ready=ready, active=active,
                      selected=True, size=state.get("size"), error=error)

    # Required-tool discovery may know about additional compatible providers
    # that are not the active runtime selection. Keep them as candidates only.
    for entry in report.get("tools", []):
        if names is not None and entry["name"] not in names:
            continue
        record = ensure(entry["name"])
        for candidate in entry.get("candidates", []):
            add_candidate(record, candidate.get("source"), candidate.get("backend"),
                          candidate.get("ownership"), candidate.get("version"),
                          candidate.get("path"), ready=True, active=False)

    # Actual Mason selection and both available Mason providers.
    for name, state in mason_states.items():
        record = ensure(name)
        owned = deps.mason_owned(name, mason_packages)
        ownership = "renormterm" if owned else "user"
        private_version = None
        chosen_path = choices.get(name)
        selected_external = bool(chosen_path and Path(chosen_path).is_absolute()
                                 and not Path(chosen_path).is_relative_to(runtime))
        if state:
            if state.get("private"):
                try:
                    private_version = deps.mason_version(
                        name, state["private"], private=True)
                except (OSError, RuntimeError):
                    private_version = None
        if name in mason_selection:
            record["selected"] = True
            if state and state.get("private"):
                try:
                    _version, ready = deps._mason_probe(name, state["private"])
                except (OSError, RuntimeError, sp.SubprocessError):
                    ready = False
                add_candidate(record, "private", "Mason", ownership,
                              private_version, state["private"], ready=ready,
                              active=bool(name in applied_required and not selected_external),
                              selected=not selected_external, size=record.get("size"),
                              error="" if ready else "private Mason executable is not ready")
            else:
                package = mason_packages.get(name)
                add_candidate(record, "private", "Mason", ownership,
                              private_version,
                              package["path"] if package else None,
                              ready=False, active=bool(name in applied_required and not selected_external),
                              selected=not selected_external,
                              error="selected private Mason executable is missing")
        selected_path = choices.get(name)
        if selected_path:
            path = Path(selected_path)
            if not path.is_absolute():
                path = runtime / path
            if not path.is_relative_to(runtime):
                ready = False
                error = "selected shared Mason executable is missing or not executable"
                version = None
                try:
                    if path.is_file() and os.access(path, os.X_OK):
                        version, ready = deps.external_mason_probe(name, path)
                        error = "" if ready else "shared Mason executable is not compatible"
                        if name == "clangd" and ready and not renorm_deps.command_matches(runtime, name, str(path)):
                            ready, error = False, "selected clangd command wrapper is missing or changed"
                except (OSError, RuntimeError, sp.SubprocessError) as failure:
                    error = str(failure)
                record["selected"] = True
                add_candidate(record, "shared", "External", "user", version, path,
                              ready=ready, active=bool(name in applied_required),
                              selected=True, error=error)
        for path, version in deps.mason_external_candidates(name):
            add_candidate(record, "shared", "External", "user", version,
                          path, ready=True, active=False)

    # Required tools already contributed their candidates through the status report.
    # Inspect disabled tools too, even when a private or owned copy is known.
    for name, record in list(records.items()):
        if (name in deps.mason or name in deps.libraries or not record["supported"]
                or name in context.required_names):
            continue
        try:
            candidates = deps.candidate_states(name)
        except (OSError, RuntimeError, sp.SubprocessError):
            candidates = []
        for candidate in candidates:
            add_candidate(record, candidate.get("source"), candidate.get("backend"),
                          candidate.get("ownership"), candidate.get("version"),
                          candidate.get("path"), ready=True, active=False,
                          size=candidate.get("size"))

    for record in records.values():
        name = record["name"]
        resolution = record["policy"]
        record["applied_required"] = bool(name in applied_required and record["supported"])
        record["staged_required"] = bool(name in staged_required and record["supported"])
        required = record["applied_required"] or record["staged_required"]
        candidates = record["candidates"]
        active = [item for item in candidates if item["active"]]
        healthy = [item for item in candidates if item["ready"]]
        healthy_active = [item for item in active if item["ready"]]
        broken_active = [item for item in active if not item["ready"]]
        unverified = [item for item in candidates if item.get("unverified")]
        broken_other = [item for item in candidates
                        if not item["active"] and not item["ready"]
                        and not item.get("unverified")]
        record["active_candidate"] = active[0] if active else None
        record["duplicate"] = len(candidates) > 1
        record["evidence"] = bool(candidates)
        record["installed"] = bool(healthy)
        record["unverified"] = bool(unverified and not healthy)
        record["damaged"] = bool(broken_active or (broken_other and not healthy_active))
        record["compatible"] = bool(record["installed"] and not record["damaged"])
        record["missing"] = bool(record["staged_required"] and not record["installed"]
                                 and not record["damaged"])
        record["unused"] = bool(record["installed"] and not record["staged_required"])
        record["retained"] = bool(name in catalog.retained_tools(active_config))
        record["retained_applied"] = bool(name in catalog.retained_tools(base_config))
        previously_selected = [item for item in candidates if item["selected"]]
        preferred = next(iter(healthy_active or active or previously_selected or healthy or candidates), None)
        if preferred is not None:
            record["source"] = preferred["source"]
            record["backend"] = preferred["backend"]
            record["ownership"] = preferred["ownership"]
            record["path"] = preferred["path"]
            record["version"] = preferred["version"]
            if preferred.get("size") is not None:
                record["size"] = preferred["size"]
            record["error"] = preferred.get("error") or ""
            record["provider_active"] = bool(preferred["active"])
            record["actual_provider"] = preferred["source"] if preferred["active"] else None
        record["policy_incompatible"] = bool(
            resolution["explicit"] and resolution["configured"] in ("shared", "private")
            and not resolution["capabilities"].get(resolution["configured"]))
        record["policy_satisfied"] = False
        if record["installed"] and not record["damaged"]:
            effective = resolution["effective"]
            if effective in ("shared", "private"):
                # Shared policy accepts any compatible shared provider.  A
                # distro package is reported as "system" for ownership, but it
                # is still the shared tool the installer deliberately reused.
                record["policy_satisfied"] = any(
                    (item["source"] == effective
                     or (effective == "shared" and item["source"] == "system"))
                    and item["ready"] and item["active"]
                    for item in candidates)
            elif effective == "manual":
                record["policy_satisfied"] = True
            else:
                record["policy_satisfied"] = bool(preferred and preferred["ready"])
        record["policy_pending"] = bool(record["installed"]
                                        and record["staged_required"]
                                        and not record["policy_satisfied"]
                                        and not record["policy_incompatible"])
        if record["needs_update"] and name in refresh_names:
            shared = name in refresh_shared
            try:
                reason = update_reason(app, name, shared=shared, deps=deps,
                                       installed=record["version"])
            except (OSError, RuntimeError, sp.SubprocessError):
                reason = None
            record["refresh_reason"] = reason
            record["refresh_label"] = update_change_label(reason) if reason else "Refresh needed"
        record["needs_attention"] = bool(record["missing"] or record["damaged"]
                                         or record["policy_incompatible"]
                                         or record["policy_pending"]
                                         or record["needs_update"]
                                         or record["unverified"])
        record["features"] = _merge_links(applied_links["features"].get(name, []),
                                          staged_links["features"].get(name, []))
        record["components"] = _merge_links(applied_links["components"].get(name, []),
                                            staged_links["components"].get(name, []))
        usage = list(record["used_by_staged"])
        usage.extend(label + " (current)" for label in record["used_by_applied"]
                     if label not in record["used_by_staged"])
        usage = [label + (" (staged)" if label not in record["used_by_applied"]
                          and label in record["used_by_staged"] else "")
                 for label in usage]
        record["used_by"] = usage
        record["usage"] = {"applied": record["used_by_applied"],
                           "staged": record["used_by_staged"]}
        if record["damaged"]:
            record["status"] = "damaged"
        elif record["missing"]:
            record["status"] = "missing"
        elif record["policy_incompatible"] or record["policy_pending"]:
            record["status"] = "policy"
        elif record["needs_update"]:
            record["status"] = "update"
        elif record["unverified"]:
            record["status"] = "unverified"
        elif record["unused"]:
            record["status"] = "unused"
        elif record["installed"]:
            record["status"] = "installed"
        else:
            record["status"] = "not-installed"
        record["status_label"] = {
            "not-installed": "Not Installed", "damaged": "Damaged",
            "missing": "Missing", "policy": "Policy issue",
            "update": "Refresh needed", "unused": "Unused",
            "unverified": "Manual / unverified",
            "installed": "Installed",
        }[record["status"]]
        record["retained_manual"] = bool(
            (record["installed"] or record["unverified"]) and record["backend"] == "Mason"
            and record["ownership"] in ("user", "unknown") and not required)
        if record["retained_manual"] and not required:
            record["status_label"] = "Manual / unverified"
        record["search_text"] = " ".join([
            name, record["label"], record["category"], record["status_label"],
            record["policy"]["effective"], record["policy"]["configured"],
            record["source"] or "", record["backend"] or "",
            record["actual_provider"] or "", record["planned_provider"] or "",
            record["refresh_label"] or "",
            *record["used_by"],
            *(feature["name"] for feature in record["features"]),
            *(component["label"] for component in record["components"]),
            *(feature["name"] for feature in record["catalog_features"]),
            *(component["label"] for component in record["catalog_components"]),
            *record["runtime_dependencies"], *record["dependents"],
        ]).lower()

    packages = sorted(records.values(), key=lambda item: (item["label"].lower(), item["name"]))
    return {
        "platform": platform,
        "packages": packages,
        "by_name": records,
        "duplicates": [{"name": item["name"], "candidates": item["candidates"]}
                       for item in packages if item["duplicate"]],
        "summary": {
            "total": len(packages),
            "installed": sum(1 for item in packages if item["installed"]),
            "missing": sum(1 for item in packages if item["missing"]),
            "not_installed": sum(1 for item in packages
                                 if item["status"] == "not-installed"),
            "unused": sum(1 for item in packages if item["unused"]),
            "attention": sum(1 for item in packages if item["needs_attention"]),
            "retained": sum(1 for item in packages if item.get("retained")),
        },
        "applied_required": sorted(applied_required),
        "staged_required": sorted(staged_required),
        "retained": sorted(catalog.retained_tools(active_config)),
    }


def _merge_links(applied, staged):
    applied_keys = {item.get("id") or item.get("label") for item in applied}
    result = [dict(item, staged=False) for item in applied]
    result.extend(dict(item, staged=True) for item in staged
                  if (item.get("id") or item.get("label")) not in applied_keys)
    return result



def status(app, config=None, context=None):
    """Return the dependency inventory shared by ``renorm manage deps`` and the Manager.

    ``config`` may be a staged target configuration. Runtime installation and
    ownership evidence still comes from the real environment; only the set of
    tools that are planned to be required is taken from the staged config.
    """
    if context is not None:
        return _status_with_duplicates(context)
    deps = renorm_deps.Dependencies(app)
    with deps.observation():
        return _status_with_duplicates(Context(app, config, deps=deps))


def _status_with_duplicates(context, *, include_python=True):
    report = _status(context, include_python=include_python)
    names = context.required | set(context.deps.private_tools())
    duplicates = _inventory(context, context.config, report, names=names)["duplicates"]
    report["duplicates"] = duplicates
    names = {item["name"] for item in duplicates}
    for item in report["tools"]:
        item["duplicate"] = item["name"] in names
    return report


def _status(context, *, include_python=True):
    app = context.app
    selected, _ = context.deps.scan(context.choices, quiet=True,
                                    names=sorted(context.required_names),
                                    policies=context.selection_policies())
    states = context.deps.selected_state(selected)
    installed, mason = context.installed()
    inventory = context.inventory()
    tools = []
    for name in sorted(context.required_names):
        state = states.get(name)
        entry = {
            "name": name,
            "label": context.deps.mason.get(name, {}).get("label", name),
            "required": True,
            "policy": context.policy(name)["effective"],
            "used_by": _used_by(context, name),
            "installed": name in installed and state is not None,
            "candidates": inventory.get(name, {}).get("candidates", []),
        }
        if state is not None:
            entry.update({key: _json(value) for key, value in state.items()
                          if key not in ("name", "label")})
            if "size" not in entry:
                path = Path(entry["path"])
                if path.is_relative_to(app.RUNTIME_DATA / "tools"):
                    entry["size"] = context.deps.observed_size(
                        app.RUNTIME_DATA / "tools" / path.relative_to(app.RUNTIME_DATA / "tools").parts[0])
        tools.append(entry)

    unused_private = []
    for name, info in sorted(context.deps.private_tools(with_size=True).items()):
        if name in context.required:
            continue
        unused_private.append({"name": name, "path": info["path"],
                               "size": info["size"], "source": "private",
                               "backend": "Official Release", "ownership": "renormterm"})

    packages = context.deps.mason_receipts(with_size=True)
    managed_unused, manual = [], []
    for name, package in sorted(packages.items()):
        if name in context.required_mason:
            continue
        item = {"name": name, "path": package["path"], "version": package["version"],
                "size": package["size"], "source": "private", "backend": "Mason",
                "package_source": package.get("source")}
        if context.deps.mason_owned(name, packages):
            item["ownership"] = "renormterm"
            managed_unused.append(item)
        else:
            item["ownership"] = "user"
            manual.append(item)
    for name in context.deps.mason_unknown():
        if name in context.required_mason:
            continue
        path = app.RUNTIME_DATA / "mason/packages" / name
        manual.append({"name": name, "path": str(path), "version": "unverified",
                       "size": context.deps.observed_size(path), "source": "private", "backend": "Mason",
                       "ownership": "unknown", "package_source": None})

    shared = []
    for name in sorted(context.deps.records.get("files", {})):
        bundle = context.deps.records["files"][name]
        directory = Path(bundle["directory"]) if bundle.get("directory") else None
        legacy = bool(directory and directory == context.deps.legacy_shared_destination(name))
        owned = context.deps.bundle_unchanged(name)
        shared.append({
            "name": name,
            "directory": str(directory) if directory else "",
            "target": str(context.deps.shared_destination(name)),
            "legacy": legacy,
            "relocatable": bool(legacy and owned and name in context.deps.releases),
            "size": context.deps.observed_size(directory) if directory else 0,
            "source": "shared",
            "backend": "Official Release",
            "ownership": "renormterm",
            "owned": owned,
            "pin": bundle.get("sha256"),
            "pin_current": context.deps.releases.get(name, {}).get("sha256"),
        })

    missing = {name for name in context.required_names if name not in installed}
    for package, library in context.deps.libraries.items():
        try:
            ctypes.CDLL(library)
        except OSError:
            missing.add(package)
    missing = sorted(missing)
    missing_mason = []
    required_mason = []
    for name in sorted(context.required_mason):
        state = mason.get(name) or context.deps.mason_state(name)
        private = bool(state["private"])
        shared_state = bool(state["shared"])
        if not (private or shared_state):
            missing_mason.append(name)
        required_mason.append({
            "name": name, "label": state["label"],
            "policy": context.policy(name)["effective"],
            "installed": private or shared_state,
            "source": "private" if private else "shared" if shared_state else None,
            "backend": "Mason" if private else "External" if shared_state else None,
            "ownership": ("renormterm" if private and context.deps.mason_owned(name, packages)
                          else "user" if private or shared_state else None),
            "path": str(state["private"] or state["shared"] or ""),
            "version": state["version"],
            "compatible": private or shared_state,
            "used_by": _used_by(context, name),
            "size": (context.deps.observed_size(app.RUNTIME_DATA / "mason/packages" / name)
                     if private else None),
        })

    report = {
        "configuration": {
            "path": str(renorm_config.config_path(app)),
            "source": context.config_source,
            "preset": context.config.get("preset", "custom"),
            "features": sorted(context.catalog.enabled_features(context.config)),
            "components": [f"{language}.{role}" for language, roles in sorted(
                context.catalog.enabled_components(context.config).items())
                for role in sorted(roles)],
            "policy": context.config.get("dependencies", {}),
        },
        "tools": tools,
        "missing": missing,
        "missing_mason": missing_mason,
        "unused_private": unused_private,
        "mason": {"required": sorted(context.required_mason),
                  "required_detail": required_mason,
                  "managed_unused": managed_unused, "manual": manual},
        "shared": shared,
    }
    if include_python:
        report["python"] = python_status(app, context.config)
    report["update"] = {
        "refresh_private": sorted(name for name in context.deps.release_refresh_names(context.choices)
                                  if name in context.required_names),
        "refresh_shared": sorted(context.deps.shared_refresh_names(context.required_names, context.choices)),
    }
    return _json(report)


def _workspace_registry(manager):
    """Read the existing workspace registry without creating another one."""
    store = getattr(manager, "store", None)
    if store is None:
        return {}
    index = Path(store) / "index.json"
    try:
        data = json.loads(index.read_text())
    except (OSError, ValueError):
        return {}
    workspaces = data.get("workspaces") if isinstance(data, dict) else None
    if not isinstance(workspaces, dict):
        return {}
    result = {}
    for session, record in workspaces.items():
        path = record.get("path") if isinstance(record, dict) else None
        if isinstance(path, str) and path:
            result[session] = path
    return result


def _display_project_path(app, value):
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


def _session_labels(app, manager, sessions):
    registry = _workspace_registry(manager)
    try:
        origin = manager.origin()
    except (OSError, RuntimeError, AttributeError):
        origin = None
    labels, details = [], []
    for session in sessions:
        path = registry.get(session)
        current = bool(origin and session == origin)
        if path:
            label = _display_project_path(app, path)
            if current:
                label += " (Current)"
        else:
            label = session
        labels.append(label)
        details.append({"session": session, "path": path,
                        "display": _display_project_path(app, path) if path else None,
                        "current": current})
    return labels, details


def activity(app):
    """Describe running components without changing them."""
    manager = app.manager()
    result = {"sessions": [], "terminals": [], "previews": [],
              "workspaces": [], "unknown": False}
    try:
        if manager.socket.parent.exists():
            sessions = manager.zellij_sessions(make_runtime=False)
        else:
            sessions = {}
    except (OSError, RuntimeError, sp.SubprocessError):
        sessions = None
    if sessions is None:
        result["unknown"] = True
    else:
        result["sessions"] = sorted(name for name, live in sessions.items() if live)
        _labels, result["workspaces"] = _session_labels(
            app, manager, result["sessions"])
    if manager.store.exists():
        try:
            result["terminals"] = [row["id"] for row in manager.terminals()
                                   if row["task"] != "Saved"]
        except (OSError, RuntimeError, sp.SubprocessError):
            result["unknown"] = True
    if app.host.MANAGED:
        try:
            if manager.scope("backend") != set():
                result["terminals"].append("private backend")
        except (OSError, RuntimeError, sp.SubprocessError):
            result["unknown"] = True
    previews = [app.CACHE / "preview"]
    workspaces = app.CACHE / "workspaces"
    if workspaces.is_dir() and not workspaces.is_symlink():
        try:
            previews.extend(path / "preview" for path in workspaces.iterdir()
                            if path.name.startswith(app.APP + "-") and not path.is_symlink())
        except OSError:
            pass
    for preview in previews:
        if not preview.is_dir() or preview.is_symlink():
            continue
        try:
            entries = list(preview.iterdir())
        except OSError:
            continue
        for path in entries:
            if path.name.isdecimal() and not app.host.preview_ended(path.name):
                result["previews"].append(str(path))
    return result


def _active(activity_result, include_previews=True):
    return bool(activity_result["sessions"] or activity_result["terminals"]
                or activity_result["unknown"]
                or (include_previews and activity_result["previews"]))


def _activity_message(activity_result):
    parts = []
    workspaces = activity_result.get("workspaces") or []
    if workspaces:
        labels = []
        for item in workspaces:
            path = item.get("path")
            if path:
                label = item.get("display") or path
                if item.get("current") and not label.endswith(" (Current)"):
                    label += " (Current)"
            else:
                label = item.get("session")
            labels.append(label)
        parts.append("workspaces: " + ", ".join(labels))
    known = {item.get("session") for item in workspaces if item.get("path")}
    unresolved = [name for name in activity_result["sessions"] if name not in known]
    if unresolved:
        parts.append("sessions: " + ", ".join(unresolved))
    if activity_result["terminals"]:
        parts.append("terminals: " + ", ".join(activity_result["terminals"]))
    if activity_result["previews"]:
        parts.append("previews: " + str(len(activity_result["previews"])))
    if activity_result["unknown"]:
        parts.append("unverified process state")
    return "; ".join(parts)


def installed_mason_selection(app):
    """Return the active private Mason selection, or None for legacy runtimes."""
    return renorm_deps.Dependencies(app).mason_selection()


def current_mason_selection(context):
    """Reuse the active selection so migrations never install a missing optional tool."""
    selected = installed_mason_selection(context.app)
    if selected is not None:
        return selected
    result = []
    for name in sorted(context.required_mason):
        state = context.deps.mason_state(name)
        if state["private"]:
            result.append(name)
    return result


def _version_number(value):
    text = str(value or "").strip()
    if not text or text.lower() in ("unavailable", "unknown", "not installed", "unverified"):
        return "Unknown"
    match = re.search(r"(?<![\d.])(\d+\.\d+(?:\.\d+)?(?:[-+][0-9A-Za-z.-]+)?)", text)
    return match.group(1) if match else text.splitlines()[0][:24]


def _release_version(deps, name):
    release = deps.releases.get(name) or {}
    match = re.search(r"(?:/|@|v)(\d+\.\d+(?:\.\d+)?)", release.get("url", ""))
    return match.group(1) if match else "Unknown"


def _installed_version(deps, app, name, shared=False):
    try:
        if shared:
            path = app.ENTRY.parent / name
        else:
            selected = (deps.saved().get("selected") or {}).get(name)
            if not selected:
                return "Unknown"
            path = Path(selected)
            if not path.is_absolute():
                path = app.RUNTIME_DATA / path
        version, error = deps.check(name, path)
        return _version_number(version) if not error else "Unknown"
    except (OSError, RuntimeError, sp.SubprocessError):
        return "Unknown"


def update_reason(app, name, shared=False, deps=None, installed=None):
    """Explain why one installed private or owned shared release needs a refresh."""
    deps = deps or renorm_deps.Dependencies(app)
    release = deps.releases.get(name) or {}
    target_pin = release.get("sha256")
    saved = deps.saved()
    if shared:
        bundle = (deps.records.get("files") or {}).get(name) or {}
        old_pin = bundle.get("sha256")
    else:
        old_pin = (saved.get("releases") or {}).get(name)
    if installed is None:
        installed = _installed_version(deps, app, name, shared)
    else:
        installed = _version_number(installed)
    target = _release_version(deps, name)
    if not shared:
        selected = (saved.get("selected") or {}).get(name)
        verified = (saved.get("verified") or {}).get(name)
        if selected and verified:
            path = Path(selected)
            if not path.is_absolute():
                path = app.RUNTIME_DATA / path
            try:
                if path.is_file() and not renorm_deps.signature_matches(path, verified):
                    return "Content changed: redeploy"
            except OSError:
                pass
    if not old_pin:
        return "Missing pin: redeploy"
    if old_pin != target_pin:
        return "Archive pin changed"
    if installed != "Unknown" and target != "Unknown" and installed != target:
        return "Version change"
    if installed == "Unknown":
        return "Version unknown: redeploy"
    return "Redeploy (same pin)"


def update_change_label(reason):
    return {
        "Version change": "Version update",
        "Archive pin changed": "Archive refresh",
        "Missing pin: redeploy": "Redeploy",
        "Redeploy (same pin)": "Redeploy",
        "Content changed: redeploy": "Modified content",
        "Version unknown: redeploy": "Version unknown",
    }.get(reason, "Review")


def print_update_plan(app, plan):
    """Print the reviewed update plan used by the CLI and Manager."""
    deps = renorm_deps.Dependencies(app)
    private = list(plan.get("refresh_private", []))
    shared = list(plan.get("refresh_shared", []))
    if private or shared:
        print("Update plan:")
        for name in private:
            reason = update_reason(app, name, deps=deps)
            print(f"Refresh {name}: {update_change_label(reason)} "
                  f"({_installed_version(deps, app, name)} -> {_release_version(deps, name)})")
        for name in shared:
            reason = update_reason(app, name, shared=True, deps=deps)
            print(f"Refresh shared {name}: {update_change_label(reason)} "
                  f"({_installed_version(deps, app, name, shared=True)} -> "
                  f"{_release_version(deps, name)})")
    else:
        print("No installed components need a refresh.")
    if plan.get("plugins_sync"):
        print("Plugin/Mason synchronization: required")
        if plan.get("mason_selection"):
            print("Private Mason selection: " + ", ".join(plan["mason_selection"]))
        if plan.get("mason_install"):
            print("Mason tools not installed (update keeps them missing): "
                  + ", ".join(plan["mason_install"]))
        if plan.get("mason_shared"):
            print("Shared Mason providers: " + ", ".join(plan["mason_shared"]))
    for issue in plan.get("provider_issues", []):
        print(f"Provider {issue['name']}: {issue['reason']} (policy {issue['policy']})")
    for name in plan.get("missing_core", []):
        print("Missing core tool: " + name + " (run install to repair)")
    if plan.get("missing_optional"):
        print("Missing enabled tools (update keeps them missing; install explicitly): "
              + ", ".join(plan["missing_optional"]))
    for message in plan.get("blocked", []):
        print("Blocked: " + message)


def locked_update_blockers(app):
    """Return reasons a locked runtime update cannot proceed."""
    try:
        current = app.manifest() if hasattr(app, "manifest") else {}
        deployment = renorm_deployment.inspect(app, current)
        renorm_deployment.check_install(app, current, deployment)
        if deployment["kind"] == "artifact":
            return []
        renorm_deployment.revision_info(app, deployment, strict=True, display=False)
        status = renorm_deployment.git(app.ROOT, "status", "--porcelain")
    except (OSError, RuntimeError, sp.SubprocessError) as error:
        return [str(error)]
    return ["Commit local changes before applying a locked update."] if status.strip() else []


def plan_update(app, only=None):
    deps = renorm_deps.Dependencies(app)
    with deps.observation():
        return _plan_update(Context(app, deps=deps), only)


def _plan_update(context, only):
    app = context.app
    installed, _ = context.installed()
    missing_core = sorted(name for name in context.required_names - installed
                          if name in context.catalog.core)
    missing_core += sorted(name for name in context.required_mason - installed
                           if name in context.catalog.core)
    for package, library in context.deps.libraries.items():
        try:
            ctypes.CDLL(library)
        except OSError:
            missing_core.append(package)
    missing_core = sorted(set(missing_core))
    missing_optional = sorted((context.required_names | context.required_mason) - installed
                              - set(missing_core))
    refresh_private = sorted(name for name in context.deps.release_refresh_names(context.choices)
                             if name in context.required_names)
    refresh_shared = sorted(context.deps.shared_refresh_names(
        context.required_names, context.choices))
    providers = {name: context.deps.mason_provider(
        name, context.deps.effective_policy(context.config, name), stable=True)
        for name in context.required_mason}
    selection = context.deps.mason_selection()
    if selection is None:
        selection = sorted(name for name, provider in providers.items()
                           if provider["provider"] == "private")
    mason_install = sorted(name for name, provider in providers.items()
                           if provider["provider"] == "mason")
    mason_shared = sorted(name for name, provider in providers.items()
                          if provider["provider"] == "shared")
    provider_issues = [{"name": name, "policy": provider["policy"], "reason": provider["reason"]}
                       for name, provider in sorted(providers.items()) if provider.get("reason")]
    stamp = app.RUNTIME_DATA / ".locks"
    try:
        expected_lock = app.lock_hash(selection)
        plugins_sync = not stamp.is_file() or stamp.read_text() != expected_lock
    except (OSError, AttributeError):
        plugins_sync = True
    running = activity(app)
    blocked = list(locked_update_blockers(app))
    if refresh_shared and _active(running):
        blocked.append("Close running RenormTerm work before replacing shared releases: "
                       + _activity_message(running))
    if only is not None:
        chosen = set(only)
        unknown = chosen - set(refresh_private) - set(refresh_shared)
        if unknown:
            raise RuntimeError("Cannot update: " + ", ".join(sorted(unknown)))
        refresh_private = [name for name in refresh_private if name in chosen]
        refresh_shared = [name for name in refresh_shared if name in chosen]
    versions, reasons = {}, {}
    for source, names in (("private", refresh_private), ("shared", refresh_shared)):
        shared = source == "shared"
        versions[source] = {name: _installed_version(context.deps, app, name, shared)
                            for name in names}
        reasons[source] = {name: update_reason(app, name, shared, deps=context.deps,
                                                installed=versions[source][name]) for name in names}
    return _json({
        "kind": "update",
        "refresh_private": refresh_private,
        "refresh_shared": refresh_shared,
        "reasons": reasons,
        "versions": versions,
        "missing_core": missing_core,
        "missing_optional": missing_optional,
        "mason_selection": selection,
        "mason_install": mason_install,
        "mason_shared": mason_shared,
        "provider_issues": provider_issues,
        "plugins_sync": plugins_sync,
        "blocked": blocked,
        "running": running,
        "selected": sorted(only) if only is not None else [],
    })


def update(app, options, plan=None, only=None):
    """Selective update: refresh installed, enabled components only."""
    plan = plan or plan_update(app, only=only)
    if getattr(options, "dry_run", False):
        print_update_plan(app, plan)
        return 1 if plan["blocked"] or plan["missing_core"] else 0
    if plan["blocked"]:
        raise RuntimeError(plan["blocked"][0])
    if plan["missing_core"]:
        raise RuntimeError("Core dependencies are missing: " + ", ".join(plan["missing_core"])
                           + ". Run renorm manage install to repair the runtime")
    local = bool(getattr(options, "local", False))
    private = plan["refresh_private"]
    shared = plan["refresh_shared"]
    if only is not None:
        chosen = set(only)
        unknown = chosen - set(private) - set(shared)
        if unknown:
            raise RuntimeError("Cannot update: " + ", ".join(sorted(unknown)))
        private = [name for name in private if name in chosen]
        shared = [name for name in shared if name in chosen]
    return app.install(options, refresh=[] if local else private,
                       refresh_shared=[] if local else shared)


def install(app, options):
    if getattr(options, "update", False):
        return update(app, options)
    if getattr(options, "prune_unused_private", False) and not getattr(options, "dry_run", False):
        running = activity(app)
        if _active(running):
            raise RuntimeError("Close running RenormTerm work before pruning private dependencies: "
                               + _activity_message(running))
    return app.install(options)


def prune_plan(deps, required, required_mason):
    """Return unused owned private releases, unused managed Mason packages, and manual packages."""
    tools = deps.private_tools()
    packages = deps.mason_receipts()
    private = sorted(name for name in tools if name not in required)
    mason = sorted(name for name in packages
                   if name not in required_mason and deps.mason_owned(name, packages))
    manual = {name for name in packages
              if name not in required_mason and not deps.mason_owned(name, packages)}
    manual.update(name for name in deps.mason_unknown() if name not in required_mason)
    return private, mason, sorted(manual)


def _migration_candidates(context, name):
    entry = context.deps.inventory([name]).get(name, {})
    return entry.get("candidates", [])


def _config_copy(config):
    return json.loads(json.dumps(config))


def _config_digest_value(snapshot):
    return None if snapshot is None else hashlib.sha256(snapshot).hexdigest()


def _install_options(config, *, update=False, local=False, dry_run=False,
                     expected_config=None, prune=False, archives=None, pilot=False,
                     repair=(), install_token=None):
    """Build the same option shape used by the CLI and Manager installs."""
    options = SimpleNamespace(
        config_data=_config_copy(config), update=update, local=local,
        dry_run=dry_run, archives=archives, mode=None, dep=[],
        preset=config.get("preset", "custom"), feature=[], language=[],
        component=[], pilot=pilot, prune_unused_private=bool(prune),
        full_scan=True, repair=sorted(set(repair or ())),
        install_token=install_token,
    )
    if expected_config is not None:
        options.expected_config = expected_config
    return options


def _capture_install(app, options, refresh=(), refresh_shared=()):
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        app.install(options, refresh=refresh, refresh_shared=refresh_shared)
    return "\n".join(line.rstrip() for line in buffer.getvalue().splitlines()).strip()


def _provider_from_method(method):
    if method in ("private", "mason"):
        return "private"
    if method in ("shared", "shared-refresh", "brew", "apt"):
        return "shared"
    return None


def _plan_providers(options):
    """Return the provider decisions of the real dry-run install plan."""
    providers = {}
    for name, encoded in (getattr(options, "plan_selected", None) or {}).items():
        path = Path(encoded)
        providers[name] = "private" if not path.is_absolute() else "shared"
    for name, method in (getattr(options, "plan_actions", None) or {}).items():
        provider = _provider_from_method(method)
        if provider:
            providers[name] = provider
    return providers


def package_provider_plan(app, config):
    """Return target providers from the real installer plan, or an error."""
    options = _install_options(config, dry_run=True)
    try:
        _capture_install(app, options)
    except (OSError, RuntimeError, sp.SubprocessError):
        return {}, getattr(options, "plan_blockers", None) or []
    return _plan_providers(options), list(getattr(options, "plan_blockers", []) or [])


def _runtime_dependents(catalog, names):
    """Return every Mason package that transitively declares one of ``names``."""
    result, pending = set(), list(names)
    while pending:
        current = pending.pop()
        for package, info in catalog.mason.items():
            if current in info.get("runtime", []) and package not in result:
                result.add(package)
                pending.append(package)
    return result


def _link_items(links, names):
    features, components = {}, {}
    for name in names:
        for item in links.get("features", {}).get(name, []):
            features[item["id"]] = item
        for item in links.get("components", {}).get(name, []):
            components[(item["language"], item["role"])] = item
    return features, components


def _config_changes(base, staged):
    features, components, retention, policies = [], [], [], []
    for identifier, feature in ((staged.get("features") or {})).items():
        before = bool((base.get("features") or {}).get(identifier))
        after = bool(feature)
        if before != after:
            features.append({"id": identifier, "name": identifier,
                             "before": before, "after": after})
    for identifier, roles in (staged.get("languages") or {}).items():
        for role, after in roles.items():
            before = bool(((base.get("languages") or {}).get(identifier) or {}).get(role))
            if before != bool(after):
                components.append({"language": identifier, "role": role,
                                   "before": before, "after": bool(after)})
    base_retained = set(base.get("retain") or ())
    staged_retained = set(staged.get("retain") or ())
    for name in sorted(base_retained | staged_retained):
        if (name in base_retained) != (name in staged_retained):
            retention.append({"name": name, "before": name in base_retained,
                              "after": name in staged_retained})
    base_overrides = (base.get("dependencies") or {}).get("overrides") or {}
    staged_overrides = (staged.get("dependencies") or {}).get("overrides") or {}
    for name in sorted(set(base_overrides) | set(staged_overrides)):
        before = base_overrides.get(name)
        after = staged_overrides.get(name)
        if before != after:
            policies.append({"name": name, "before": before, "after": after})
    return {"features": features, "components": components,
            "retention": retention, "policies": policies}


def package_installation(candidate):
    return {"source": candidate["source"], "backend": candidate["backend"],
            "installation": candidate.get("installation", candidate.get("path"))}


def _candidate_matches_path(candidate, path):
    if _same_install(candidate.get("path"), path):
        return True
    try:
        return Path(path).resolve().is_relative_to(Path(candidate["installation"]).resolve())
    except (OSError, RuntimeError):
        return False


def _installation_identity(candidate):
    try:
        path = Path(candidate["path"])
        info = path.lstat()
        return {"device": info.st_dev, "inode": info.st_ino,
                "mode": info.st_mode, "mtime": info.st_mtime_ns,
                "file": renorm_deps.signature(path) if path.is_file() else None}
    except (OSError, RuntimeError):
        return None


def _package_classification(app, record, deps, private_tools, mason_packages,
                            unknown_mason):
    """Classify how one observed installation can be removed."""
    name = record["name"]
    backend = record.get("backend")
    source = record.get("source")
    ownership = record.get("ownership")
    if backend == "Mason":
        if name in mason_packages:
            package = mason_packages[name]
            return {"kind": "mason", "name": name, "path": package["path"],
                    "version": package.get("version"),
                    "size": package.get("size"),
                    "receipt_sha256": package.get("receipt_sha256"),
                    "ownership": ("renormterm" if ownership == "renormterm" else "user"),
                    "manual": ownership != "renormterm"}
        if name in unknown_mason:
            path = app.RUNTIME_DATA / "mason/packages" / name
            return {"kind": "mason", "name": name, "path": str(path),
                    "version": "unverified", "size": _size(path),
                    "receipt_sha256": None, "ownership": "unknown", "manual": True}
        return {"kind": "external", "name": name}
    if source == "private":
        if ownership == "renormterm" and name in private_tools:
            directory = private_tools[name]["directory"]
            return {"kind": "private", "name": name, "path": directory,
                    "version": record.get("version"), "size": record.get("size"),
                    "ownership": "renormterm", "manual": False}
        return {"kind": "external", "name": name}
    if source == "shared":
        bundle = (deps.records.get("files") or {}).get(name)
        if (ownership == "renormterm" and bundle and deps.bundle_unchanged(name)):
            return {"kind": "shared", "name": name,
                    "path": bundle.get("directory"),
                    "link": str(app.ENTRY.parent / name),
                    "size": _size(Path(bundle.get("directory", ""))) if bundle.get("directory") else 0,
                    "ownership": "renormterm", "manual": False}
        return {"kind": "external", "name": name}
    return {"kind": "external", "name": name}


def plan_package_uninstall(app, name, config=None, switch=None, resolve=False, installation=None):
    """Plan removing or replacing one logical package and its real dependents.

    The plan never removes a package that the resulting configuration still
    requires. Automatic cleanup semantics are not changed: this explicit plan
    only runs after the caller has shown the impact and obtained confirmation.
    """
    context = Context(app, config)
    base = renorm_config.load_or_migrate(app, context.catalog, context.platform)[0]
    if config is None:
        config = base
    staged = _config_copy(config)
    catalog, platform, deps = context.catalog, context.platform, context.deps
    report = inventory(app, staged, base_config=base, observe=True)
    record = report["by_name"].get(name)
    if record is None:
        raise RuntimeError(f"Unknown package: {name}")
    if name in catalog.core:
        raise RuntimeError(f"{name} is a core package and cannot be uninstalled independently")
    private_tools = deps.private_tools(with_size=True)
    mason_packages = deps.mason_receipts(with_size=True)
    unknown_mason = set(deps.mason_unknown())
    base_links = _package_relations(catalog, base, platform)
    staged_links = _package_relations(catalog, staged, platform)
    catalog_links = _catalog_relations(catalog, platform)
    dependents = sorted(
        dependent for dependent in _runtime_dependents(catalog, {name})
        if dependent in report["by_name"] and (
            report["by_name"][dependent]["applied_required"]
            or report["by_name"][dependent]["staged_required"]
            or report["by_name"][dependent]["installed"]
            or report["by_name"][dependent]["unverified"]))
    candidate = None
    if installation is not None:
        candidate = next((item for item in record["candidates"]
                          if package_installation(item) == installation), None)
        if candidate is None:
            raise RuntimeError(f"The selected installation of {name} changed; reload Packages")
    if candidate is not None and not candidate["active"] and switch is None:
        active = record.get("active_candidate")
        if active and active.get("path"):
            candidate = dict(candidate, preserve_provider=active["path"])
    targets = [name] if switch or candidate else [name] + dependents
    target_items = []
    for target in targets:
        target_record = report["by_name"].get(target)
        if target_record is None:
            continue
        if candidate is not None and target == name:
            target_record = dict(candidate, name=name)
        target_items.append(_package_classification(
            app, target_record, deps, private_tools, mason_packages, unknown_mason))
    by_name = {item["name"]: item for item in target_items}
    errors, blockers, notes, conflicts = [], [], [], []

    if switch is not None:
        if switch not in ("shared", "private"):
            raise RuntimeError("Provider switch must be shared or private")

    if candidate is not None:
        item = by_name[name]
        external = False
        removals = []
        if item["kind"] == "external" or not _same_install(
                item.get("path"), candidate.get("installation")):
            errors.append("This installation is managed outside RenormTerm")
        else:
            removals.append(dict(item, observed_path=candidate["path"],
                                 identity=_installation_identity(candidate)))
        if candidate["active"] and switch is None:
            errors.append("Choose a replacement provider before removing the active installation")
        if switch is not None and not any(
                item["source"] in (("shared", "system") if switch == "shared" else ("private",))
                and item["ready"] and package_installation(item) != installation
                for item in record["candidates"]):
            errors.append(f"No ready replacement {switch} provider is available for {name}")
    elif switch is not None:
        alternative = [item for item in record["candidates"]
                       if item["source"] == switch and item["ready"]]
        if not alternative:
            errors.append(f"No ready {switch} provider is available for {name}")
        target_item = by_name.get(name)
        removals, external = [], False
        if target_item and target_item["kind"] in ("private", "mason", "shared"):
            if name == "clangd" and target_item.get("manual"):
                notes.append("Keep the manual clangd package")
            else:
                removals.append(target_item)
        elif target_item and target_item["kind"] == "external":
            external = True
    else:
        target_item = by_name.get(name)
        external = bool(target_item and target_item["kind"] == "external")
        removals = []
        if not external:
            for item in target_items:
                if item["kind"] in ("private", "mason", "shared"):
                    removals.append(item)
                elif item["kind"] == "external":
                    notes.append(f"{item['name']} is managed externally and will not be removed")

    linked_features, linked_components = _link_items(catalog_links, targets)
    enabled_features, enabled_components = _link_items(staged_links, targets)
    prior_features, prior_components = _link_items(base_links, targets)
    affected_features = {}
    for identifier, item in {**linked_features, **prior_features, **enabled_features}.items():
        affected_features[identifier] = dict(
            item,
            enabled_applied=bool((base.get("features") or {}).get(identifier)),
            enabled_staged=bool((staged.get("features") or {}).get(identifier)))
    affected_components = {}
    for key, item in {**linked_components, **prior_components, **enabled_components}.items():
        affected_components[key] = dict(
            item,
            enabled_applied=bool((((base.get("languages") or {}).get(item["language"])) or {}).get(
                item["role"])),
            enabled_staged=bool((((staged.get("languages") or {}).get(item["language"])) or {}).get(
                item["role"])))
    retained = sorted(target for target in targets
                      if target in catalog.retained_tools(staged)) if candidate is None else []
    if candidate is not None:
        affected_features, affected_components = {}, {}
        dependents = []

    if switch is None and candidate is None:
        # A newly staged enablement that this uninstall would undo must be an
        # explicit choice, not a silent discard of the user's staged work.
        newly_staged = [
            feature for feature in affected_features.values()
            if not bool((base.get("features") or {}).get(feature["id"]))
            and bool((staged.get("features") or {}).get(feature["id"]))]
        newly_staged += [
            component for component in affected_components.values()
            if not bool(((base.get("languages") or {}).get(component["language"]) or {}).get(
                component["role"]))
            and bool(((staged.get("languages") or {}).get(component["language"]) or {}).get(
                component["role"]))]
        for identifier in affected_features:
            staged.setdefault("features", {})[identifier] = False
        for (identifier, role) in affected_components:
            staged.setdefault("languages", {}).setdefault(identifier, {})[role] = False
        staged["retain"] = [item for item in (staged.get("retain") or [])
                            if item not in set(targets)]
        if newly_staged and not resolve:
            conflicts.extend(
                item.get("label") or item.get("name") or item.get("id")
                for item in newly_staged)
    elif switch is not None:
        staged.setdefault("dependencies", {}).setdefault("overrides", {})[name] = switch

    normalized = catalog.normalized(staged)
    required_after = catalog.required_tools(normalized, platform)
    if switch is None and candidate is None:
        leftover = sorted({item["name"] for item in removals} & set(required_after))
        if leftover:
            errors.append("Packages would still be required after this plan: "
                          + ", ".join(leftover))
    elif switch is not None:
        override = ((normalized.get("dependencies") or {}).get("overrides") or {}).get(name)
        if override != switch:
            errors.append(f"Could not set the {switch} provider policy for {name}")

    if removals:
        running = activity(app)
        if _active(running):
            blockers.append("Close running RenormTerm work before removing packages: "
                            + _activity_message(running))

    changes = _config_changes(base, normalized)
    for feature in changes["features"]:
        if feature["id"] in catalog.features:
            feature["name"] = catalog.features[feature["id"]]["name"]
    for component in changes["components"]:
        language = catalog.languages.get(component["language"]) or {}
        component["label"] = f"{language.get('name', component['language'])} "\
                             f"{component['role'].upper()}"
    if not removals and not external and switch is None and candidate is None:
        notes.append("No installation files will be removed")
    external_name = next((item for item in targets
                          if (by_name.get(item) or {}).get("kind") == "external"), None)
    if external and switch is None:
        notes.insert(0, f"{name} is provided outside RenormTerm and will not be deleted. "
                        "The affected RenormTerm components will be disabled instead.")

    plan_output, plan_providers, plan_actions = "", {}, {}
    plan_blockers, install_signature = [], None
    if not errors:
        options = _package_install_options(normalized, name, candidate, dry_run=True)
        try:
            plan_output = _capture_install(app, options)
            install_signature = _install_signature(options)
            plan_providers = install_signature["providers"]
            plan_actions = install_signature["actions"]
            plan_blockers = install_signature["blockers"]
            if candidate is not None:
                replacement = install_signature["paths"].get(name)
                replacement_path = Path(replacement) if replacement else None
                if replacement_path is not None and not replacement_path.is_absolute():
                    replacement_path = app.RUNTIME_DATA / replacement_path
                preserved = candidate.get("preserve_provider")
                if (replacement_path and _candidate_matches_path(candidate, replacement_path)
                        or preserved and replacement_path != Path(preserved)
                        or name in required_after and (not replacement_path or name in plan_actions)):
                    errors.append("The resolver cannot guarantee an existing replacement for "
                                  + name + "; review a provider switch first")
        except (OSError, RuntimeError, sp.SubprocessError) as error:
            errors.append("Could not plan the post-removal dependency state: " + str(error))
    for message in plan_blockers:
        if message not in blockers:
            blockers.append(message)

    return _json({
        "kind": "package-uninstall",
        "name": name,
        "label": record.get("label") or name,
        "action": ("remove-installation" if candidate is not None else
                   "switch" if switch else "disable" if external else "remove"),
        "installation": installation,
        "excluded_installation": dict(candidate, name=name) if candidate is not None else None,
        "switch": switch,
        "base": _config_digest_value(renorm_config.snapshot(app)),
        "config": normalized,
        "remove": removals,
        "external": external,
        "external_name": external_name,
        "dependents": dependents,
        "retained": retained,
        "plan_output": plan_output,
        "plan_providers": plan_providers,
        "plan_actions": plan_actions,
        "install_signature": install_signature,
        "affected": {
            "features": sorted(affected_features.values(), key=lambda item: item["name"]),
            "components": sorted(affected_components.values(),
                                 key=lambda item: item["label"]),
        },
        "changes": changes,
        "conflicts": sorted(set(conflicts)),
        "blockers": blockers,
        "errors": errors,
        "notes": notes,
        "record": {
            "source": record.get("source"), "backend": record.get("backend"),
            "ownership": record.get("ownership"), "version": record.get("version"),
            "path": record.get("path"), "size": record.get("size"),
            "retained": record.get("retained"),
        },
    })


def _lexists(path):
    return os.path.lexists(os.fspath(path))


def _safe_package_name(name):
    if not isinstance(name, str) or not PACKAGE_NAME.fullmatch(name):
        raise RuntimeError(f"Unsafe package name in removal transaction: {name!r}")


def _safe_runtime_parent(app, path):
    runtime = Path(app.RUNTIME_DATA)
    path = Path(path)
    if runtime.is_symlink():
        raise RuntimeError(f"Unsafe runtime symlink: {runtime}")
    if not path.is_absolute() or not path.is_relative_to(runtime):
        raise RuntimeError(f"Package path escapes the runtime: {path}")
    try:
        relative = path.parent.relative_to(runtime)
    except ValueError as error:
        raise RuntimeError(f"Package path escapes the runtime: {path}") from error
    current = runtime
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise RuntimeError(f"Unsafe symlinked package parent: {current}")
    try:
        if not path.parent.resolve(strict=False).is_relative_to(runtime.resolve()):
            raise RuntimeError(f"Package path escapes the runtime: {path}")
    except OSError as error:
        raise RuntimeError(f"Could not validate package path {path}: {error}") from error


def _mason_link_target(app, item, link, origin=None):
    runtime = Path(app.RUNTIME_DATA)
    link = Path(link)
    origin = Path(origin or link)
    if not link.is_symlink():
        raise RuntimeError(f"Unsafe Mason bin link: {link}")
    try:
        target = os.readlink(link)
        resolved = (origin.parent / target).resolve(strict=False)
        package = (runtime / "mason/packages" / item["name"]).resolve(strict=False)
    except OSError as error:
        raise RuntimeError(f"Could not validate Mason bin link {link}: {error}") from error
    if not resolved.is_relative_to(package):
        raise RuntimeError(f"Mason bin link points outside its package: {link}")
    return link


def _safe_package_original(app, item, path, link_source=None, check_link=True):
    """Validate one exact runtime path that may be moved by a package removal."""
    _safe_package_name(item.get("name"))
    kind = item.get("kind")
    runtime = Path(app.RUNTIME_DATA)
    path = Path(path)
    _safe_runtime_parent(app, path)
    name = item["name"]
    if kind == "private":
        tools = runtime / "tools" / name
        command = runtime / "commands" / name
        if path == tools:
            if _lexists(path) and (path.is_symlink() or not path.is_dir()):
                raise RuntimeError(f"Unsafe private package path: {path}")
            return path
        if path == command:
            if _lexists(path) and path.is_dir() and not path.is_symlink():
                raise RuntimeError(f"Unsafe command wrapper path: {path}")
            return path
    elif kind == "mason":
        package = runtime / "mason/packages" / name
        staging = runtime / "mason/staging" / name
        if path in (package, staging):
            if _lexists(path) and (path.is_symlink() or not path.is_dir()):
                raise RuntimeError(f"Unsafe Mason package path: {path}")
            return path
        if path.parent == runtime / "mason/bin":
            if not check_link:
                return path
            return _mason_link_target(app, item, link_source or path, origin=path)
    raise RuntimeError(f"Unexpected package removal path: {path}")


def _package_removal_paths(app, item, deps):
    if item["kind"] == "private":
        root = app.RUNTIME_DATA / "tools" / item["name"]
        paths = [root]
        command = app.RUNTIME_DATA / "commands" / item["name"]
        if _lexists(command):
            paths.append(command)
        return paths
    if item["kind"] == "mason":
        package = app.RUNTIME_DATA / "mason/packages" / item["name"]
        paths = list(deps._mason_bin_links(app.RUNTIME_DATA / "mason/bin", package, package))
        paths.append(package)
        staging = app.RUNTIME_DATA / "mason/staging" / item["name"]
        if _lexists(staging):
            paths.append(staging)
        return paths
    return []


def _validate_package_removals(app, items):
    deps = renorm_deps.Dependencies(app)
    packages = deps.mason_receipts()
    unknown = set(deps.mason_unknown())
    runtime = Path(app.RUNTIME_DATA)
    for item in items:
        _safe_package_name(item.get("name"))
        if "identity" in item and _installation_identity({"path": item["observed_path"]}) != item["identity"]:
            raise RuntimeError(f"Installation changed after review: {item['name']}")
        for path in _package_removal_paths(app, item, deps):
            _safe_package_original(app, item, path)
        if item["kind"] == "private":
            directory = runtime / "tools" / item["name"]
            if not directory.is_dir() or directory.is_symlink():
                raise RuntimeError(f"Unsafe package path: {directory}")
        elif item["kind"] == "mason":
            package = runtime / "mason/packages" / item["name"]
            try:
                unsafe = (package.is_symlink() or not package.is_dir()
                          or package.stat().st_uid != os.getuid())
            except OSError as error:
                raise RuntimeError(f"Unsafe Mason package path: {package}: {error}") from error
            if unsafe:
                raise RuntimeError(f"Unsafe Mason package path: {package}")
            current = packages.get(item["name"])
            if item.get("receipt_sha256") is not None:
                if current is None or current["receipt_sha256"] != item["receipt_sha256"]:
                    raise RuntimeError(f"Mason package changed after review: {item['name']}")
            elif item["name"] not in unknown:
                raise RuntimeError(f"Mason package changed after review: {item['name']}")
        elif item["kind"] == "shared":
            if not deps.bundle_unchanged(item["name"]):
                raise RuntimeError(f"Shared {item['name']} changed outside RenormTerm; "
                                   "refusing to remove it")
    return deps


def _package_journal(app):
    return app.STATE / PACKAGE_JOURNAL


def _package_token(app):
    return app.STATE / PACKAGE_TOKEN


def _package_transaction_identity(journal, token):
    """Require durable proof that this token belongs to this journal."""
    journal_id = journal.get("txid")
    token_id = token.get("txid") if isinstance(token, dict) else None
    if journal_id is None or token_id is None:
        raise RuntimeError(
            "Cannot verify that the install token belongs to this package transaction; "
            "the token, journal and backups were preserved")
    if journal_id != token_id:
        raise RuntimeError(
            "The install token does not belong to this package transaction; "
            "the token, journal and backups were preserved")
    for key in ("base", "target"):
        if token.get(key) != journal.get(key):
            raise RuntimeError(
                f"The install token {key} does not match this package transaction; "
                "the token, journal and backups were preserved")


def _validate_package_token(data):
    if not isinstance(data, dict):
        raise RuntimeError("Package install token is not an object")
    if data.get("version") != PACKAGE_JOURNAL_VERSION:
        raise RuntimeError("Unsupported package install token version")
    if data.get("state") not in ("installing", "committed", "rollback-failed"):
        raise RuntimeError(f"Unknown package install token state: {data.get('state')!r}")
    _journal_digest(data.get("base"), "base configuration")
    _journal_digest(data.get("target"), "target configuration")
    txid = data.get("txid")
    if txid is not None and (not isinstance(txid, str)
                             or not re.fullmatch(r"[0-9a-f]{32}", txid)):
        raise RuntimeError("Invalid transaction id in package install token")
    manifest = data.get("manifest")
    if manifest is not None and (not isinstance(manifest, str)
                                 or not re.fullmatch(r"[0-9a-f]{64}", manifest)):
        raise RuntimeError("Invalid manifest digest in package install token")
    return data


def _read_package_token(app):
    token = _package_token(app)
    if token.is_symlink():
        raise RuntimeError(f"Unsafe package install token: {token}")
    if not _lexists(token):
        return None
    try:
        data = json.loads(token.read_text())
    except (OSError, ValueError) as error:
        raise RuntimeError(
            f"Package install token is unreadable; backups were preserved: {token}: {error}"
        ) from error
    return _validate_package_token(data)


def _write_package_token(app, data):
    app.Manager.write_file(_package_token(app), json.dumps(data, indent=2) + "\n")


def _remove_package_token(app):
    token = _package_token(app)
    if token.is_symlink():
        raise RuntimeError(f"Refusing to remove symlinked package install token: {token}")
    try:
        token.unlink()
    except FileNotFoundError:
        return
    except OSError as error:
        raise RuntimeError(
            f"Could not remove package install token {token}: {error}") from error


def _journal_digest(value, label):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise RuntimeError(f"Invalid {label} digest in package transaction journal")
    return value


def _write_package_journal(app, data):
    app.Manager.write_file(_package_journal(app), json.dumps(data, indent=2) + "\n")


def _validate_package_journal(app, data):
    if not isinstance(data, dict):
        raise RuntimeError("Package transaction journal is not an object")
    if data.get("version") != PACKAGE_JOURNAL_VERSION:
        raise RuntimeError("Unsupported package transaction journal version")
    state = data.get("state")
    if state not in PACKAGE_STATES:
        raise RuntimeError(f"Unknown package transaction state: {state!r}")
    txid = data.get("txid")
    if txid is not None and (not isinstance(txid, str)
                             or not re.fullmatch(r"[0-9a-f]{32}", txid)):
        raise RuntimeError("Invalid package transaction id")
    root = Path(str(data.get("root", "")))
    if not root.is_absolute() or root.parent != Path(app.DATA):
        raise RuntimeError(f"Unsafe package transaction root: {root}")
    if not root.name.startswith(PACKAGE_TRANSACTION_PREFIX) or root.is_symlink():
        raise RuntimeError(f"Unsafe package transaction root: {root}")
    if txid is not None and root.name != PACKAGE_TRANSACTION_PREFIX + txid:
        raise RuntimeError(f"Package transaction root does not match its identity: {root}")
    if root.exists() and not root.is_dir():
        raise RuntimeError(f"Package transaction root is not a directory: {root}")
    data["root"] = str(root)
    data["base"] = _journal_digest(data.get("base"), "base configuration")
    data["target"] = _journal_digest(data.get("target"), "target configuration")
    entries = data.get("entries")
    if not isinstance(entries, list):
        raise RuntimeError("Package transaction journal has no entry list")
    seen_paths, seen_backups = set(), set()
    checked = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise RuntimeError("Malformed package transaction entry")
        name, kind = entry.get("name"), entry.get("kind")
        _safe_package_name(name)
        if kind not in ("private", "mason"):
            raise RuntimeError(f"Unexpected package transaction kind: {kind!r}")
        original, backup = Path(str(entry.get("path", ""))), Path(
            str(entry.get("backup", "")))
        if not original.is_absolute() or not backup.is_absolute():
            raise RuntimeError("Package transaction paths must be absolute")
        if original in seen_paths or backup in seen_backups:
            raise RuntimeError("Duplicate package transaction path")
        seen_paths.add(original)
        seen_backups.add(backup)
        if backup.parent != root or backup.name in (".", ".."):
            raise RuntimeError(f"Unsafe package transaction backup: {backup}")
        item = {"name": name, "kind": kind}
        both_missing = not _lexists(original) and not _lexists(backup)
        _safe_package_original(
            app, item, original,
            link_source=(backup if (not _lexists(original) and _lexists(backup)) else None),
            # A committed transaction has already deleted both the original
            # and its staged backup.  Its path shape is still checked, but a
            # Mason bin symlink no longer has a target to inspect.
            check_link=not (state == "committed" and both_missing))
        if _lexists(backup) and backup.is_symlink() and kind == "mason":
            if backup.parent != root:
                raise RuntimeError(f"Unsafe Mason bin backup: {backup}")
        checked.append(dict(entry, path=str(original), backup=str(backup)))
    data["entries"] = checked
    for key in ("shared", "private", "mason"):
        names = data.get(key, [])
        if not isinstance(names, list):
            raise RuntimeError(f"Invalid {key} package list in transaction journal")
        for name in names:
            _safe_package_name(name)
        data[key] = list(dict.fromkeys(names))
    shared_done = data.get("shared_done", [])
    if not isinstance(shared_done, list):
        raise RuntimeError("Invalid shared completion list in transaction journal")
    for name in shared_done:
        _safe_package_name(name)
        if name not in data["shared"]:
            raise RuntimeError(f"Shared completion for an unknown bundle: {name}")
    data["shared_done"] = list(dict.fromkeys(shared_done))
    references = data.get("shared_refs", {})
    if not isinstance(references, dict):
        raise RuntimeError("Invalid shared reference map in transaction journal")
    for name, reference in references.items():
        _safe_package_name(name)
        if name not in data["shared"] or not isinstance(reference, dict):
            raise RuntimeError(f"Invalid shared reference: {name}")
        directory = Path(str(reference.get("directory", "")))
        link = Path(str(reference.get("link", "")))
        if not directory.is_absolute() or not link.is_absolute():
            raise RuntimeError(f"Unsafe shared reference: {name}")
        if not isinstance(reference.get("files", []), list):
            raise RuntimeError(f"Invalid shared file list: {name}")
        if reference.get("sha256") is not None and not isinstance(reference["sha256"], str):
            raise RuntimeError(f"Invalid shared release identity: {name}")
        if reference.get("identity") is not None and not isinstance(reference["identity"], dict):
            raise RuntimeError(f"Invalid shared file identity: {name}")
    data["shared_refs"] = references
    return data


def _read_package_journal(app):
    journal = _package_journal(app)
    if journal.is_symlink():
        raise RuntimeError(f"Unsafe package transaction journal: {journal}")
    try:
        data = json.loads(journal.read_text())
    except (OSError, ValueError) as error:
        raise RuntimeError(
            f"Package transaction journal is unreadable; backups were preserved: "
            f"{journal}: {error}") from error
    return _validate_package_journal(app, data)


def _discard_package_journal(app, data):
    # Finalization may no longer need the token as commit evidence, but it
    # must never delete evidence belonging to a different transaction.
    token = _read_package_token(app)
    if token is not None:
        _package_transaction_identity(data, token)
    root = Path(data["root"])
    if root.is_symlink():
        raise RuntimeError(f"Refusing to follow package transaction root: {root}")
    if root.exists():
        try:
            shutil.rmtree(root)
        except OSError as error:
            raise RuntimeError(
                f"Could not remove package transaction backup directory {root}: {error}; "
                "the journal was preserved") from error
    # The token is only removed after the backup root is gone.  Keeping the
    # journal until token removal succeeds makes this final step repeatable.
    _remove_package_token(app)
    journal = _package_journal(app)
    try:
        journal.unlink()
    except FileNotFoundError:
        return
    except OSError as error:
        raise RuntimeError(
            f"Could not remove package transaction journal {journal}: {error}") from error


def _restore_package_entries(app, data):
    errors = []
    for entry in reversed(data["entries"]):
        original, backup = Path(entry["path"]), Path(entry["backup"])
        has_original = _lexists(original)
        has_backup = _lexists(backup)
        if not has_backup:
            if not has_original:
                errors.append(f"missing both original and backup: {original}")
            continue
        if has_original:
            errors.append(f"refusing to overwrite existing path: {original}")
            continue
        try:
            item = {"name": entry["name"], "kind": entry["kind"]}
            link_source = backup if backup.is_symlink() else None
            _safe_package_original(app, item, original, link_source=link_source)
            original.parent.mkdir(parents=True, exist_ok=True)
            if _lexists(original):
                raise RuntimeError(f"refusing to overwrite existing path: {original}")
            backup.rename(original)
        except (OSError, RuntimeError) as error:
            errors.append(f"{original}: {error}")
    if errors:
        raise RuntimeError(
            "Package transaction recovery could not restore every path; backups and the "
            "journal were preserved. " + "; ".join(errors))


def _shared_references(app, deps, names):
    references = {}
    for name in names:
        bundle = (deps.records.get("files") or {}).get(name)
        if not bundle:
            raise RuntimeError(f"Shared {name} has no RenormTerm ownership record")
        directory = Path(bundle.get("directory", ""))
        if not directory.is_absolute() or directory.is_symlink():
            raise RuntimeError(f"Unsafe shared bundle path: {directory}")
        references[name] = {
            "directory": str(directory),
            "link": str(app.ENTRY.parent / name),
            "files": sorted(bundle.get("files") or {}),
            "identity": bundle.get("files") or {},
            "sha256": bundle.get("sha256"),
        }
    return references


def _shared_reviewed_identity(app, data, name, bundle):
    """Return an error when ownership no longer describes the reviewed bundle."""
    reference = (data.get("shared_refs") or {}).get(name)
    if not isinstance(reference, dict):
        return "the reviewed ownership snapshot is missing"
    directory = Path(str(reference.get("directory", "")))
    link = Path(str(reference.get("link", "")))
    if Path(str(bundle.get("directory", ""))) != directory:
        return "the owned directory changed after Review"
    if app.ENTRY.parent / name != link:
        return "the command link changed after Review"
    if set(bundle.get("files") or {}) != set(reference.get("files") or []):
        return "the owned files changed after Review"
    reviewed_identity = reference.get("identity")
    if reviewed_identity is None:
        return "the reviewed ownership snapshot has no content identity"
    if bundle.get("files") != reviewed_identity:
        return "the owned files were replaced after Review"
    reviewed_sha = reference.get("sha256")
    if reviewed_sha is not None and bundle.get("sha256") != reviewed_sha:
        return "the owned release changed after Review"
    return None


def _shared_completed(app, data, name):
    reference = (data.get("shared_refs") or {}).get(name)
    if not isinstance(reference, dict):
        return False
    directory = Path(str(reference.get("directory", "")))
    link = Path(str(reference.get("link", "")))
    return not _lexists(directory) and not _lexists(link)


def _finalize_package_cleanup(app, data):
    # A recovery may enter here from an installed/cleanup journal before
    # _discard_package_journal() gets a chance to inspect the token.  Prove
    # the token belongs to this transaction before touching shared bundles.
    token = _read_package_token(app)
    if token is not None:
        _package_transaction_identity(data, token)
        if token.get("state") != "committed":
            raise RuntimeError(
                "Cannot prove the package transaction committed; the install token, "
                "journal and backups were preserved")
    data["state"] = "cleanup"
    _write_package_journal(app, data)
    deps = renorm_deps.Dependencies(app)
    errors = []
    done = set(data.get("shared_done") or [])
    for name in data.get("shared", []):
        if name in done:
            continue
        bundle = (deps.records.get("files") or {}).get(name)
        if bundle:
            changed = _shared_reviewed_identity(app, data, name, bundle)
            if changed:
                errors.append(
                    f"{name}: the shared ownership record no longer matches the reviewed "
                    f"bundle ({changed}); refusing to remove it")
                continue
            try:
                deps.remove_shared_bundle(name)
            except (OSError, RuntimeError, sp.SubprocessError) as error:
                errors.append(f"{name}: {error}")
                continue
        elif not _shared_completed(app, data, name):
            errors.append(
                f"{name}: ownership record is gone but the owned bundle or command link "
                "still exists; cleanup cannot be verified")
            continue
        # Persist each completed bundle immediately.  A later interruption
        # then resumes only the remaining bundles.
        done.add(name)
        data["shared_done"] = sorted(done)
        _write_package_journal(app, data)
    if errors:
        data["errors"] = errors
        _write_package_journal(app, data)
        raise RuntimeError(
            "Package removal partially completed: runtime and configuration were committed, "
            "but shared-bundle cleanup is incomplete. Backups and the journal were preserved. "
            + "; ".join(errors))
    data["state"] = "committed"
    _write_package_journal(app, data)
    _discard_package_journal(app, data)


def _package_install_committed(app, token):
    """Prove a managed install committed from its manifest and configuration.

    A pending token alone is ambiguous for a checkout install because a
    package-only operation can leave the manifest bytes unchanged.  Managed
    activation always records a new manifest, so the token's manifest digest
    and the reviewed configuration target identify the commit boundary.
    """
    if token.get("state") != "installing":
        return False
    current = app.manifest() if hasattr(app, "manifest") else {}
    deployment = renorm_deployment.inspect(app, current)
    if deployment["owner"] != "renormterm" or not deployment["registered"]:
        return False
    manifest = renorm_managed.manifest_bytes(app)
    return bool(
        manifest is not None
        and token.get("manifest") == hashlib.sha256(manifest).hexdigest()
        and _config_digest_value(renorm_config.snapshot(app)) == token.get("target")
    )


def _recover_package_transaction(app):
    journal = _package_journal(app)
    if not _lexists(journal):
        return
    data = _read_package_journal(app)
    state = data["state"]
    try:
        if state in ("staging", "staged"):
            _restore_package_entries(app, data)
            _discard_package_journal(app, data)
            return
        if state == "installing":
            token = _read_package_token(app)
            if token is None:
                # The installer writes its token before touching the runtime.
                # No token therefore proves it never started; a caught install
                # failure also removes the token before recovery is retried.
                _restore_package_entries(app, data)
                _discard_package_journal(app, data)
                return
            # Only the post-manifest state is durable proof that the installer
            # completed.  A pending token is ambiguous: the manifest content
            # can legitimately be unchanged by a package-only removal.
            _package_transaction_identity(data, token)
            if token.get("state") != "committed":
                if not _package_install_committed(app, token):
                    raise RuntimeError(
                        "Cannot prove whether the interrupted package install committed; "
                        "the install token, journal and backups were preserved")
                token = dict(token, state="committed")
                _write_package_token(app, token)
            _finalize_package_cleanup(app, data)
            return
        if state in ("installed", "cleanup"):
            _finalize_package_cleanup(app, data)
            return
        if state == "committed":
            _discard_package_journal(app, data)
    except RuntimeError:
        raise
    except (OSError, ValueError) as error:
        raise RuntimeError(
            f"Package transaction recovery failed; backups and journal were preserved: {error}"
        ) from error


def package_transaction_evidence(app):
    """Describe unfinished package evidence without attempting recovery."""
    journal = _package_journal(app)
    token = _package_token(app)
    if not _lexists(journal) and not _lexists(token):
        return None
    evidence = {
        "journal": str(journal) if _lexists(journal) else None,
        "token": str(token) if _lexists(token) else None,
        "root": None,
        "state": None,
        "error": None,
    }
    if _lexists(journal):
        try:
            data = _read_package_journal(app)
            evidence["state"] = data["state"]
            evidence["root"] = data["root"]
        except (OSError, RuntimeError, ValueError) as error:
            evidence["error"] = str(error)
    return evidence


def _stage_package_removals(app, items, *, base, target, shared, private, mason):
    deps = _validate_package_removals(app, items)
    entries = []
    for item in items:
        for path in _package_removal_paths(app, item, deps):
            if not _lexists(path):
                continue
            _safe_package_original(app, item, path)
            entries.append({"path": str(path), "name": item["name"],
                            "kind": item["kind"]})
    if app.DATA.is_symlink():
        raise RuntimeError(f"Unsafe symlinked data directory: {app.DATA}")
    txid = uuid.uuid4().hex
    root = app.DATA / f"{PACKAGE_TRANSACTION_PREFIX}{txid}"
    root.mkdir(mode=0o700)
    data = {
        "version": PACKAGE_JOURNAL_VERSION,
        "state": "staging",
        "txid": txid,
        "root": str(root),
        "base": base,
        "target": target,
        "entries": [],
        "shared": sorted(shared),
        "private": sorted(private),
        "mason": sorted(mason),
        "shared_refs": _shared_references(app, deps, sorted(shared)),
        "shared_done": [],
    }
    for index, entry in enumerate(entries):
        entry["backup"] = str(root / f"{index}-{Path(entry['path']).name}")
    data["entries"] = entries
    _write_package_journal(app, data)
    try:
        for entry in entries:
            original, backup = Path(entry["path"]), Path(entry["backup"])
            if not _lexists(original):
                raise RuntimeError(f"Package path disappeared during staging: {original}")
            if _lexists(backup):
                raise RuntimeError(f"Package backup already exists: {backup}")
            _safe_package_original(app, entry, original)
            original.rename(backup)
        data["state"] = "staged"
        _write_package_journal(app, data)
        return data
    except BaseException as error:
        try:
            _restore_package_entries(app, data)
            _discard_package_journal(app, data)
        except BaseException as recovery:
            data["state"] = "staged"
            data["errors"] = [str(recovery)]
            try:
                _write_package_journal(app, data)
            except OSError:
                pass
            raise RuntimeError(
                f"Package staging failed ({error}); automatic rollback also failed and "
                f"backups were preserved: {recovery}") from error
        raise


def _install_signature(options):
    signature = {
        "providers": _plan_providers(options),
        "paths": dict(getattr(options, "plan_paths", None) or {}),
        "actions": dict(getattr(options, "plan_actions", None) or {}),
        "blockers": list(getattr(options, "plan_blockers", None) or []),
    }
    if getattr(options, "manager_apply", False):
        signature["execution"] = getattr(options, "plan_execution", None)
        signature["deployment"] = getattr(options, "plan_deployment", None)
    if getattr(options, "plan_clangd", None):
        signature["clangd"] = options.plan_clangd
    return signature


def _package_install_options(config, name, installation=None, **kwargs):
    options = _install_options(config, **kwargs)
    options.review_observation = True
    if installation is not None:
        options.manager_apply = True
        options.installation_to_remove = dict(installation, name=name)
    return options


def _package_install_signature(app, config, name=None, installation=None):
    options = _package_install_options(config, name, installation, dry_run=True)
    _capture_install(app, options)
    return _install_signature(options)


def _restore_reviewed_stage(app, data):
    try:
        _restore_package_entries(app, data)
        _discard_package_journal(app, data)
    except (OSError, RuntimeError) as error:
        raise RuntimeError(
            "The installation plan changed before execution and the staged package files "
            f"could not be fully restored; backups and the journal were preserved: {error}"
        ) from error


def apply_package_uninstall(app, plan):
    """Apply a reviewed package removal with the install transaction as rollback."""
    for key in ("errors", "conflicts", "blockers", "blocked"):
        if plan.get(key):
            raise RuntimeError("; ".join(str(item) for item in plan[key]))
    _recover_package_transaction(app)
    # A token without a journal is stale: the journal is always written first.
    _remove_package_token(app)
    current = renorm_config.snapshot(app)
    base = _config_digest_value(current)
    if plan.get("base") != base:
        raise RuntimeError("Configuration changed in another session; reload before applying")
    catalog = renorm_config.Catalog(app.ROOT)
    config = catalog.normalized(plan["config"])
    target_data = (json.dumps(config, indent=2) + "\n").encode()
    target = hashlib.sha256(target_data).hexdigest()
    removals = list(plan.get("remove") or [])
    shared = [item["name"] for item in removals if item["kind"] == "shared"]
    private = [item["name"] for item in removals if item["kind"] == "private"]
    mason = [item["name"] for item in removals if item["kind"] == "mason"]
    data = _stage_package_removals(
        app, removals, base=base, target=target,
        shared=shared, private=private, mason=mason)
    try:
        installation = plan.get("excluded_installation")
        if installation is not None:
            signature = _package_install_signature(app, config, plan["name"], installation)
        else:
            signature = _package_install_signature(app, config)
    except (OSError, RuntimeError, sp.SubprocessError) as error:
        _restore_reviewed_stage(app, data)
        raise RuntimeError(
            "The installation plan could not be revalidated after staging; the staged "
            f"package files were restored: {error}") from error
    expected_signature = plan.get("install_signature")
    if expected_signature is not None and signature != expected_signature:
        _restore_reviewed_stage(app, data)
        raise RuntimeError(
            "The installation plan changed after Review; the staged package files were "
            "restored. Review the operation again before applying")
    data["state"] = "installing"
    _write_package_journal(app, data)
    try:
        options = _package_install_options(
            config, plan["name"], installation, expected_config=current, pilot=True,
            install_token={
                "path": str(_package_token(app)), "previous": None,
                "base": base, "target": target, "txid": data["txid"],
            })
        options.yes = True
        if expected_signature and "clangd" in expected_signature:
            options.reviewed_clangd = expected_signature["clangd"]
        if installation is not None:
            options.reviewed_signature = signature
        app.install(options)
    except BaseException as error:
        # Never assume the installer rolled back.  Recovery reads the token,
        # journal state and transaction identity.  A committed token completes
        # cleanup; a proven rollback restores staging; anything ambiguous is
        # preserved and reported instead of deleting the evidence.
        try:
            _recover_package_transaction(app)
        except BaseException as recovery:
            raise RuntimeError(
                f"Package transaction failed ({error}); automatic recovery was blocked and "
                f"the token, journal and backups were preserved: {recovery}") from error
        raise
    token = _read_package_token(app)
    if token is None or token.get("state") != "committed":
        raise RuntimeError(
            "The installer returned without durable commit evidence; the package journal, "
            "install token and backups were preserved")
    data["state"] = "installed"
    _write_package_journal(app, data)
    if _config_digest_value(renorm_config.snapshot(app)) != target:
        raise RuntimeError(
            "Install completed but the committed configuration does not match the reviewed "
            "target; the package journal was preserved")
    _finalize_package_cleanup(app, data)
    return plan


def plan_package_repair(app, names, config=None):
    """Plan an explicit single-package redeploy or readiness repair."""
    context = Context(app, config)
    report = inventory(app, context.config, base_config=renorm_config.load_or_migrate(
        app, context.catalog, context.platform)[0])
    deps = context.deps
    items, errors = [], []
    refresh_private, refresh_shared = [], []
    for name in sorted(dict.fromkeys(names or ())):
        record = report["by_name"].get(name)
        if record is None:
            errors.append(f"{name}: not a supported package")
            continue
        if name in deps.mason:
            if record.get("ownership") != "renormterm":
                errors.append(f"{name}: a manual Mason package cannot be repaired automatically; "
                              "remove and install it explicitly")
                continue
            if not (record.get("damaged") or record.get("unverified")):
                errors.append(f"{name}: no Mason readiness repair is needed")
                continue
            items.append({"name": name, "action": "mason-reinstall",
                          "reason": record.get("error") or "Mason executable is not ready"})
        elif name in deps.releases:
            installed = record.get("installed")
            reason = record.get("refresh_reason")
            if not (record.get("damaged") or record.get("needs_update")):
                errors.append(f"{name}: no release repair is needed")
                continue
            shared = record.get("source") == "shared"
            if shared:
                if record.get("ownership") != "renormterm":
                    errors.append(f"{name}: an external shared release cannot be redeployed by "
                                  "RenormTerm")
                    continue
                refresh_shared.append(name)
                action = "shared-refresh"
            else:
                # A damaged but still pinned release can be reinstalled through
                # the repair target itself.  Only a content/pin refresh needs
                # the refresh list; requiring it for a damaged executable made
                # an otherwise valid repair fail as "not installed privately".
                if record.get("needs_update"):
                    refresh_private.append(name)
                action = "private-redeploy"
            items.append({"name": name, "action": action,
                          "reason": reason or ("damaged installation" if not installed
                                               else "redeploy")})
        else:
            errors.append(f"{name}: this package has no supported automatic repair")
    options = _install_options(context.config,
                               update=bool(refresh_private or refresh_shared),
                               dry_run=True, repair=names)
    output = ""
    if not errors:
        try:
            output = _capture_install(app, options, refresh=refresh_private,
                                      refresh_shared=refresh_shared)
        except (OSError, RuntimeError, sp.SubprocessError) as error:
            errors.append(str(error))
    blockers = list(getattr(options, "plan_blockers", []) or [])
    if (refresh_private or refresh_shared):
        running = activity(app)
        if _active(running):
            blockers.append("Close running RenormTerm work before replacing packages: "
                            + _activity_message(running))
    return _json({
        "kind": "repair",
        "items": items,
        "refresh_private": refresh_private,
        "refresh_shared": refresh_shared,
        "update": bool(refresh_private or refresh_shared),
        "errors": errors,
        "blockers": blockers,
        "output": output,
        "base": _config_digest_value(renorm_config.snapshot(app)),
        "config": _config_copy(context.config),
    })


def apply_package_repair(app, plan):
    if plan.get("errors"):
        raise RuntimeError("; ".join(plan["errors"]))
    if plan.get("blockers"):
        raise RuntimeError("; ".join(plan["blockers"]))
    current = renorm_config.snapshot(app)
    if plan.get("base") != _config_digest_value(current):
        raise RuntimeError("Configuration changed in another session; reload before applying")
    catalog = renorm_config.Catalog(app.ROOT)
    config = catalog.normalized(plan["config"])
    options = _install_options(
        config, update=bool(plan.get("update")), expected_config=current,
        pilot=True, repair=[item["name"] for item in plan.get("items") or []])
    options.yes = True
    app.install(options, refresh=list(plan.get("refresh_private") or []),
                refresh_shared=list(plan.get("refresh_shared") or []))
    return plan


def print_package_uninstall(plan):
    print(f"Uninstall {plan['label']}: {plan['action']} | "
          f"{plan.get('record', {}).get('source') or 'unknown'} | "
          f"{plan.get('record', {}).get('ownership') or 'unknown'}")
    for item in plan.get("affected", {}).get("features", []):
        state = " (disabled)" if not (item.get("enabled_staged")
                                      or item.get("enabled_applied")) else ""
        print("Affected feature: " + item["name"] + state)
    for item in plan.get("affected", {}).get("components", []):
        state = " (disabled)" if not (item.get("enabled_staged")
                                      or item.get("enabled_applied")) else ""
        print("Affected component: " + item["label"] + state)
    if plan.get("dependents"):
        print("Affected packages: " + ", ".join(plan["dependents"]))
    if plan.get("retained"):
        print("Release retention: " + ", ".join(plan["retained"]))
    for item in plan.get("remove", []):
        print(f"Remove {item['kind']} {item['name']}: {item.get('path') or item.get('link')}")
    for change in plan.get("changes", {}).get("features", []):
        print(("Disable feature: " if not change["after"] else "Enable feature: ") + change["name"])
    for change in plan.get("changes", {}).get("components", []):
        print(("Disable component: " if not change["after"] else "Enable component: ")
              + change["label"])
    for change in plan.get("changes", {}).get("retention", []):
        print(("Retain package: " if change["after"] else "Release retention: ") + change["name"])
    for change in plan.get("changes", {}).get("policies", []):
        print(f"Policy {change['name']}: {change['before'] or 'auto'} -> "
              f"{change['after'] or 'auto'}")
    for note in plan.get("notes", []):
        print(note)
    for conflict in plan.get("conflicts", []):
        print("Needs confirmation (staged change would be undone): " + conflict)
    for blocker in plan.get("blockers", []):
        print("Blocked: " + blocker)
    for error in plan.get("errors", []):
        print("Cannot apply: " + error)


def print_package_repair(plan):
    for item in plan.get("items", []):
        print(f"Repair {item['name']}: {item['action']} ({item['reason']})")
    for error in plan.get("errors", []):
        print("Cannot repair: " + error)
    for blocker in plan.get("blockers", []):
        print("Blocked: " + blocker)



def print_status(report):
    configuration = report["configuration"]
    print(f"Configuration: {configuration['path']} | preset {configuration['preset']}"
          f" | {configuration['source']}")
    print("Features:", ", ".join(configuration["features"]) or "none")
    if configuration["components"]:
        print("Components:", ", ".join(configuration["components"]))
    runtime = report.get("python", {})
    if runtime.get("effective"):
        effective = runtime["effective"]
        print(f"Python runtime: {effective['path']} | {effective['version']}"
              f" | {effective['source']} | backend {effective['backend']}"
              + (f" | fallback: {runtime['configured_error']}"
                 if runtime.get("configured_error") else ""))
    elif runtime.get("error"):
        print("Python runtime: unavailable | " + runtime["error"])
    for tool in report["tools"]:
        if tool.get("installed"):
            detail = (f"{tool.get('version', 'unavailable')} | {tool.get('source', 'unknown')}"
                      f" | backend {tool.get('backend', 'External')}"
                      f" | {tool.get('ownership', 'unknown')} | {tool.get('path', '')}")
        else:
            detail = "not installed"
        print(f"{tool['name']}: {detail}"
              + (f" | policy {tool.get('policy', 'auto')}")
              + (f" | used by: {', '.join(tool['used_by'])}" if tool["used_by"] else ""))
    for item in report["duplicates"]:
        sources = ", ".join(f"{entry['source']} {entry['path']}" for entry in item["candidates"])
        print(f"Duplicate {item['name']}: {sources}")
        if (not any(entry["backend"] == "Mason" for entry in item["candidates"])
                and {"private", "shared"} <= {entry["source"] for entry in item["candidates"]}):
            print(f"  renorm manage deps --migrate {item['name']}=shared|private")
    for item in report["unused_private"]:
        print(f"Unused private {item['name']}: {item['path']} ({item['size']} bytes)")
    for item in report["mason"]["managed_unused"]:
        print(f"Unused managed Mason package {item['name']}: {item['version']} ({item['size']} bytes)")
    for item in report["mason"]["manual"]:
        print(f"Manual Mason package (retained) {item['name']}: {item['version']}")
    if report["mason"]["manual"]:
        print("Remove a specific Mason package with: renorm manage clean --remove-mason NAME")
    for item in report["mason"]["required"]:
        print(f"Mason {item}: " + ("installed" if item not in report["missing_mason"] else "missing"))
    for item in report["shared"]:
        state = "owned, unchanged" if item["owned"] else "changed or unverified"
        print(f"Shared release {item['name']}: {item['directory']} ({item['size']} bytes)"
              f" | {state}")
        if item.get("relocatable"):
            print(f"  legacy location; use renorm manage deps --relocate-shared {item['name']}")
    if report["missing"]:
        print("Missing tools: " + ", ".join(report["missing"]))
    if report["missing_mason"]:
        print("Missing Mason tools: " + ", ".join(report["missing_mason"]))


def print_migration(plan):
    for item in plan["items"]:
        print(f"Migrate {item['name']} {item['current_source']} -> {item['target']}: "
              + item.get("description", ""))
        if item.get("retain_shared"):
            print(f"  Keep the shared copy: {item['retain_shared']}")
    for error in plan["errors"]:
        print("Cannot migrate: " + error)


def plan_migration(app, targets):
    """Validate every requested source switch before any configuration changes."""
    context = Context(app)
    items, errors = [], []
    for name, target in sorted(dict(targets).items()):
        if target not in ("shared", "private"):
            errors.append(f"{name}: expected shared or private")
            continue
        if name in context.deps.mason:
            errors.append(f"{name}: Mason tools have no shared backend and cannot be migrated here")
            continue
        if name not in context.deps.releases or name not in context.catalog.tool_names():
            errors.append(f"{name}: only catalogued release-backed tools support shared/private migration")
            continue
        current = context.selected_path(name)
        if current is None or not current.exists():
            errors.append(f"{name}: not installed; migrate an installed dependency")
            continue
        candidates = _migration_candidates(context, name)
        current_source = next((item["source"] for item in candidates
                               if Path(item["path"]).resolve() == current.resolve()), None)
        if current_source is None:
            current_source = "private" if current.is_relative_to(app.RUNTIME_DATA) else "shared"
        if current_source == target:
            errors.append(f"{name}: already uses the {target} copy")
            continue
        item = {"name": name, "target": target, "current": str(current),
                "current_source": current_source, "publish": False,
                "install_private": False, "shared": None,
                "cleanup_shared": False, "size": None}
        if target == "shared":
            if app.host.DARWIN and name == "zellij":
                errors.append(f"{name}: macOS keeps Zellij private for workspace isolation")
                continue
            shared = [entry for entry in candidates
                      if entry["source"] == "shared" and entry["compatible"]
                      and not Path(entry["path"]).is_relative_to(app.RUNTIME_DATA)]
            if shared:
                item["shared"] = shared[0]["path"]
                try:
                    context.deps.verify(name, Path(shared[0]["path"]))
                except (OSError, RuntimeError, sp.SubprocessError) as error:
                    errors.append(f"{name}: shared target failed verification: {error}")
                    continue
            else:
                destination = context.deps.shared_destination(name)
                link = app.ENTRY.parent / name
                if os.path.lexists(destination) or os.path.lexists(link):
                    errors.append(f"{name}: a shared destination exists but is not a verified candidate")
                    continue
                item["publish"] = True
            item["description"] = ("Publish the pinned shared release, verify it, then remove the "
                                   "private copy" if item["publish"] else
                                   "Verify the shared copy, switch the policy, then remove the private copy")
        else:
            private = [entry for entry in candidates
                       if entry["source"] == "private" and entry["compatible"]]
            if private:
                item["private"] = private[0]["path"]
                try:
                    context.deps.verify(name, Path(private[0]["path"]))
                except (OSError, RuntimeError, sp.SubprocessError) as error:
                    errors.append(f"{name}: private target failed verification: {error}")
                    continue
            else:
                item["install_private"] = True
            cleanup = context.deps.records.get("files", {}).get(name)
            if cleanup and context.deps.bundle_unchanged(name):
                item["cleanup_shared"] = True
            elif cleanup:
                item["retain_shared"] = "shared release changed outside RenormTerm"
            item["description"] = ("Install and verify the pinned private release, then switch the policy"
                                   if item["install_private"] else
                                   "Verify the private copy, switch the policy, then remove the owned shared copy")
        if target == "private" and item["install_private"]:
            item["size"] = None
        items.append(item)
    return _json({"kind": "migration", "items": items, "errors": errors,
                  "targets": dict(targets)})


def apply_migration(app, plan, archives=None):
    if plan.get("errors"):
        raise RuntimeError("; ".join(plan["errors"]))
    context = Context(app)
    if not plan.get("items"):
        return []
    if any(item.get("cleanup_shared") or item["current_source"] == "private"
           for item in plan["items"]):
        running = activity(app)
        if _active(running):
            raise RuntimeError("Close running RenormTerm work before migrating away from a private copy: "
                               + _activity_message(running))
    config = json.loads(json.dumps(context.config))
    overrides = config.setdefault("dependencies", {}).setdefault("overrides", {})
    selected = {name: value for name, value in context.choices.items() if value is not None}
    actions, drop = {}, set()
    mason_selection = current_mason_selection(context)
    before_packages = context.deps.mason_receipts()
    with ExitStack() as rollback:
        for item in plan["items"]:
            name, target = item["name"], item["target"]
            overrides[name] = target
            if target == "shared":
                drop.add(name)
                selected.pop(name, None)
                if item.get("publish"):
                    link = context.deps.publish(name)
                    rollback.callback(context.deps.remove_shared_bundle, name)
                    selected[name] = str(link)
                else:
                    selected[name] = str(item["shared"])
            elif item.get("install_private"):
                actions[name] = ("private", None)
                selected.pop(name, None)
            else:
                selected[name] = str(item["private"])
        previous_config = renorm_config.snapshot(app)
        policy = config["dependencies"]
        selected_paths = {name: Path(value) for name, value in selected.items()}
        temp = app.setup_runtime(context.deps, selected_paths, actions, policy, False, archives, rollback,
                                 mason_selection=mason_selection, mason_update_only=True,
                                 drop=drop)
        for item in plan["items"]:
            if item["target"] == "shared":
                path = Path(selected[item["name"]])
            else:
                path = (app.RUNTIME_DATA / "tools" / item["name"]
                        / context.deps.release_entry(item["name"]))
            version, error = context.deps.check(item["name"], path)
            if error:
                raise RuntimeError(f"{item['name']}: migration target became unusable: {error}")
        renorm_config.save(app, config)
        rollback.callback(renorm_config.restore, app, previous_config)
        rollback.pop_all()
    try:
        for item in plan["items"]:
            if item.get("cleanup_shared"):
                try:
                    context.deps.remove_shared_bundle(item["name"])
                except (OSError, RuntimeError) as error:
                    print(f"Migration completed; shared {item['name']} was retained: {error}",
                          file=sys.stderr)
        context.deps.sync_mason_records(mason_selection, before=before_packages)
    finally:
        if temp is not None and Path(temp).exists():
            with suppress(OSError):
                shutil.rmtree(temp)
    return plan["items"]


def plan_shared_relocation(app, names=None):
    """Validate moving legacy official releases to ~/.local/opt/<tool>."""
    context = Context(app)
    if names is None:
        names = context.deps.shared_legacy_names()
    items, errors = [], []
    for name in sorted(dict.fromkeys(names)):
        bundle = (context.deps.records.get("files") or {}).get(name)
        if not bundle:
            errors.append(f"{name}: no recorded shared release")
            continue
        directory = Path(bundle.get("directory", ""))
        legacy = context.deps.legacy_shared_destination(name)
        target = context.deps.shared_destination(name)
        link = app.ENTRY.parent / name
        if directory != legacy:
            errors.append(f"{name}: already outside the legacy shared path")
            continue
        if name not in context.deps.releases:
            errors.append(f"{name}: no verified release archive to reinstall")
            continue
        if not context.deps.bundle_unchanged(name):
            errors.append(f"{name}: ownership or contents changed; relocation refused")
            continue
        if os.path.lexists(target):
            errors.append(f"{name}: destination already exists: {target}")
            continue
        try:
            if not link.is_symlink() or not link.resolve().is_relative_to(directory.resolve()):
                errors.append(f"{name}: command entry does not point into the legacy directory")
                continue
            _, problem = context.deps.check(name, link)
            if problem:
                raise RuntimeError(problem)
            context.deps.verify(name, link)
        except (OSError, RuntimeError, sp.SubprocessError) as error:
            errors.append(f"{name}: legacy tool failed verification: {error}")
            continue
        items.append({
            "name": name, "legacy": str(directory), "target": str(target),
            "link": str(link), "size": _size(directory),
            "description": "Reinstall the verified pinned release at the new public path",
        })
    return _json({"kind": "shared-relocation", "items": items, "errors": errors,
                  "names": sorted(dict.fromkeys(names))})


def print_shared_relocation(plan):
    for item in plan["items"]:
        print(f"Relocate shared {item['name']}: {item['legacy']} -> {item['target']}"
              f" ({item['size']} bytes)")
    for error in plan["errors"]:
        print("Cannot relocate: " + error)


def apply_shared_relocation(app, plan):
    if plan.get("errors"):
        raise RuntimeError("; ".join(plan["errors"]))
    if not plan.get("items"):
        return []
    running = activity(app)
    if _active(running):
        raise RuntimeError("Close running RenormTerm work before relocating shared releases: "
                           + _activity_message(running))
    deps = renorm_deps.Dependencies(app)
    for item in plan["items"]:
        deps.relocate_shared(item["name"])
    return plan["items"]


def plan_mason_removal(app, names):
    """Plan explicit removal of named Mason packages, including manual/unknown ones."""
    context = Context(app)
    packages = context.deps.mason_receipts(with_size=True)
    unknown = set(context.deps.mason_unknown())
    items, errors = [], []
    for name in sorted(dict.fromkeys(names)):
        if name in context.required_mason:
            errors.append(f"{name}: used by an enabled feature; disable it before removal")
            continue
        package = packages.get(name)
        if package:
            ownership = "renormterm" if context.deps.mason_owned(name, packages) else "user"
            items.append({"name": name, "path": package["path"],
                          "version": package["version"], "size": package["size"],
                          "receipt_sha256": package["receipt_sha256"],
                          "backend": "Mason", "source": "private", "ownership": ownership})
        elif name in unknown:
            path = app.RUNTIME_DATA / "mason/packages" / name
            items.append({"name": name, "path": str(path), "version": "unverified",
                          "size": _size(path), "receipt_sha256": None,
                          "backend": "Mason", "source": "private",
                          "ownership": "unknown"})
        else:
            errors.append(f"{name}: Mason package not found")
    return _json({"kind": "mason-removal", "items": items, "errors": errors,
                  "names": sorted(dict.fromkeys(names))})


def print_mason_removal(plan):
    for item in plan["items"]:
        print(f"Remove Mason {item['name']}: {item['version']} | {item['ownership']}"
              f" | {item['path']} ({item['size']} bytes)")
    for error in plan["errors"]:
        print("Cannot remove: " + error)


def _mason_clean_paths(app, deps, package, *, include_staging_symlinks):
    if app.DATA.is_symlink():
        raise RuntimeError(f"Unsafe symlinked data directory: {app.DATA}")
    mason = app.RUNTIME_DATA / "mason"
    bin_root = mason / "bin"
    staging = mason / "staging" / package.name
    for path in (package, bin_root / package.name, staging):
        _safe_runtime_parent(app, path)
    links = deps._mason_bin_links(bin_root, package, package)
    for link in links:
        _mason_link_target(app, {"name": package.name}, link)
    if _lexists(staging) and (include_staging_symlinks or not staging.is_symlink()):
        links.append(staging)
    # Keep the package discoverable for retry until its associated paths have moved.
    return [*links, package]


def apply_mason_removal(app, plan):
    if plan.get("errors"):
        raise RuntimeError("; ".join(plan["errors"]))
    if not plan.get("items"):
        return []
    running = activity(app)
    if _active(running):
        raise RuntimeError("Close running RenormTerm work before removing Mason packages: "
                           + _activity_message(running))
    deps = renorm_deps.Dependencies(app)
    packages = deps.mason_receipts()
    unknown = set(deps.mason_unknown())
    paths = []
    for item in plan["items"]:
        current = packages.get(item["name"])
        if item.get("receipt_sha256") is not None:
            if current is None or current["receipt_sha256"] != item["receipt_sha256"]:
                raise RuntimeError(f"Mason package changed after review: {item['name']}")
        elif item["name"] not in unknown:
            raise RuntimeError(f"Mason package changed after review: {item['name']}")
        package = app.RUNTIME_DATA / "mason/packages" / item["name"]
        try:
            unsafe = package.is_symlink() or not package.is_dir() or package.stat().st_uid != os.getuid()
        except OSError as error:
            raise RuntimeError(f"Unsafe Mason package path: {package}: {error}") from error
        if unsafe:
            raise RuntimeError(f"Unsafe Mason package path: {package}")
        paths.extend(_mason_clean_paths(app, deps, package, include_staging_symlinks=False))
    _quarantine(app, paths)
    records = deps.records.setdefault("mason", {})
    for item in plan["items"]:
        records.pop(item["name"], None)
    deps.store()
    _drop_mason_selection(app, [item["name"] for item in plan["items"]])
    return plan["items"]


def clean_mason(app, names, dry_run, confirmed=False):
    if not dry_run:
        _recover_clean(app)
    plan = plan_mason_removal(app, names)
    print_mason_removal(plan)
    if plan["errors"]:
        return plan
    if dry_run:
        return plan
    if not confirmed:
        if not os.isatty(0):
            raise RuntimeError("Use --yes to confirm explicit Mason removal from a script")
        if input("Remove the Mason packages shown above? [y/N] ").strip().lower() not in ("y", "yes"):
            return plan
    apply_mason_removal(app, plan)
    return plan


def _clean_item(category, path, description, blocked=None, kind="path", name=None):
    return {
        "category": category,
        "kind": kind,
        "name": name or (Path(path).name if path else ""),
        "path": str(path) if path else "",
        "description": description,
        "size": _size(path) if path else 0,
        "blocked": blocked,
    }


def select_clean(plan, paths):
    """Restrict a clean plan to explicitly reviewed paths."""
    wanted = {str(Path(path)) for path in paths or ()}
    if not wanted:
        raise RuntimeError("Select at least one item to clean")
    items = []
    for item in plan.get("items", []):
        if item["path"] not in wanted:
            continue
        if item.get("blocked"):
            raise RuntimeError(f"Cannot clean {item['path']}: {item['blocked']}")
        items.append(item)
    missing = wanted - {item["path"] for item in plan.get("items", [])}
    if missing:
        raise RuntimeError("Clean plan no longer contains: " + ", ".join(sorted(missing)))
    result = dict(plan)
    result["items"] = items
    result["selection"] = sorted(wanted)
    result["total"] = sum(item["size"] for item in items)
    return result


def _candidate_items(app):
    items, notices = [], []
    for path in sorted(app.DATA.glob(".candidate-*")):
        try:
            if path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid():
                continue
        except OSError:
            continue
        if (path / "previous").is_dir() and (not app.RUNTIME_DATA.exists() or (path / "runtime").exists()):
            notices.append(f"Keep {path}: contains the previous runtime")
            continue
        items.append(_clean_item("runtime", path, "Incomplete runtime swap"))
    return items, notices


def _stale_previews(app):
    items = []
    previews = [app.CACHE / "preview"]
    workspaces = app.CACHE / "workspaces"
    if workspaces.is_dir() and not workspaces.is_symlink():
        try:
            previews.extend(path / "preview" for path in workspaces.iterdir()
                            if path.name.startswith(app.APP + "-") and not path.is_symlink())
        except OSError:
            pass
    for preview in previews:
        if not preview.is_dir() or preview.is_symlink():
            continue
        try:
            entries = list(preview.iterdir())
        except OSError:
            continue
        for path in entries:
            if path.name.isdecimal() and app.host.preview_ended(path.name):
                items.append(_clean_item("cache", path, "Ended preview session"))
    return items


def _clean_journal(app):
    return app.STATE / "clean-journal.json"


@contextmanager
def _open_clean_directory(path):
    # Darwin exposes the standard temporary-directory paths through system aliases.
    parts = path.parts[1:]
    if sys.platform == "darwin" and parts and parts[0] in ("tmp", "var"):
        alias = Path("/") / parts[0]
        if alias.is_symlink() and alias.readlink() == Path("private") / parts[0]:
            parts = ("private", *parts)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in parts:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                yield None
                return
            except OSError as error:
                raise OSError(f"unsafe or unreadable Clean parent {path}: {error}") from error
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _clean_recovery_allows_directory(app, path):
    """Check the original path against the targets emitted by the Clean callers."""
    runtime, cache, state = app.RUNTIME_DATA, app.CACHE, app.STATE
    parent = path.parent
    if parent == renorm_managed.store(app) / "versions" and renorm_deployment.digest(path.name):
        return True
    if (path in (app.DATA, cache)
            or (parent == app.DATA and path.name.startswith(".candidate-"))
            or parent in (runtime / "lazy", runtime / "tools",
                          runtime / "mason/packages", runtime / "mason/staging")
            or (parent == cache and path.name in ("nvim", "npm", "zellij-home", "zellij-runtime"))
            or (parent == state and path.name in
                ("nvim", "zellij", "lazygit", "termpdf", "multiplexer", "managed"))):
        return True
    if parent.name == "preview" and path.name.isdecimal():
        workspace = parent.parent
        if (workspace == cache or
                (workspace.parent == cache / "workspaces" and workspace.name.startswith(app.APP + "-"))):
            return True
    if (parent in (runtime / "commands", runtime / "mason/bin")
            or (parent == state / "nvim" and path.name.endswith(".1"))
            or path == state / "dependencies.json"
            or (path != app.CONFIG and path.is_relative_to(app.CONFIG))):
        return False
    if path == Path(app.zellij_env(False)["ZELLIJ_SOCKET_DIR"]):
        return True
    raise ValueError(f"original path is outside the Clean scope: {path}")


def _clean_recovery_entries(app, entries):
    if not isinstance(entries, list):
        raise ValueError("expected a list of Clean entries")
    paths = []
    for entry in entries:
        if (not isinstance(entry, dict) or entry.keys() != {"path", "quarantine"}
                or not all(isinstance(value, str) and "\0" not in value for value in entry.values())):
            raise ValueError("expected a Clean entry with path and quarantine strings")
        original, quarantine = (Path(entry[key]) for key in ("path", "quarantine"))
        for key, path in (("path", original), ("quarantine", quarantine)):
            if path.anchor != "/" or not path.name or ".." in path.parts or str(path) != entry[key]:
                raise ValueError(f"invalid {key}: {entry[key]!r}")
        prefix = re.match(r"\.renorm-clean-[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}-", quarantine.name)
        if (quarantine.parent != original.parent or prefix is None
                or quarantine.name[prefix.end():] != original.name):
            raise ValueError(f"quarantine path does not match original: {quarantine} for {original}")
        paths.append((original, quarantine, _clean_recovery_allows_directory(app, original)))
    return paths


def _clean_recovery_mode(directory, quarantine, allow_directory):
    if directory is None:
        return None
    try:
        mode = os.stat(quarantine.name, dir_fd=directory, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return None
    if stat.S_ISDIR(mode) and not allow_directory:
        raise ValueError(f"unexpected quarantine directory: {quarantine}")
    return mode


def _recover_clean(app, *, dry=False):
    journal = _clean_journal(app)
    try:
        with _open_clean_directory(journal.parent) as state:
            if state is None:
                return []
            try:
                fd = os.open(journal.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=state)
            except FileNotFoundError:
                return []
            with os.fdopen(fd, encoding="utf-8") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError("expected a regular Clean journal")
                data = json.load(stream)
            if isinstance(data, list):
                phase, rows = "deleting", data  # Legacy deletion journal.
            elif (isinstance(data, dict) and data.keys() == {"phase", "entries"}
                  and data["phase"] in ("staging", "deleting")):
                phase, rows = data["phase"], data["entries"]
            else:
                raise ValueError("invalid Clean journal")
            entries = _clean_recovery_entries(app, rows)
            pending = []
            for original, quarantine, allow_directory in entries:
                with _open_clean_directory(quarantine.parent) as directory:
                    mode = _clean_recovery_mode(directory, quarantine, allow_directory)
                    if mode is not None:
                        if phase == "staging" and _clean_recovery_mode(directory, original, allow_directory) is not None:
                            raise ValueError(f"Clean original path was replaced: {original}")
                        pending.append((original, quarantine, allow_directory, mode))
            if dry:
                return [(path, mode) for _original, path, _allow_directory, mode in pending]

            if phase == "staging":
                pending.reverse()
            for original, quarantine, allow_directory, _mode in pending:
                with _open_clean_directory(quarantine.parent) as directory:
                    mode = _clean_recovery_mode(directory, quarantine, allow_directory)
                    if mode is None:
                        continue
                    if phase == "staging":
                        if _clean_recovery_mode(directory, original, allow_directory) is not None:
                            raise ValueError(f"Clean original path was replaced: {original}")
                        os.rename(quarantine.name, original.name, src_dir_fd=directory, dst_dir_fd=directory)
                    elif stat.S_ISDIR(mode):
                        shutil.rmtree(quarantine.name, dir_fd=directory)
                    else:
                        os.unlink(quarantine.name, dir_fd=directory)
            os.unlink(journal.name, dir_fd=state)
            return []
    except (OSError, ValueError) as error:
        raise RuntimeError(f"Could not recover Clean journal {journal}: {error}") from error


def plan_clean(app):
    context = Context(app)
    running = activity(app)
    blocked = None if not _active(running) else _activity_message(running)
    items, notices = _candidate_items(app)
    items.extend(_stale_previews(app))
    plugins = json.loads((app.ROOT / "config/nvim/lazy-lock.json").read_text())
    lazy = app.RUNTIME_DATA / "lazy"
    if lazy.is_dir() and not lazy.is_symlink():
        for path in sorted(lazy.glob("*")):
            if (path.is_dir() and not path.is_symlink() and path.name not in plugins
                    and (path / ".git").exists()):
                items.append(_clean_item("runtime", path, "Plugin not in the current lock",
                                         blocked=blocked))
    for name, info in sorted(context.deps.private_tools(with_size=True).items()):
        if name in context.required:
            continue
        items.append(_clean_item("private", Path(info["directory"]),
                                 f"Private {name} is not used by enabled features",
                                 blocked=blocked, name=name))
        command = app.RUNTIME_DATA / "commands" / name
        if command.is_file() or command.is_symlink():
            items.append(_clean_item("private", command, f"Stale command wrapper for {name}",
                                     blocked=blocked, name=name))
    packages = context.deps.mason_receipts(with_size=True)
    for name, package in sorted(packages.items()):
        if name in context.required_mason:
            continue
        if context.deps.mason_owned(name, packages):
            items.append(_clean_item("mason", Path(package["path"]),
                                     f"Managed Mason package {name} is no longer selected",
                                     blocked=blocked, name=name))
        else:
            notices.append(f"Keep manual Mason package {name}")
    for name in context.deps.mason_unknown():
        if name not in context.required_mason:
            notices.append(f"Keep Mason package with unverified ownership {name}")
    for name in sorted(context.catalog.retained_tools(context.config)):
        notices.append(f"Keep retained package {name} and its runtime dependencies")
    for name in sorted(context.catalog.retention_runtime(context.config)):
        notices.append(f"Keep runtime dependency used by retained packages: {name}")
    cache = app.CACHE
    if not cache.is_symlink():
        for name in ("nvim", "npm", "zellij-home", "zellij-runtime"):
            path = cache / name
            if path.is_dir() and not path.is_symlink():
                items.append(_clean_item("cache", path, f"Rebuildable cache: {name}", blocked=blocked))
    logs = app.STATE / "nvim"
    if logs.is_dir() and not logs.is_symlink():
        for path in sorted(logs.glob("*.1")):
            if path.is_file() and not path.is_symlink():
                items.append(_clean_item("logs", path, "Rotated Neovim log"))
    try:
        items.extend(_clean_item("application", root, "Inactive owned application artifact")
                     for root in renorm_managed.cleanup_candidates(app))
    except (OSError, RuntimeError) as error:
        notices.append(f"Application cleanup is unavailable: {error}")
    for path, mode in _recover_clean(app, dry=True):
        item = _clean_item("recovery", None, "Interrupted clean transaction", name=path.name)
        item.update(path=str(path), size=0 if stat.S_ISLNK(mode) else _size(path))
        items.append(item)
    return _json({"kind": "clean", "items": items, "notices": notices,
                  "total": sum(item["size"] for item in items if not item["blocked"]),
                  "blocked": blocked, "running": running})


def _quarantine(app, paths):
    entries = [{"path": str(path),
                "quarantine": str(path.with_name(f".renorm-clean-{uuid.uuid4().hex}-{path.name}"))}
               for path in paths]
    journal = _clean_journal(app)
    try:
        journal.lstat()
    except FileNotFoundError:
        pass
    else:
        raise RuntimeError(f"Recover the existing Clean journal before writing: {journal}")
    app.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    def write(phase):
        app.Manager.write_file(journal, json.dumps({"phase": phase, "entries": entries}, indent=2) + "\n")

    write("staging")
    try:
        for entry in entries:
            path, quarantine = Path(entry["path"]), Path(entry["quarantine"])
            if not os.path.lexists(path):
                continue
            if os.path.lexists(quarantine):
                raise RuntimeError(f"Clean quarantine already exists: {quarantine}")
            path.rename(quarantine)
        write("deleting")
    except BaseException:
        # The journal is authoritative even if the phase write succeeded just
        # before an error. Recovery preserves it on any uncertain restoration.
        _recover_clean(app)
        raise
    _recover_clean(app)


def _drop_mason_selection(app, names):
    selected = app.RUNTIME_DATA / "mason-selected.txt"
    if not selected.is_file() or selected.is_symlink() or not names:
        return
    wanted = [line for line in selected.read_text().splitlines() if line and line not in names]
    app.Manager.write_file(selected, "".join(name + "\n" for name in wanted))


def _drop_runtime_records(app, names):
    path = app.RUNTIME_DATA / "dependencies.json"
    if not path.is_file() or not names:
        return
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return
    changed = False
    for section in ("selected", "verified", "releases"):
        values = data.get(section)
        if not isinstance(values, dict):
            continue
        for name in names:
            if name in values:
                values.pop(name)
                changed = True
    if changed:
        app.Manager.write_file(path, json.dumps(data, indent=2) + "\n")


def apply_clean(app, plan):
    running = activity(app)
    if _active(running):
        selected = plan.get("selection")
        plan = plan_clean(app)
        if selected is not None:
            available = {item["path"] for item in plan["items"]}
            plan = select_clean(plan, [path for path in selected if path in available])
            if not plan["items"]:
                return plan
    _recover_clean(app)
    deps = renorm_deps.Dependencies(app)
    required = Context(app).required
    packages = deps.mason_receipts()
    paths, mason, private = [], [], set()
    applications = None
    for item in plan["items"]:
        if item.get("blocked"):
            print(f"Keep {item['path']}: {item['blocked']}")
            continue
        if item["category"] == "recovery":
            continue  # Existing journal entries have already been handled by recovery.
        path = Path(item["path"])
        if item["category"] in ("private", "mason") and item.get("name") in required:
            print(f"Keep {path}: now required by enabled features")
            item["skipped"] = True
            continue
        if item["category"] == "application":
            if applications is None:
                applications = set(renorm_managed.cleanup_candidates(app))
            if path not in applications:
                item["skipped"] = True
                continue
            paths.append(path)
            continue
        if item["category"] == "mason":
            name = item["name"]
            package = app.RUNTIME_DATA / "mason/packages" / name
            if path != package:
                raise RuntimeError(f"Unexpected Mason package path: {path}")
            if (not deps.mason_owned(name, packages)
                    or package.is_symlink() or not package.is_dir()):
                print(f"Keep {path}: Mason ownership changed")
                item["skipped"] = True
                continue
            paths.extend(_mason_clean_paths(app, deps, package, include_staging_symlinks=True))
            mason.append(name)
        elif item["category"] == "private" and item["kind"] == "path":
            private.add(item["name"])
            paths.append(path)
        elif path.exists() or path.is_symlink():
            paths.append(path)
    if paths:
        _quarantine(app, paths)
    if private:
        _drop_runtime_records(app, private)
    if mason:
        records = deps.records.setdefault("mason", {})
        for name in mason:
            records.pop(name, None)
        deps.store()
        _drop_mason_selection(app, mason)
    for item in plan["items"]:
        print(f"Removed {item['path']} ({item['size']} bytes)"
              if not (item.get("blocked") or item.get("skipped")) else f"Retained {item['path']}")
    for notice in plan.get("notices", []):
        print(notice)
    return plan


def clean(app, dry_run, select=()):
    control = app.manager()
    if control.store.exists():
        try:
            if app.host.MANAGED and hasattr(control, "reap"):
                control.reap(dry=dry_run)
            elif app.host.DARWIN and hasattr(control, "clean_exits"):
                control.clean_exits(dry=dry_run)
        except (OSError, RuntimeError, sp.SubprocessError) as error:
            print(f"Terminal cleanup deferred: {error}", file=sys.stderr)
    if not dry_run:
        _recover_clean(app)
    plan = plan_clean(app)
    if select:
        plan = select_clean(plan, select)
    if dry_run:
        print_clean(plan)
        return plan
    return apply_clean(app, plan)


def print_clean(plan):
    total = 0
    for item in plan["items"]:
        state = "keep" if item.get("blocked") else "remove"
        total += 0 if item.get("blocked") else item["size"]
        print(f"{state:6} {item['category']:8} {item['path']} ({item['size']} bytes) - {item['description']}")
    for notice in plan.get("notices", []):
        print(notice)
    if plan.get("blocked"):
        print("Live components block private and Mason removal: " + plan["blocked"])
    print(f"Total removable: {total} bytes")


def deployment_terminal_rows(app):
    control = app.manager()
    if not os.path.lexists(control.store):
        return control, []
    try:
        return control, [row for row in control.terminals() if row["task"] != "Saved"]
    except (OSError, RuntimeError, sp.SubprocessError) as error:
        raise RuntimeError("Cannot verify terminal state for deployment") from error


def deployment_eligible_rows(control, rows):
    try:
        with control.locked() as state:
            closed = {name for name, record in state["workspaces"].items() if record.get("closed")}
    except (OSError, RuntimeError, sp.SubprocessError) as error:
        raise RuntimeError("Cannot verify workspace state for deployment") from error
    return [row for row in rows if row["task"] == "IDLE" and not row.get("pinned")
            and not row.get("release_requested") and not row.get("release_error")
            and row["workspace"] in closed]


def deployment_eligible(app):
    try:
        control, rows = deployment_terminal_rows(app)
        if not rows:
            return []
        return deployment_eligible_rows(control, rows)
    except (OSError, RuntimeError, sp.SubprocessError, AttributeError):
        return []


def installed_reclaim_status(app):
    """Validate the installed artifact's receipt with its own read-only code."""
    manifest = app.manifest()
    root = manifest.get("root")
    artifact_id = manifest.get("artifact_id")
    if (not isinstance(root, str) or not Path(root).is_dir()
            or not isinstance(artifact_id, str) or not re.fullmatch(r"[0-9a-f]{64}", artifact_id)
            or Path(root).name != artifact_id):
        return "unverifiable", "the installed application identity is inconsistent", False
    entry = Path(root) / "bin/renorm"
    if not entry.is_file():
        return "unverifiable", "the installed application entry is unavailable", False
    receipt = app.manager().store / "reclaim-verified"
    if receipt.is_symlink() or not receipt.is_file():
        return "missing", "the installed host receipt has not been recorded", True
    script = """import importlib.machinery, importlib.util, json, os, sys
entry = sys.argv[1]
sys.path.insert(0, os.path.dirname(entry))
loader = importlib.machinery.SourceFileLoader("renorm_installed_status", entry)
spec = importlib.util.spec_from_loader(loader.name, loader)
module = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = module
spec.loader.exec_module(module)
import renorm_reclaim
valid, reason = renorm_reclaim.status(module.manager())
print(json.dumps({"valid": bool(valid), "reason": str(reason),
                  "readline": bool(hasattr(module.Manager, "terminal_input_path")
                                     and hasattr(renorm_reclaim, "readline_state")
                                     and os.path.isfile(os.path.join(
                                         os.path.dirname(os.path.dirname(entry)),
                                         "config/shell/readline_state.c")))}))
"""
    try:
        result = sp.run([sys.executable, "-B", "-c", script, str(entry)],
                        capture_output=True, text=True, timeout=10, env=app.editor_env())
    except (OSError, sp.SubprocessError) as error:
        return "unverifiable", f"the installed receipt query failed: {error}", False
    if result.returncode:
        return "unverifiable", (result.stderr.strip() or "the installed receipt query failed"), False
    try:
        answer = json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return "unverifiable", "the installed receipt query returned no result", False
    readline = bool(answer.get("readline"))
    if answer.get("valid") is True:
        return "valid", "", readline
    reason = str(answer.get("reason") or "the installed host receipt is invalid")
    if "have not been recorded" in reason:
        return "missing", reason, readline
    return "invalid", reason, readline


def deployment_reclaim_reason(app, row):
    """Return why a closed IDLE terminal cannot be reclaimed right now."""
    if app.host.DARWIN:
        # macOS reclaims through the cooperative FIFO. Linux receipts, cgroups
        # and Bash Readline state are not evidence for a macOS runtime.
        return None
    if not app.host.MANAGED:
        return "automatic reclamation is unavailable on this host"
    control = app.manager()
    manifest_root = app.manifest().get("root")
    # During deployment this code runs from the incoming artifact. Its safety
    # fingerprint is not the installed worker's fingerprint; let the installed
    # worker validate its own receipt and receipt-bound state.
    if (not isinstance(manifest_root, str)
            or os.path.realpath(app.ROOT) == os.path.realpath(manifest_root)):
        ok, reason = reclaim.status(control)
        if not ok:
            return f"automatic reclamation is unavailable: {reason}"
    else:
        state, reason, readline = installed_reclaim_status(app)
        if state != "valid":
            return f"installed reaper receipt is {state}: {reason}"
        if not readline:
            return "installed reaper lacks Readline input safety capability"
    # Pane removal also unlinks the checkpoint and Readline state. Observe
    # them under the same project lock used by the periodic reaper.
    with control.locked():
        live = control.live()
        if live is None:
            return "the private terminal backend is unverifiable"
        current = live.get(row["id"])
        if current is None:
            return "the terminal pane is no longer live"
        if current[0] or current[1] or current[4]:
            return "the terminal pane is attached, dead or input-disabled"
        state, identity, detail = reclaim.diagnose(control, row["id"], current)
        if state != "IDLE":
            return f"the terminal is {state} ({detail})"
        try:
            if reclaim.pending_input(current[3]):
                return "the kernel TTY input queue is not empty"
        except (OSError, IndexError):
            return "the terminal TTY is unavailable"
        editing_reason = reclaim.input_retention(control, row["id"], identity)
        if editing_reason:
            return editing_reason
        try:
            if reclaim.escaped_processes(identity, current[2]):
                return "an escaped process belongs to the terminal"
        except (OSError, RuntimeError, sp.SubprocessError):
            return "escaped processes cannot be verified"
    return None


def _unit_active(control, unit):
    return control.systemctl("is-active", unit).stdout.strip() in ("active", "activating", "reloading")


def _wait_service_inactive(control, service, timeout=12):
    deadline = time.monotonic() + timeout
    while _unit_active(control, service):
        if time.monotonic() >= deadline:
            return False
        time.sleep(.1)
    return True


def _exec_matches(value, entry, args):
    commands = re.findall(r"\{([^{}]*)\}", value) or [value]
    for command in commands:
        path = re.search(r"(?:^|[;\s])path=([^;\s]+)", command)
        argv = re.search(r"argv\[\]=(.*?)(?:\s*;\s*|$)", command)
        if not path or not argv:
            return False
        try:
            actual = shlex.split(argv.group(1).strip())
        except ValueError:
            return False
        if path.group(1) != entry or actual != [entry, *args]:
            return False
    return bool(commands)


def _installed_reaper_unit(control, installed):
    service = control.reaper + ".service"
    result = control.systemctl("show", service, "-p", "ExecStart", "-p", "ExecStopPost")
    if result.returncode:
        return False
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    entry = str(Path(installed) / "bin/renorm")
    return (_exec_matches(fields.get("ExecStart", ""), entry, ["_reap_terminals", "automatic"])
            and _exec_matches(fields.get("ExecStopPost", ""), entry, ["_thaw_terminal"]))


def _reaper_timer_snapshot(control, timer, service):
    timer_result = control.systemctl("show", timer, "-p", "TimersMonotonic")
    service_result = control.systemctl("show", service, "-p", "ExecStart", "-p", "ExecStopPost",
                                       "-p", "RuntimeMaxUSec", "-p", "TimeoutStopUSec")
    fields = {}
    for result in (timer_result, service_result):
        if result.returncode:
            return None
        fields.update(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    timers = fields.get("TimersMonotonic", "")
    active = re.search(r"OnActiveUSec=([^ ;]+)", timers)
    inactive = re.search(r"OnUnitInactiveUSec=([^ ;]+)", timers)
    return {
        "active": active.group(1) if active else "30s",
        "inactive": inactive.group(1) if inactive else None,
        "runtime": fields.get("RuntimeMaxUSec", "8s"),
        "timeout": fields.get("TimeoutStopUSec", "2s"),
    }


def _restore_reaper_timer(control, installed, snapshot):
    entry = str(Path(installed) / "bin/renorm")
    options = ["--no-block", "--unit", control.reaper,
               f"--on-active={snapshot['active']}",
               "--timer-property=AccuracySec=1s",
               "--property=Type=exec", f"--property=RuntimeMaxSec={snapshot['runtime']}",
               f"--property=TimeoutStopSec={snapshot['timeout']}",
               f"--property=ExecStopPost=:{entry} _thaw_terminal"]
    if snapshot.get("inactive"):
        options += [f"--on-unit-inactive={snapshot['inactive']}"]
    result = sp.run(control.worker_args(*options) + ["--", entry, "_reap_terminals", "automatic"],
                    capture_output=True, text=True, timeout=10)
    return result.returncode == 0 and _unit_active(control, control.reaper + ".timer")


def _old_deployment_links_match(app, installed, manifest):
    links = manifest.get("links")
    if not isinstance(links, dict) or not links:
        return False
    try:
        expected = {str(path): str(target) for path, target in app.paths(Path(installed)).items()}
        if links != expected:
            return False
        actual = {path: renorm_managed.link_value(Path(path)) for path in expected}
    except (OSError, RuntimeError, ValueError):
        return False
    return actual == expected


@contextmanager
def reaper_quiescence(app):
    """Stop the installed periodic timer before activation, restoring on failure."""
    if app.host.DARWIN or not app.host.MANAGED:
        yield
        return
    control = app.manager()
    timer = control.reaper + ".timer"
    service = control.reaper + ".service"
    timer_was_active = _unit_active(control, timer)
    service_was_active = _unit_active(control, service)
    baseline = app.manifest()
    installed = baseline.get("root")
    snapshot = _reaper_timer_snapshot(control, timer, service) if timer_was_active else None
    timer_stopped = False
    try:
        if service_was_active and not _wait_service_inactive(control, service):
            raise RuntimeError("The installed reaper worker is still active; wait for it to finish")
        if timer_was_active or service_was_active:
            if not isinstance(installed, str) or not Path(installed).is_dir():
                raise RuntimeError("The installed application root is unavailable for reaper ownership")
            if not _installed_reaper_unit(control, installed):
                raise RuntimeError("The installed reaper unit does not belong to the active artifact")
        if timer_was_active:
            stopped = control.systemctl("stop", timer, timeout=5)
            timer_stopped = not _unit_active(control, timer)
            if stopped.returncode or not timer_stopped:
                raise RuntimeError(stopped.stderr.strip() or "Could not stop the installed reaper timer")
            if not _wait_service_inactive(control, service):
                raise RuntimeError("The installed reaper worker did not exit before activation")
        if os.path.lexists(control.store / "frozen-terminal.json"):
            raise RuntimeError("A frozen terminal reclamation is still pending; thaw it before activation")
        yield
    except BaseException:
        try:
            current = app.manifest()
        except (OSError, ValueError):
            current = None
        committed = not isinstance(current, dict) or (
            current.get("artifact_id") != baseline.get("artifact_id")
            or current.get("root") != baseline.get("root"))
        old_safe = False
        if isinstance(installed, str) and Path(installed).is_dir() and Path(installed, "bin/renorm").is_file():
            if baseline.get("application_owner") == "renormterm":
                try:
                    owner = deployment.read_json(Path(installed), deployment.OWNER)
                except (OSError, ValueError):
                    owner = None
                old_safe = bool(owner and owner.get("artifact_id") == baseline.get("artifact_id"))
            else:
                old_safe = True
        if old_safe:
            try:
                old_safe = not renorm_managed.pending(app)
            except (OSError, ValueError):
                old_safe = False
        if old_safe:
            old_safe = _old_deployment_links_match(app, installed, baseline)
        if timer_was_active and timer_stopped and not committed and old_safe:
            if not snapshot or not _restore_reaper_timer(control, installed, snapshot):
                raise RuntimeError("Could not restore the previous reaper timer") from sys.exc_info()[1]
        raise


def deployment_reclaim(app):
    control = app.manager()
    manifest = app.manifest()
    if manifest.get("lifecycle", 1) < renorm_managed.LIFECYCLE:
        return
    if app.host.DARWIN:
        if hasattr(control, "reclaim_closed"):
            control.reclaim_closed()
        if hasattr(control, "clean_exits"):
            control.clean_exits()
        return
    if not app.host.MANAGED:
        return
    root = manifest.get("root")
    if not isinstance(root, str) or not Path(root).is_dir() or manifest.get("lifecycle", 1) < renorm_managed.LIFECYCLE:
        return
    entry = Path(root) / "bin/renorm"
    service = control.reaper + ".service"
    timer = control.reaper + ".timer"
    control, rows = deployment_terminal_rows(app)
    eligible = deployment_eligible_rows(control, rows)
    if not rows:
        return
    reasons = {row["id"]: deployment_reclaim_reason(app, row) for row in eligible}
    ready = [row for row in eligible if reasons[row["id"]] is None]
    unavailable = [text for text in reasons.values()
                   if text and text.startswith(("automatic reclamation is unavailable",
                                               "installed reaper receipt is "))]
    if unavailable:
        raise RuntimeError("Cannot reclaim closed terminals: " + "; ".join(sorted(set(unavailable))))
    if ready and (_unit_active(control, timer) or _unit_active(control, service)):
        installed = manifest.get("root")
        if not isinstance(installed, str) or not Path(installed).is_dir() or not _installed_reaper_unit(control, installed):
            raise RuntimeError("The existing reaper unit does not belong to the installed artifact")
    if ready:
        before_timer = control.systemctl("is-active", timer).stdout.strip()
        try:
            previous = len(ready)
            for attempt in range(3):
                result = sp.run([str(entry), "_schedule_reap"], capture_output=True, text=True,
                                timeout=10, env=app.editor_env())
                if result.returncode:
                    raise RuntimeError(result.stderr.strip() or "Could not start the installed reaper")
                started = control.systemctl("start", "--wait", service, timeout=12)
                if started.returncode:
                    raise RuntimeError(started.stderr.strip() or "Installed reaper did not finish")
                if control.systemctl("show", "-p", "Result", "--value", service).stdout.strip() not in ("success", ""):
                    raise RuntimeError("Installed reaper failed")
                control, rows = deployment_terminal_rows(app)
                remaining = deployment_eligible_rows(control, rows)
                ready = [row for row in remaining
                         if deployment_reclaim_reason(app, row) is None]
                if not ready:
                    break
                if len(ready) >= previous:
                    break
                previous = len(ready)
        finally:
            control.systemctl("stop", service, timeout=3)
            if before_timer in ("active", "activating"):
                control.systemctl("start", timer, timeout=3)
            else:
                control.systemctl("stop", timer, timeout=3)
    settled = sp.run([str(entry), "_reap_terminals"], capture_output=True, text=True,
                     timeout=10, env=app.editor_env())
    if settled.returncode:
        raise RuntimeError(settled.stderr.strip() or "Installed reaper settlement failed")
    control, rows = deployment_terminal_rows(app)
    remaining = [row for row in rows if row["task"] != "Saved"]
    if remaining:
        details = []
        for row in remaining:
            if row.get("pinned"):
                reason = "pinned"
            elif row.get("release_requested"):
                reason = "release is still in progress"
            elif row.get("release_error"):
                reason = f'release failed: {row["release_error"]}'
            else:
                reason = deployment_reclaim_reason(app, row) or "safely reclaimable"
            details.append(f'{row["name"]} (workspace {row["workspace"]}, id {row["id"]}, '
                           f'state {row["task"]}: {reason})')
        raise RuntimeError("Terminal reclamation did not finish: " + "; ".join(details))


def _uninstall_blockers(app, *, defer_eligible=False):
    control = app.manager()
    messages = []
    eligible = []
    ready = []
    terminals = []
    if os.path.lexists(control.store):
        try:
            terminals = [row for row in control.terminals() if row["task"] != "Saved"]
            with control.locked() as state:
                closed = {name for name, record in state["workspaces"].items() if record.get("closed")}
            eligible = [row for row in terminals
                        if row["task"] == "IDLE" and not row.get("pinned")
                        and not row.get("release_requested") and not row.get("release_error")
                        and row["workspace"] in closed]
            reasons = {}
            if defer_eligible:
                reasons = {row["id"]: deployment_reclaim_reason(app, row) for row in eligible}
                ready = [row for row in eligible if reasons[row["id"]] is None]
                terminals = [row for row in terminals if row not in ready]
            live = control.live()
            observed = control.terminals()
            if defer_eligible:
                # The periodic reaper may have settled a terminal since the
                # initial listing. Only verified Saved rows clear blockers.
                saved = {row["id"] for row in observed if row["task"] == "Saved"}
                terminals = [row for row in terminals if row["id"] not in saved]
            for row in terminals:
                reason = reasons.get(row["id"]) or row.get("reason", "unknown")
                messages.append(
                    f'terminal \'{row.get("name", row["id"])}\' '
                    f'(workspace \'{row["workspace"]}\', id={row["id"]}) '
                    f'state={row["task"]} reason={reason}'
                    f' pinned={"true" if row.get("pinned") else "false"} (task state is unverified)')
            if (terminals or eligible) and app.manifest().get("lifecycle", 1) < renorm_managed.LIFECYCLE:
                messages.append("installed application predates the current terminal history contract; "
                                "settle or back up these terminals before switching")
            known = {row["id"] for row in observed}
            if live is None:
                messages.append("Could not verify the private terminal backend")
            elif set(live) - known:
                messages.append(f"unverified terminal backend: {len(set(live) - known)} pane(s)")
        except (OSError, RuntimeError, sp.SubprocessError, AttributeError):
            messages.append("persistent terminal state is unverified")
    try:
        sessions = control.zellij_sessions(make_runtime=False) if control.socket.parent.exists() else {}
    except (OSError, sp.SubprocessError):
        sessions = None
    if sessions is None:
        messages.append("Could not verify active RenormTerm sessions")
    else:
        active = sorted(name for name, live in sessions.items() if live)
        if active:
            labels, _details = _session_labels(app, control, active)
            messages.append("active workspaces: " + ", ".join(labels))
    if app.host.MANAGED and control.store.exists():
        try:
            backend = control.scope("backend") != set()
            if ((backend and not (defer_eligible and ready and not terminals))
                    or any((control.store / file).exists()
                           for file in ("frozen-terminal.json", "explicit-terminal-guard.json"))):
                messages.append("private terminal backend or reclamation state is active or unverified")
        except (OSError, RuntimeError, sp.SubprocessError):
            messages.append("private terminal backend state is unverified")
    running = activity(app)
    if running["previews"]:
        messages.append("running previews: " + str(len(running["previews"])))
    if running["unknown"] and not messages:
        messages.append("unverified process state")
    return messages


def _category_paths(app, selected):
    items = []
    if "runtime" in selected and app.DATA.is_dir() and not app.DATA.is_symlink():
        items.append(_clean_item("runtime", app.DATA, "Private runtime and editor data"))
    if "cache" in selected and app.CACHE.is_dir() and not app.CACHE.is_symlink():
        items.append(_clean_item("cache", app.CACHE, "Caches and compiled Lua"))
    sockets = Path(app.zellij_env(False)["ZELLIJ_SOCKET_DIR"])
    if "cache" in selected and sockets.is_dir() and not sockets.is_symlink():
        items.append(_clean_item("cache", sockets, "Zellij runtime sockets"))
    if "state" in selected:
        for name in ("nvim", "zellij", "lazygit", "termpdf", "multiplexer"):
            path = app.STATE / name
            if path.is_dir() and not path.is_symlink():
                items.append(_clean_item("state", path, "Transient editor state"))
    if "recovery" in selected:
        store = app.manager().store
        if store.is_dir() and not store.is_symlink():
            count = 0
            try:
                with app.manager().locked() as state:
                    count = len(state["workspaces"]) + len(state["terminals"])
            except (OSError, RuntimeError):
                pass
            items.append(_clean_item("recovery", store,
                                     f"Saved project and terminal recovery data ({count} records)"))
    if "ownership" in selected:
        receipt = app.STATE / "dependencies.json"
        if receipt.is_file() and not receipt.is_symlink():
            items.append(_clean_item("ownership", receipt, "Shared dependency ownership records"))
    if "config" in selected and app.CONFIG.is_dir() and not app.CONFIG.is_symlink():
        for path in sorted(app.CONFIG.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            items.append(_clean_item("config", path, "User configuration"))
    return items


def _unowned_uninstall_mason(deps):
    directory = deps.app.RUNTIME_DATA / "mason/packages"
    try:
        names = sorted(entry.name for entry in directory.iterdir())
    except FileNotFoundError:
        return []
    packages = deps.mason_receipts()
    return [name for name in names if not deps.mason_owned(name, packages)]


def _prune_application_store(app):
    """Remove only empty, user-owned application directories left by uninstall."""
    versions = renorm_managed.store(app) / "versions"
    for path in (versions, versions.parent):
        try:
            renorm_managed.private_directory(path)
            path.rmdir()
        except (OSError, RuntimeError):
            continue
        print(f"Remove {path}")


def plan_uninstall(app, remove=(), keep=(), remove_shared=(), confirm_shared=False):
    remove = set(remove or ())
    keep = set(keep or ())
    unknown = (remove | keep) - CATEGORIES
    if unknown:
        raise RuntimeError("Unknown uninstall categories: " + ", ".join(sorted(unknown)))
    deps = renorm_deps.Dependencies(app)
    shared = sorted(set(remove_shared or ()))
    eligible = deps.shared_eligible_names()
    if not set(shared) <= eligible:
        raise RuntimeError("Shared removal is unavailable for: "
                           + ", ".join(sorted(set(shared) - eligible)))
    current = app.manifest() if hasattr(app, "manifest") else {}
    deployment = renorm_deployment.inspect(app, current)
    if current and not deployment["registered"]:
        raise RuntimeError("Deployment points to a different application or artifact")
    if deployment["owner"] == "external":
        raise RuntimeError("The application is externally managed")
    retry_application = (not current and deployment["owner"] == "renormterm"
                         and not any(os.path.lexists(path) for path in app.paths()))
    default = DEFAULT_REMOVE | ({"application"} if deployment["owner"] == "renormterm" else set())
    selected = ((default | remove) if current else (remove - {"links"})) - keep
    if retry_application and "application" not in keep:
        selected.add("application")
    if deployment["owner"] != "renormterm" or ("links" not in selected and not retry_application):
        selected.discard("application")
    items = _category_paths(app, selected) if selected else []
    if "application" in selected:
        items.extend(_clean_item("application", root, "Owned application artifact")
                     for root in renorm_managed.cleanup_candidates(app, include_retained=True))
    if "links" in selected:
        links = [path for path in app.paths() if app.owned_link(path, current.get("links", {}))]
        items.extend(_clean_item("links", path, "Deployment link") for path in links)
    if deployment["artifact"] and any(
        item["category"] not in ("links", "application") and app.ROOT.is_relative_to(Path(item["path"]).resolve())
        for item in items
    ):
        raise RuntimeError("Uninstall paths overlap the application directory")
    removing_runtime = any(item["category"] == "runtime" for item in items)
    private = sorted(deps.private_tools()) if removing_runtime else []
    manual_mason = _unowned_uninstall_mason(deps) if removing_runtime else []
    blockers = _uninstall_blockers(app) if current or items else []
    if manual_mason and "manual-mason" not in selected:
        blockers.append("Manual Mason packages would be removed with the runtime: "
                        + ", ".join(manual_mason) + ". Use --remove manual-mason to confirm")
    return _json({
        "kind": "uninstall", "registered": bool(current), "items": items,
        "retained": sorted(CATEGORIES - selected), "remove": sorted(selected),
        "blockers": blockers,
        "shared": shared, "eligible_shared": sorted(eligible),
        "private": private, "manual_mason": manual_mason,
        "bash_hook": current.get("bash_hook"),
    })


def print_uninstall(plan, dry_run=True):
    if not plan["registered"]:
        print("No RenormTerm deployment is registered.")
    for item in plan["items"]:
        print(f"Remove {item['category']:8} {item['path']} ({item['size']} bytes)")
    print("Retained categories: " + ", ".join(plan["retained"]))
    if plan.get("private"):
        print("Private releases removed with the runtime: " + ", ".join(plan["private"])
              + " (use --migrate NAME=shared to keep one)")
    if plan.get("manual_mason"):
        print("Manual Mason packages: " + ", ".join(plan["manual_mason"])
              + " (retained unless --remove manual-mason is confirmed)")
    if plan.get("eligible_shared"):
        print("Optional shared cleanup (--remove-shared NAME): " + ", ".join(plan["eligible_shared"]))
    if plan.get("blockers"):
        print("Uninstall blocked: " + "; ".join(plan["blockers"]))


def apply_uninstall(app, plan, dry_run=False, confirm_shared=False):
    deps = renorm_deps.Dependencies(app)
    control = app.manager()
    if plan["blockers"]:
        raise RuntimeError("; ".join(plan["blockers"]))
    removing_runtime = any(item["category"] == "runtime" for item in plan["items"])

    def verify():
        messages = _uninstall_blockers(app)
        if removing_runtime:
            manual_mason = _unowned_uninstall_mason(deps)
            if manual_mason and "manual-mason" not in plan["remove"]:
                messages.append("Manual Mason packages changed after review: "
                                + ", ".join(manual_mason) + ". Use --remove manual-mason to confirm")
        if messages:
            raise RuntimeError("; ".join(messages))

    if not dry_run:
        if plan["registered"] or plan["items"] or plan["shared"]:
            verify()
        _recover_clean(app)
    if plan["shared"]:
        renorm_deps.shared_cleanup(deps, plan["shared"], dry_run, confirm_shared,
                                   control.pick, verify)
    if not plan["registered"]:
        if dry_run or not plan["items"]:
            return plan
        verify()
        paths = [Path(item["path"]) for item in plan["items"] if item["category"] != "application"]
        applications = [Path(item["path"]) for item in plan["items"] if item["category"] == "application"]
        if applications:
            deployment = renorm_deployment.inspect(app)
            if (app.manifest() or deployment["owner"] != "renormterm"
                    or any(os.path.lexists(path) for path in app.paths())
                    or not set(applications) <= set(renorm_managed.cleanup_candidates(app, include_retained=True))):
                raise RuntimeError("Managed application ownership changed after reviewing uninstall")
            renorm_managed.check_inactive(app, sys.modules[__name__])
        if paths:
            _quarantine(app, paths)
        if applications:
            _quarantine(app, applications)
            _prune_application_store(app)
        for path in (app.CONFIG, app.STATE):
            with suppress(OSError):
                path.rmdir()
        return plan
    if dry_run:
        _category_paths(app, set(plan["remove"]))
        return plan
    verify()
    if app.host.MANAGED and control.store.exists():
        for suffix in (".timer", ".service"):
            unit = control.reaper + suffix
            if control.systemctl("is-active", unit).returncode == 0:
                result = control.systemctl("stop", unit)
                if result.returncode:
                    raise RuntimeError(result.stderr.strip() or f"Could not stop {unit}")
    recorded = app.manifest() if hasattr(app, "manifest") else {}
    applications = [Path(item["path"]) for item in plan["items"] if item["category"] == "application"]
    if applications:
        deployment = renorm_deployment.inspect(app, recorded)
        if (not deployment["registered"] or deployment["owner"] != "renormterm"
                or not set(applications) <= set(renorm_managed.cleanup_candidates(app, include_retained=True))):
            raise RuntimeError("Managed application ownership changed after reviewing uninstall")
        renorm_managed.check_inactive(app, sys.modules[__name__])
    if "links" in plan["remove"]:
        for item in plan["items"]:
            if item["category"] != "links":
                continue
            path = Path(item["path"])
            if app.owned_link(path, recorded.get("links", {})):
                print(f"Remove {path}")
                path.unlink()
    paths = [Path(item["path"]) for item in plan["items"]
             if item["category"] not in ("links", "config", "application")]
    if paths:
        _quarantine(app, paths)
    if "config" in plan["remove"]:
        paths = [Path(item["path"]) for item in plan["items"] if item["category"] == "config"]
        if paths:
            _quarantine(app, paths)
    if "links" in plan["remove"]:
        app.remove_bash_hook(plan.get("bash_hook"), False)
        manifest = app.MANIFEST
        if manifest.exists() or manifest.is_symlink():
            print(f"Remove {manifest}")
            manifest.unlink()
    if applications:
        verified = [root for root in applications if renorm_managed.deletable_version(app, root)]
        if verified:
            _quarantine(app, verified)
        for root in set(applications) - set(verified):
            print(f"Retained {root}: application files changed")
        _prune_application_store(app)
    for path in (app.CONFIG, app.STATE):
        with suppress(OSError):
            path.rmdir()
    return plan


def uninstall(app, dry_run, remove=(), keep=(), remove_shared=(), confirm_shared=False,
              remove_recovery=False):
    remove = set(remove or ())
    if remove_recovery:
        remove.add("recovery")
    plan = plan_uninstall(app, remove, keep, remove_shared, confirm_shared)
    print_uninstall(plan, dry_run)
    if dry_run:
        return plan
    return apply_uninstall(app, plan, False, confirm_shared)
