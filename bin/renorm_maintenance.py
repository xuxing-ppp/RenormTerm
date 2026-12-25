"""Plan and apply maintenance, package and uninstall operations.

The CLI and Manager consume the same plans. Package Install, Repair and
Uninstall delegate to the shared transaction and Private directory ownership
core in ``renorm_install``; this module keeps the maintenance lock, inventory
and deployment cleanup integration.
"""

from contextlib import contextmanager, suppress
import ctypes
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess as sp
import sys
import uuid

import renorm_activity
import renorm_config
import renorm_deps
import renorm_install
import renorm_deployment
import renorm_deployment as deployment
import renorm_managed
import renorm_private
import renorm_process
import renorm_python


@contextmanager
def exclusive(app):
    """Hold the exclusive state lock shared by startup and maintenance."""
    if app.STATE.is_symlink():
        raise RuntimeError(f"Unexpected symlink: {app.STATE}")
    app.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(app.STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextmanager
def locked(app, *, deploying=False, expected_root=None, recover=True):
    """Serialize every operation that can change a deployment."""
    with exclusive(app):
        if expected_root is not None:
            current = app.manifest() if hasattr(app, "manifest") else {}
            deployment = renorm_deployment.inspect(app, current)
            if (Path(expected_root) != Path(app.ROOT)
                    or deployment["owner"] != "renormterm"
                    or not deployment["registered"]):
                raise RuntimeError(
                    "The active RenormTerm installation changed; rerun the operation")
        if hasattr(app, "manifest") and not deploying:
            current = app.manifest()
            deployment = renorm_deployment.inspect(app, current)
            if deployment["artifact"] or current.get("artifact_id") or deployment["owner"] == "external":
                renorm_deployment.check_install(app, current, deployment)
        # A killed package removal must be resolved before any other writer
        # continues.  Recovery is deliberately conservative: if it cannot
        # prove that a path was restored, it keeps the backups and journal.
        if recover:
            renorm_install.recover(app)
        yield


class Context:
    def __init__(self, app, config=None, *, deps=None, probe=False):
        self.app = app
        self.deps = deps if deps is not None else renorm_deps.Dependencies(app)
        self.probe = probe
        self.catalog = self.deps.catalog
        self.platform = "darwin" if app.host.DARWIN else "linux"
        if config is None:
            self.config, self.config_source = renorm_config.load_or_default(
                app, self.catalog, self.platform)
        else:
            self.config, self.config_source = config, "staged"
        self.usage = self.catalog.tool_usage(self.config, self.platform)
        self.saved = {}
        self.choices = {}
        self.required = self.catalog.runtime_tools(self.config, self.platform)
        self.required_names = {name for name in self.required if name in self.deps.names}
        self.required_mason = {name for name in self.required if name in self.deps.mason}
        self._inventory = None
        self._observation = None
        self._policies = {}

    def observation(self):
        if self._observation is None:
            names = sorted(set(self.required_names) | set(self.required_mason))
            self._observation = self.deps.inventory(names, probe=self.probe)
        return self._observation

    def observed(self, name):
        inventory = self.observation()
        if name in inventory:
            return inventory[name]
        return self.deps.inventory([name], probe=self.probe)[name]

    def policy(self, name):
        """Return the configured provider decision for inventory presentation."""
        if name not in self._policies:
            decision = self.deps.resolve(name, self.config, probe=self.probe)
            capabilities = self.deps.policy_capabilities(name)
            providers = ((self.config.get("dependencies") or {})
                         .get("providers") or {})
            configured = self.deps.configured_policy(self.config, name)
            self._policies[name] = {
                "name": name,
                "configured": configured,
                "provider": configured,
                "target": (str(decision["target"])
                           if decision["target"] is not None else None),
                "explicit": name in providers,
                "supported": bool(capabilities.get(configured)),
                "options": [value for value in ("private", "shared")
                            if capabilities.get(value)],
                "capabilities": capabilities,
                "status": decision["status"],
                "error": decision["error"],
                "alternative": decision.get("alternative"),
                "installable": decision["installable"],
            }
        return self._policies[name]

    def inventory(self):
        if self._inventory is None:
            names = sorted(self.required_names | set(self.deps.private_tools()))
            self._inventory = self.deps.inventory(names, probe=False)
        return self._inventory

    def installed(self, *, probe=False):
        names = set()
        if probe:
            observation = self.deps.inventory(
                sorted(self.required_names | self.required_mason), probe=True)
        else:
            observation = None
        for name in self.required_names:
            decision = self.deps.resolve(name, self.config, probe=probe, recheck=probe)
            if decision["target"] is not None:
                names.add(name)
        mason = {name: ((observation or {}).get(name, {}).get("mason")
                        or self.observed(name)["mason"] or {})
                 for name in self.required_mason}
        for name in self.required_mason:
            decision = self.deps.resolve(name, self.config, probe=probe, recheck=probe)
            if decision["target"] is not None:
                names.add(name)
        return names, mason



def python_status(app, config=None):
    """Return discovery and selection evidence for the Python runtime entry."""
    config_path = renorm_config.config_path(app)
    if config is None:
        try:
            config, _ = renorm_config.load_or_default(app)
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

    candidates = renorm_python.discover(probe=probe, distinct_venvs=True)
    try:
        resolved = renorm_python.resolve_python(config_path, probe=probe)
        error = None
    except (OSError, RuntimeError) as failure:
        resolved = {"path": None, "source": None, "configured_error": None,
                    "fallback": False, "override": bool(os.environ.get("RENORM_PYTHON"))}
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
            "fallback": bool(resolved.get("fallback")),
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
        "fallback": bool(resolved.get("fallback")),
        "effective": effective,
        "configured_error": resolved.get("configured_error"),
        "error": error,
        "candidates": candidates,
    })


def set_python(app, value, dry_run=False):
    """Validate and persist Auto or an explicit interpreter path."""
    catalog = renorm_config.Catalog(app.ROOT)
    config, _ = renorm_config.load_or_default(app, catalog)
    if value == "auto":
        info = renorm_python.auto_python()
        choice = {"mode": "auto", "path": None}
    else:
        info = renorm_python.set_python(value)
        choice = {"mode": "explicit", "path": info["path"]}
    if not dry_run:
        if (config.get("python") or {"mode": "auto", "path": None}) == choice:
            return {"choice": choice, "interpreter": info, "dry_run": dry_run}
        running = activity(app)
        if _active(running):
            raise RuntimeError("Close running RenormTerm work before changing Python selection: "
                               + _activity_message(running))
        config["python"] = choice
        renorm_config.save(app, config)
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
              f" | {'stable' if effective['stable'] else 'unstable'}"
              + (" | maintenance fallback" if effective.get("fallback") else ""))
    else:
        print("Effective: unavailable" + (f" | {report['error']}" if report.get("error") else ""))
    if report.get("environment"):
        print("RENORM_PYTHON override:", report["environment"])
    if report.get("configured_error"):
        print("Maintenance Python fallback:", report["configured_error"])
    for candidate in report["candidates"]:
        flags = []
        for key in ("current", "environment"):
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


def inventory(app, config=None, base_config=None, context=None, *, observe=False,
              probe=False):
    """Return one logical record per supported, installed or retained package.

    Actual installation, provider, version and ownership are observed from the
    runtime selection and installed artefacts. Applied and staged requirements
    only decide usage and the target provider; they never rewrite observation.
    """
    if context is not None or not observe:
        return _inventory(context or Context(app, config, probe=probe), base_config)
    deps = renorm_deps.Dependencies(app)
    with deps.observation():
        return _inventory(Context(app, config, deps=deps, probe=probe), base_config)


def _inventory(context, base_config, *, names=None):
    """Return one logical record per package from a single evidence pass.

    The configured provider decision comes from the resolver. Inventory adds
    provenance, ownership, size and maintenance details; it never makes a
    second compatibility or provider decision.
    """
    app = context.app
    active_config = context.config
    if base_config is None:
        try:
            base_config, _source = renorm_config.load_or_default(
                app, context.catalog, context.platform)
        except (OSError, RuntimeError, AttributeError):
            base_config = active_config
    platform = context.platform
    catalog = context.catalog
    deps = context.deps
    runtime = Path(app.RUNTIME_DATA)
    applied_required = catalog.runtime_tools(base_config, platform)
    staged_required = catalog.runtime_tools(active_config, platform)
    catalog_links = catalog.links(platform)
    supported_names = (set(deps.names) | set(deps.mason) | set(deps.releases)
                       | set(deps.libraries))
    applied_required = {name for name in applied_required if name in supported_names}
    staged_required = {name for name in staged_required if name in supported_names}
    private_tools = deps.private_tools(with_size=True)
    mason_packages = deps.mason_receipts(with_size=True)
    unknown_mason = set(deps.mason_unknown())
    mason_selected = set(deps.mason_selection() or ())
    refresh_names = {name for name in deps.release_refresh_names()
                     if name in context.required_names}

    def shared_bundle(name):
        bundle = (deps.records.get("files") or {}).get(name) or {}
        directory = Path(bundle["directory"]) if bundle.get("directory") else None
        return {
            "name": name,
            "directory": str(directory) if directory else "",
            "owned": deps.bundle_unchanged(name),
            "backend": "Official Release",
            "size": deps.observed_size(directory) if directory else 0,
        }

    shared_records = {name: shared_bundle(name)
                      for name in sorted(deps.records.get("files") or {})}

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
            "compatible": False,
            "evidence": False,
            "damaged": False,
            "missing": False,
            "unused": False,
            "unverified": False,
            "retained": False,
            "retained_applied": False,
            "activation_pending": False,
            "mismatch": False,
            "selected": False,
            "source": None,
            "backend": None,
            "ownership": None,
            "path": None,
            "version": None,
            "size": None,
            "error": "",
            "provider": resolution["configured"],
            "provider_status": resolution["status"],
            "binding": {"provider": None, "path": None, "ok": False, "error": ""},
            "policy": resolution,
            "candidates": [],
            "runtime_dependencies": list(catalog.mason.get(name, {}).get("runtime", [])),
            "dependents": sorted(catalog.runtime_dependents({name})),
            "used_by": list(catalog_links["usage"].get(name, [])),
            "policy_incompatible": False,
            "needs_update": name in refresh_names,
            "refresh_reason": None,
            "refresh_label": None,
            "duplicate": False,
            "needs_attention": False,
            "active_candidate": None,
        }
        records[name] = record
        return record

    catalog_names = (set(catalog.tool_names()) | set(catalog.mason)) & supported_names
    if names is not None:
        catalog_names &= names
    observed_names = (set(private_tools) | set(mason_packages) | unknown_mason
                      | set(shared_records))
    if names is not None:
        observed_names &= names
    observation = deps.inventory(sorted(catalog_names | observed_names), probe=context.probe)

    def add_candidate(record, item, *, size=None, installation=None):
        path = Path(item["path"])
        name = record["name"]
        backup = shared_records.get(name)
        if installation is None:
            installation = _installation_path(
                runtime, name, item["backend"], item["path"])
        if backup and item["backend"] == "Official Release" and item["source"] == "shared":
            directory = backup.get("directory")
            if directory:
                try:
                    if path.resolve().is_relative_to(Path(directory).resolve()):
                        installation = directory
                except (OSError, RuntimeError):
                    pass
        ready = bool(item["compatible"])
        error = item.get("error") or ""
        try:
            inspectable = path.is_file() and os.access(path, os.X_OK)
            is_directory = path.is_dir() if not inspectable else False
        except OSError as failure:
            inspectable, is_directory = False, False
            error = error or f"installation cannot be inspected: {failure}"
        if not inspectable:
            if is_directory:
                error = error or "declared executable is missing"
            ready = False
        candidate = {
            "source": item["source"], "backend": item["backend"],
            "ownership": item["ownership"],
            "installation": str(installation),
            "version": item.get("version"), "path": str(path),
            "ready": ready, "active": False, "selected": bool(item["selected"]),
            "evidence": True, "unverified": bool(item.get("unverified")),
            "size": size, "error": error,
        }
        for existing in record["candidates"]:
            if not (_same_install(existing["installation"], installation)
                    or _same_install(existing["path"], path)):
                continue
            stronger = (item["ownership"] == "renormterm"
                        and existing["ownership"] != "renormterm")
            if stronger:
                existing.update(source=item["source"], backend=item["backend"],
                                ownership=item["ownership"],
                                installation=str(installation))
            existing["ready"] = existing["ready"] or ready
            existing["selected"] = existing["selected"] or bool(item["selected"])
            existing["unverified"] = bool(existing["unverified"]
                                          and item.get("unverified"))
            if candidate["version"] is not None and (
                    existing["version"] is None or candidate["selected"]):
                existing["version"] = candidate["version"]
            if size is not None:
                existing["size"] = size
            if not existing["error"]:
                existing["error"] = error
            return
        record["candidates"].append(candidate)

    for name in sorted(catalog_names | observed_names):
        record = ensure(name)
        sizes = {}
        if name in private_tools:
            sizes["private"] = private_tools[name].get("size")
        if name in mason_packages:
            sizes["private"] = mason_packages[name].get("size")
        if name in shared_records:
            sizes["shared"] = shared_records[name].get("size")
        entries = (observation.get(name) or {}).get("candidates") or []
        for item in entries:
            backend = item["backend"]
            add_candidate(record, item, size=sizes.get(
                "private" if item["source"] == "private" else "shared"))
        if name in unknown_mason:
            directory = runtime / "mason/packages" / name
            record["candidates"].append({
                "source": "private", "backend": "Mason", "ownership": "unknown",
                "installation": str(directory), "version": "unverified",
                "path": str(directory), "ready": False, "active": False,
                "selected": False, "evidence": True, "unverified": True,
                "size": deps.observed_size(directory),
                "error": "Mason package entry is unverified",
            })

    for record in records.values():
        name = record["name"]
        resolution = record["policy"]
        record["applied_required"] = bool(name in applied_required and record["supported"])
        record["staged_required"] = bool(name in staged_required and record["supported"])
        required = record["applied_required"] or record["staged_required"]
        candidates = record["candidates"]
        selected = [item for item in candidates if item["selected"]]
        selected_candidate = selected[0] if selected else None
        if name in mason_selected:
            record["selected"] = True
        record["evidence"] = bool(candidates)
        record["duplicate"] = len(candidates) > 1
        record["installed"] = any(item["ready"] for item in candidates)

        provider = resolution["configured"]
        provider_candidates = [
            item for item in candidates
            if (provider == "private" and item["source"] == "private")
            or (provider == "shared" and item["source"] in ("shared", "system"))
        ]
        provider_status = resolution["status"]
        if name in unknown_mason and provider_status == "uninstalled":
            provider_status = "not-checked"
        record["provider_status"] = provider_status

        binding_error = ""
        binding_ok = False
        binding_path = None
        binding_provider = None
        record["binding"] = {
            "provider": None, "path": None, "ok": False, "error": "",
        }
        record["mismatch"] = False
        record["activation_pending"] = False
        record["policy_incompatible"] = bool(
            resolution["explicit"] and provider in ("shared", "private")
            and not resolution["capabilities"].get(provider))

        display = None
        if provider_candidates and provider_status != "uninstalled":
            display = next((item for item in provider_candidates if item["ready"]),
                           provider_candidates[0])
        if display is None and provider_status != "uninstalled":
            display = next((item for item in candidates if item["active"]), None)
        if display is None and provider_status != "uninstalled":
            display = next((item for item in candidates if item["ready"]), None)
        if display is None and candidates and provider_status != "uninstalled":
            display = candidates[0]
        if display is not None:
            record["source"] = display["source"]
            record["backend"] = display["backend"]
            record["ownership"] = display["ownership"]
            record["path"] = display["path"]
            record["version"] = display["version"]
            if display.get("size") is not None:
                record["size"] = display["size"]
            record["error"] = display.get("error") or ""
            if display["ready"]:
                record["active_candidate"] = display
        presence = (observation.get(name) or {}).get("mason") or {}
        if (not record["version"] or record["version"] == "unavailable"):
            record["version"] = presence.get("version")
        if selected_candidate is not None:
            record["active_candidate"] = selected_candidate
            for item in candidates:
                item["active"] = item is selected_candidate
            record["active_candidate"]["active"] = True
        if provider_status == "compatible" and not binding_ok:
            record["error"] = binding_error or resolution["error"]
        elif provider_status != "compatible":
            record["error"] = resolution["error"]

        record["unverified"] = provider_status == "not-checked" or (
            not record["installed"] and any(item["unverified"] for item in candidates))
        record["damaged"] = provider_status == "incompatible" or bool(
            record["selected"] and record["binding"]["error"]
            and not record["binding"]["ok"]
            and record["provider_status"] == "compatible")
        record["compatible"] = provider_status == "compatible" and not record["activation_pending"]
        record["missing"] = bool(record["staged_required"]
                                 and provider_status == "uninstalled"
                                 and name in catalog.core)
        record["unused"] = bool(record["installed"] and not record["selected"]
                                and not record["staged_required"]
                                and name not in catalog.install)
        retained_manual = bool(
            record["evidence"] and record["backend"] == "Mason"
            and record["ownership"] in ("user", "unknown") and not required)
        if retained_manual:
            record["retained"] = False
            record["retained_manual"] = True
        else:
            record["retained_manual"] = False
        if record["needs_update"] and name in refresh_names:
            try:
                reason = update_reason(app, name, deps=deps,
                                       installed=record["version"])
            except (OSError, RuntimeError, sp.SubprocessError):
                reason = None
            record["refresh_reason"] = reason
            record["refresh_label"] = update_change_label(reason) if reason else "Refresh needed"
        record["needs_attention"] = bool(
            record["policy_incompatible"] or record["damaged"] or record["missing"]
            or record["activation_pending"] or record["needs_update"]
            or (record["staged_required"] and provider_status == "not-checked"))
        if record["policy_incompatible"]:
            record["status"], record["status_label"] = "unsupported", "Unsupported"
        elif provider_status == "incompatible":
            record["status"], record["status_label"] = "incompatible", "Incompatible"
        elif provider_status == "uninstalled":
            record["status"], record["status_label"] = "uninstalled", "Uninstalled"
        elif provider_status == "not-checked":
            record["status"], record["status_label"] = "not-checked", "Not checked"
        elif record["activation_pending"]:
            record["status"], record["status_label"] = "activation", "Activation pending"
        else:
            record["status"], record["status_label"] = "compatible", "Compatible"
        record["used_by"] = list(catalog_links["usage"].get(name, []))
        record["search_text"] = " ".join([
            name, record["label"], record["category"], record["status_label"],
            record["provider"], record["provider_status"],
            *(f"{item['source']} {item['backend']}" for item in candidates),
            record["refresh_label"] or "",
            *record["used_by"],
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
                                 if item["status"] == "uninstalled"),
            "unused": sum(1 for item in packages if item["unused"]),
            "attention": sum(1 for item in packages if item["needs_attention"]),
            "retained": sum(1 for item in packages if item.get("retained")),
        },
        "applied_required": sorted(applied_required),
        "staged_required": sorted(staged_required),
        "retained": [],
    }


def status(app, config=None, context=None, *, probe=False):
    """Return the dependency inventory shared by ``renorm manage deps`` and the Manager.

    ``config`` may be a staged target configuration. Runtime installation and
    ownership evidence still comes from the real environment; only the set of
    tools that are planned to be required is taken from the staged config.
    """
    if context is not None:
        return _status_with_duplicates(context)
    deps = renorm_deps.Dependencies(app)
    with deps.observation():
        return _status_with_duplicates(Context(app, config, deps=deps, probe=probe))


def _status_with_duplicates(context, *, include_python=True):
    report = _status(context, include_python=include_python)
    report["validation"] = None
    duplicates = _inventory(context, context.config)["duplicates"]
    report["duplicates"] = duplicates
    names = {item["name"] for item in duplicates}
    for item in report["tools"]:
        item["duplicate"] = item["name"] in names
    return report


def _status(context, *, include_python=True):
    app = context.app
    installed, mason = context.installed(probe=context.probe)
    tools = []
    for name in sorted(context.required_names):
        resolution = context.policy(name)
        observed = context.observed(name)
        candidates = observed.get("candidates", [])
        target = resolution.get("target")
        preferred = None
        if target:
            preferred = next((item for item in candidates
                              if _same_install(item["path"], target)), None)
        if preferred is None:
            preferred = next((item for item in candidates
                              if (resolution["configured"] == "private"
                                  and item["source"] == "private")
                              or (resolution["configured"] == "shared"
                                  and item["source"] in ("shared", "system"))), None)
        if preferred is None:
            preferred = next((item for item in candidates if item.get("compatible")), None)
        entry = {
            "name": name,
            "label": context.deps.mason.get(name, {}).get("label", name),
            "required": True,
            "policy": resolution["configured"],
            "provider": resolution["configured"],
            "status": resolution["status"],
            "used_by": _used_by(context, name),
            "installed": name in installed,
            "candidates": candidates,
            "alternative": resolution.get("alternative"),
            "error": resolution.get("error") or "",
        }
        if preferred is not None:
            for key in ("source", "backend", "ownership", "path", "version"):
                entry[key] = preferred.get(key)
            entry["compatible"] = bool(preferred.get("compatible"))
            if entry.get("path"):
                size = preferred.get("size")
                if size is not None:
                    entry["size"] = size
        tools.append(entry)

    unused_private = []
    infrastructure = set(context.catalog.install)
    private_tools = context.deps.private_tools(with_size=True)
    for name, info in sorted(private_tools.items()):
        if name in context.required or name in infrastructure:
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
                       "size": context.deps.observed_size(path), "source": "private",
                       "backend": "Mason", "ownership": "unknown",
                       "package_source": None})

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
        resolution = context.policy(name)
        presence = mason.get(name) or {}
        state = context.observed(name).get("mason") or presence
        path = resolution.get("target")
        if resolution["status"] == "uninstalled":
            missing_mason.append(name)
        required_mason.append({
            "name": name, "label": state.get("label", name),
            "policy": resolution["configured"],
            "provider": resolution["configured"],
            "status": resolution["status"],
            "installed": resolution["status"] == "compatible",
            "source": resolution["configured"] if path else None,
            "backend": ("Mason" if resolution["configured"] == "private"
                        else "External") if path else None,
            "ownership": ("renormterm" if resolution["configured"] == "private"
                          and context.deps.mason_owned(name, packages)
                          else "user" if path else None),
            "path": str(path or ""),
            "version": state.get("version"),
            "compatible": resolution["status"] == "compatible",
            "alternative": resolution.get("alternative"),
            "error": resolution.get("error") or "",
            "used_by": _used_by(context, name),
            "size": (context.deps.observed_size(app.RUNTIME_DATA / "mason/packages" / name)
                     if resolution["configured"] == "private" else None),
        })

    report = {
        "configuration": {
            "path": str(renorm_config.config_path(app)),
            "source": context.config_source,
            "version": context.config.get("version"),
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
    return _json(report)


activity = renorm_activity.activity
_active = renorm_activity.blocks
_activity_message = renorm_activity.activity_message
_display_project_path = renorm_activity.display_project_path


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
        if context.deps.mason_presence(name)["private"] is not None:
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


def _installed_version(deps, app, name):
    import renorm_private
    try:
        record = renorm_private.record(app, name)
        if record and record.get("backend") == renorm_private.BACKEND_RELEASE:
            return _version_number(record.get("version"))
    except (OSError, RuntimeError, ValueError):
        pass
    return "Unknown"


def update_reason(app, name, deps=None, installed=None):
    """Explain why one recorded Private release needs repair or refresh."""
    import renorm_private
    deps = deps or renorm_deps.Dependencies(app)
    release = deps.releases.get(name) or {}
    target_pin = release.get("sha256")
    state = renorm_private.health(app, name)
    if state["status"] == renorm_private.BROKEN:
        if state["reason"] == "pin-mismatch":
            return "Archive pin changed"
        if state["reason"] in ("corrupt", "incomplete"):
            return "Content changed: redeploy"
        if state["reason"] == "missing":
            return "Version unknown: redeploy"
        return "Redeploy (same pin)"
    if installed is None:
        installed = _installed_version(deps, app, name)
    else:
        installed = _version_number(installed)
    target = _release_version(deps, name)
    if state["status"] == renorm_private.PENDING:
        return "Redeploy (same pin)"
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


def install(app, options):
    """Enter first installation; existing-package operations use package plans."""
    return app.install(options)


def prune_plan(deps, required, required_mason, config=None, selected=None):
    """Return unused owned installations by authoritative and applied targets."""
    tools = deps.private_tools()
    packages = deps.mason_receipts()
    chosen = dict(selected or {})

    def is_private_path(path):
        if path is None:
            return False
        value = Path(path)
        if not value.is_absolute():
            return True
        owner = getattr(deps, "app", None)
        if owner is not None and Path(value).is_relative_to(owner.RUNTIME_DATA):
            return True
        if hasattr(deps, "managed_resolved"):
            return deps.managed_resolved(value)
        return False

    def target_private(name):
        try:
            decision = deps.resolve(name, config)
        except (OSError, RuntimeError, sp.SubprocessError):
            return False
        return is_private_path(decision.get("target"))

    applied = {}
    chosen_private = {name for name, value in chosen.items()
                      if value is not None and is_private_path(value)}
    install_tools = set(getattr(getattr(deps, "catalog", None), "install", ()))
    protected = set(required) | set(chosen) | set(required_mason) | install_tools
    private_required = {name for name in protected
                        if target_private(name)
                        or applied.get(name)
                        or name in chosen_private}
    mason_required = {name for name in protected
                      if name in deps.mason
                      and (target_private(name)
                           or applied.get(name)
                           or name in chosen_private)}
    private = sorted(name for name in tools if name not in private_required)
    mason = sorted(name for name in packages
                   if name not in mason_required and deps.mason_owned(name, packages))
    manual = {name for name in packages
              if name not in mason_required and not deps.mason_owned(name, packages)}
    manual.update(name for name in deps.mason_unknown() if name not in mason_required)
    return private, mason, sorted(manual)


def _lexists(path):
    return os.path.lexists(os.fspath(path))


def plan_package_install(app, names, config=None, *, archives=None):
    """Plan Install for targets without Private installation records."""
    return renorm_install.plan_package_operation(
        app, "install", names, archives=archives)


def plan_package_repair(app, names, config=None, *, install_missing=False,
                        activate=False, archives=None):
    """Plan Repair only for recorded broken Private installations."""
    if install_missing or activate:
        raise RuntimeError("Install, Repair and separate activation are distinct "
                           "operations; use the matching operation")
    return renorm_install.plan_package_operation(
        app, "repair", names, archives=archives)


def plan_package_uninstall(app, name, config=None, installation=None):
    """Plan Uninstall for one complete Private dedicated installation directory."""
    return renorm_install.plan_package_uninstall(
        app, name, config=config, installation=installation)


def apply_package_plan(app, plan):
    return renorm_install.apply_package_plan(app, plan)


def apply_package_install(app, plan):
    return apply_package_plan(app, plan)


def apply_package_repair(app, plan):
    return apply_package_plan(app, plan)


def apply_package_uninstall(app, plan):
    return apply_package_plan(app, plan)


def print_package_plan(plan):
    print(renorm_install.format_plan(plan))


def print_package_install(plan):
    print_package_plan(plan)


def print_package_repair(plan):
    print_package_plan(plan)


def print_package_uninstall(plan):
    print_package_plan(plan)


def _package_plan_problems(plan):
    return list(plan.get("errors") or []) + list(plan.get("blockers") or [])


def run_package_operation(app, kind, *, names=(), name=None, archives=None,
                          dry_run=False, yes=False):
    """Review, confirm, lock-revalidate and apply one package operation."""
    if kind == "install":
        plan = plan_package_install(app, names, archives=archives)
    elif kind == "repair":
        plan = plan_package_repair(app, names, archives=archives)
    elif kind == "package-uninstall":
        plan = plan_package_uninstall(app, name)
    else:
        raise RuntimeError(f"Unknown package operation: {kind}")
    print_package_plan(plan)
    problems = _package_plan_problems(plan)
    if dry_run:
        return 1 if problems else 0
    if problems:
        raise RuntimeError("; ".join(problems))
    if not yes:
        if not sys.stdin.isatty():
            raise RuntimeError("Pass --yes to confirm this package operation from a script")
        if kind == "package-uninstall":
            severe = any(item.get("severity") == "error"
                         for item in plan.get("warnings") or [])
            prompt = (f"Remove {name} despite the warning above? [y/N] "
                      if severe else
                      f"Remove {name} and its complete dedicated installation directory? [y/N] ")
        else:
            count = len(plan.get("additional") or [])
            prompt = ("Apply the complete installation plan"
                      + (f" including {count} additional installation(s)" if count else "")
                      + "? [y/N] ")
        if input(prompt).strip().lower() not in ("y", "yes"):
            raise RuntimeError("Operation cancelled")
    reviewed = renorm_install.plan_fingerprint(plan)
    with locked(app):
        if kind == "install":
            current = plan_package_install(app, names, archives=archives)
        elif kind == "repair":
            current = plan_package_repair(app, names, archives=archives)
        else:
            current = plan_package_uninstall(app, name)
        import renorm_manager
        if renorm_install.plan_fingerprint(current) != reviewed:
            raise renorm_manager.PlanChanged(
                "The operation plan changed; review it again before applying.")
        problems = _package_plan_problems(current)
        if problems:
            raise RuntimeError("; ".join(problems))
        renorm_install.apply_package_plan(app, current)
    print("Completed.")
    return 0


def print_status(report):
    configuration = report["configuration"]
    print(f"Configuration: {configuration['path']} | version {configuration.get('version')}"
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
            version = str(tool.get("version") or "").strip()
            if not version or version.lower() in ("unavailable", "unknown", "not installed",
                                                 "unverified"):
                version = "version unavailable"
            detail = (f"{version} | {tool.get('source', 'unknown')}"
                      f" | backend {tool.get('backend', 'External')}"
                      f" | {tool.get('ownership', 'unknown')} | {tool.get('path', '')}")
        else:
            detail = "not installed"
        print(f"{tool['name']}: {detail}"
              + (f" | policy {tool.get('policy', 'auto')}")
              + (f" | used by: {', '.join(tool['used_by'])}" if tool["used_by"] else ""))
    for item in report["duplicates"]:
        sources = ", ".join(f"{entry['source']} {entry['path']}" for entry in item["candidates"])
        print(f"Dependency coexistence: {item['name']} has multiple copies ({sources})")
    for item in report["unused_private"]:
        print(f"Unused private {item['name']}: {item['path']} ({item['size']} bytes)")
    for item in report["mason"]["managed_unused"]:
        print(f"Unused managed Mason package {item['name']}: {item['version']} ({item['size']} bytes)")
    for item in report["mason"]["manual"]:
        print(f"Manual Mason package (retained) {item['name']}: {item['version']}")
    if report["mason"]["manual"]:
        print("Unverifiable Mason packages are retained: "
              + ", ".join(item["name"] for item in report["mason"]["manual"]))
    for item in report["mason"]["required"]:
        print(f"Mason {item}: " + ("installed" if item not in report["missing_mason"] else "missing"))
    for item in report["shared"]:
        state = "owned, unchanged" if item["owned"] else "changed or unverified"
        print(f"Shared release {item['name']}: {item['directory']} ({item['size']} bytes)"
              f" | {state}")
    if report["missing"]:
        print("Missing tools: " + ", ".join(report["missing"]))
    if report["missing_mason"]:
        print("Missing Mason tools: " + ", ".join(report["missing_mason"]))








def clean_category_label(item):
    return {
        "disposable": "Disposable",
        "residual": "Residual Private",
    }.get(item.get("group"), str(item.get("category") or "").title())


def _clean_item(category, path, description, blocked=None, kind="path", name=None,
                group="disposable", **extra):
    item = {
        "category": category,
        "group": group,
        "kind": kind,
        "name": name or (Path(path).name if path else ""),
        "path": str(path) if path else "",
        "description": description,
        "size": _size(path) if path else 0,
        "blocked": blocked,
        "default": group == "disposable",
    }
    item.update(extra)
    return item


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


def _preview_ended(path):
    try:
        identity = renorm_process.process(int(path.name))
    except (ProcessLookupError, FileNotFoundError):
        return True
    except (OSError, RuntimeError, ValueError, TypeError, sp.SubprocessError):
        return False
    return identity.state in ("Z", "X")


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
            if path.name.isdecimal() and _preview_ended(path):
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
            or (parent == state and path.name not in (app.MANIFEST.name, "clean-journal.json"))):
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


def _residual_items(app, notices):
    """List unrecorded Private dedicated directories without reading intent."""
    document = renorm_private.load(app)
    records = document["installations"]
    items = []
    for backend, parts in (
            (renorm_private.BACKEND_RELEASE, ("tools",)),
            (renorm_private.BACKEND_MASON, ("mason", "packages"))):
        try:
            root = renorm_install._safe_path_under(app.RUNTIME_DATA, parts)
        except (OSError, renorm_install.InstallError, RuntimeError) as error:
            if any(os.path.lexists(Path(app.RUNTIME_DATA).joinpath(*parts[:index + 1]))
                   for index in range(len(parts))):
                notices.append(f"Keep Private {backend} residue: {error}")
            continue
        if not _lexists(root):
            continue
        try:
            entries = sorted(root.iterdir(), key=lambda path: path.name)
        except OSError as error:
            notices.append(f"Keep Private {backend} residue under {root}: {error}")
            continue
        for path in entries:
            name = path.name
            if name.startswith("."):
                continue
            if name in records:
                continue
            state = renorm_private.health(app, name, document)
            if state["status"] == renorm_private.PENDING:
                notices.append(
                    f"Keep unverified Private {backend} directory {path}: "
                    + str(state.get("detail") or state.get("reason")))
                continue
            try:
                info = path.lstat()
            except OSError as error:
                notices.append(f"Keep Private {backend} directory {path}: {error}")
                continue
            blocked = None
            if stat.S_ISLNK(info.st_mode):
                blocked = "Unsafe symlinked dedicated Private directory; target is not followed"
            elif not stat.S_ISDIR(info.st_mode):
                blocked = "Unsafe non-directory in dedicated Private installation path"
            elif info.st_uid != os.getuid():
                blocked = "Dedicated Private directory is owned by another user"
            detail = (blocked or
                      f"Unrecorded Private {backend} residual directory; "
                      "everything inside its dedicated boundary is removed")
            items.append(_clean_item(
                "private", path, detail, blocked=blocked, kind="residual",
                name=name, backend=backend, group="residual"))
    return items


def _residual_paths(app, item):
    """Return the dedicated directory and its owned Mason entry points."""
    path = Path(item["path"])
    backend = item["backend"]
    name = item["name"]
    if backend != renorm_private.BACKEND_MASON:
        return [path]
    deps = renorm_deps.Dependencies(app)
    paths = []
    try:
        bin_dir = renorm_install._safe_path_under(app.RUNTIME_DATA, ("mason", "bin"))
        if _lexists(bin_dir):
            paths.extend(deps._mason_bin_links(bin_dir, path, path))
    except (OSError, renorm_install.InstallError, RuntimeError):
        pass
    try:
        staging = renorm_install._safe_path_under(
            app.RUNTIME_DATA, ("mason", "staging", name))
        if _lexists(staging) and not staging.is_symlink() and staging.is_dir():
            paths.append(staging)
    except (OSError, renorm_install.InstallError, RuntimeError):
        pass
    paths.append(path)
    return paths


def _build_clean_plan(app, running):
    blocked = None if not _active(running) else _activity_message(running)
    items, notices = _candidate_items(app)
    items.extend(_stale_previews(app))
    try:
        plugins = json.loads((app.ROOT / "config/nvim/lazy-lock.json").read_text())
    except (OSError, ValueError) as error:
        notices.append(f"Keep obsolete plugin candidates: locked plugin list is unavailable: {error}")
        plugins = None
    lazy = app.RUNTIME_DATA / "lazy"
    if plugins is not None and lazy.is_dir() and not lazy.is_symlink():
        for path in sorted(lazy.glob("*")):
            if (path.is_dir() and not path.is_symlink() and path.name not in plugins
                    and (path / ".git").exists()):
                items.append(_clean_item("runtime", path, "Plugin not in the current lock"))
    items.extend(_residual_items(app, notices))
    cache = app.CACHE
    if not cache.is_symlink():
        for name in ("nvim", "npm", "zellij-home", "zellij-runtime"):
            path = cache / name
            if path.is_dir() and not path.is_symlink():
                items.append(_clean_item("cache", path, f"Rebuildable cache: {name}"))
    logs = app.STATE / "nvim"
    if logs.is_dir() and not logs.is_symlink():
        for path in sorted(logs.glob("*.1")):
            if path.is_file() and not path.is_symlink():
                items.append(_clean_item("logs", path, "Rotated Neovim log"))
    try:
        for entry in renorm_managed.application_cleanup_report(app):
            reason = entry["reason"]
            items.append(_clean_item(
                "application", entry["path"],
                "Inactive owned application artifact" if not reason else reason,
                blocked=reason))
    except (OSError, RuntimeError, ValueError) as error:
        notices.append(f"Application cleanup is unavailable: {error}")
    evidence = renorm_install.transaction_evidence(app)
    if evidence:
        detail = evidence.get("error") or (
            f"state={evidence.get('state')} | root={evidence.get('root')}")
        notices.append(
            f"Keep unfinished installation transaction evidence: {evidence['journal']} | {detail}")
    for path, mode in _recover_clean(app, dry=True):
        item = _clean_item("recovery", None, "Interrupted clean transaction", name=path.name)
        item.update(path=str(path), size=0 if stat.S_ISLNK(mode) else _size(path),
                    kind="recovery")
        items.append(item)
    if blocked:
        for item in items:
            if not item.get("blocked"):
                item["blocked"] = blocked
    return _json({
        "kind": "clean", "items": items, "notices": notices,
        "default_selection": [item["path"] for item in items
                              if item.get("default") and not item.get("blocked")],
        "total": sum(item["size"] for item in items if not item.get("blocked")),
        "blocked": blocked, "blockers": [blocked] if blocked else [],
        "running": running,
    })


def plan_clean(app):
    return _build_clean_plan(app, activity(app))


def reconcile_applications(app):
    """Settle obsolete owned versions after activation or recovery."""
    try:
        report = renorm_managed.application_cleanup_report(app)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Application cleanup is unavailable: {error}", file=sys.stderr)
        return []
    removable = [entry["path"] for entry in report if entry["deletable"]]
    if removable:
        try:
            _quarantine(app, removable)
        except (OSError, RuntimeError, ValueError) as error:
            print(f"Application cleanup is pending and can be retried: {error}",
                  file=sys.stderr)
    for entry in report:
        if not entry["deletable"]:
            print(f"Keep {entry['path']}: {entry['reason']}", file=sys.stderr)
    return report


def _quarantine(app, paths):
    versions = renorm_managed.store(app) / "versions"
    for path in paths:
        if (path.parent == versions and deployment.digest(path.name)
                and not renorm_managed.deletable_version(app, path)):
            raise RuntimeError(f"Application version changed before removal: {path}")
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
            with _open_clean_directory(path.parent) as directory:
                if _clean_recovery_mode(directory, path, True) is None:
                    continue
                if _clean_recovery_mode(directory, quarantine, True) is not None:
                    raise RuntimeError(f"Clean quarantine already exists: {quarantine}")
                os.rename(path.name, quarantine.name,
                          src_dir_fd=directory, dst_dir_fd=directory)
        write("deleting")
    except BaseException:
        # The journal is authoritative even if the phase write succeeded just
        # before an error. Recovery preserves it on any uncertain restoration.
        _recover_clean(app)
        raise
    _recover_clean(app)


def _require_clean_idle(app):
    running = activity(app)
    if _active(running):
        raise RuntimeError("Close running RenormTerm work before cleaning: "
                           + _activity_message(running))
    return running


def _apply_clean_idle(app, plan, running):
    renorm_install.recover(app)
    _recover_clean(app)
    fresh = _build_clean_plan(app, running)
    problems = list(fresh.get("errors") or []) + list(fresh.get("blockers") or [])
    if problems:
        raise RuntimeError("; ".join(problems))
    selection = plan.get("selection")
    if selection is None:
        selection = plan.get("default_selection")
    if selection is None:
        selection = [item["path"] for item in plan.get("items") or []
                     if item.get("default")]
    wanted = set(selection)
    selected = []
    for item in plan.get("items") or []:
        if item.get("blocked") or item["path"] not in wanted:
            continue
        if item.get("category") == "recovery":
            continue
        selected.append(item)
    current = {item["path"]: item for item in fresh["items"]
               if not item.get("blocked") and item.get("category") != "recovery"}
    paths = []
    for item in selected:
        path = item["path"]
        fresh_item = current.get(path)
        if fresh_item is None:
            raise RuntimeError(
                f"Clean plan changed; review it again before removing {path}")
        if fresh_item.get("kind") == "residual":
            try:
                target = renorm_install._dedicated_path(
                    app.RUNTIME_DATA, fresh_item["name"], fresh_item["backend"])
                info = target.lstat()
            except (OSError, KeyError, renorm_install.InstallError, RuntimeError) as error:
                raise RuntimeError(
                    f"Residual Private directory changed after review: {path}: {error}") from error
            if (Path(path) != target or stat.S_ISLNK(info.st_mode)
                    or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()):
                raise RuntimeError(
                    f"Residual Private directory changed after review: {path}")
            for related in _residual_paths(app, fresh_item):
                if related not in paths:
                    paths.append(related)
        else:
            paths.append(Path(path))
    if paths:
        _quarantine(app, paths)
    for item in plan.get("items") or []:
        if item.get("blocked"):
            print(f"Keep {item['path']}: {item['blocked']}")
        elif item.get("category") != "recovery" and item["path"] in wanted:
            print(f"Removed {item['path']} ({item['size']} bytes)")
    for notice in fresh.get("notices", []):
        print(notice)
    return plan


def apply_clean(app, plan):
    """Apply one reviewed Clean selection under the maintenance lock."""
    if not isinstance(plan, dict) or plan.get("kind") != "clean":
        raise RuntimeError("Unknown Clean plan")
    running = _require_clean_idle(app)
    return _apply_clean_idle(app, plan, running)


def _selected_clean(plan, select):
    chosen = list(select) if select else plan.get("default_selection", [])
    if chosen:
        return select_clean(plan, chosen)
    return dict(plan, items=[], selection=[], total=0)


def clean(app, dry_run, select=()):
    if dry_run:
        plan = plan_clean(app)
        if select:
            selected = select_clean(plan, select)
        else:
            selected = dict(plan, selection=list(plan["default_selection"]))
        print_clean(selected)
        return selected
    with locked(app, recover=False):
        running = _require_clean_idle(app)
        renorm_install.recover(app)
        _recover_clean(app)
        plan = _build_clean_plan(app, running)
        selected = _selected_clean(plan, select)
        return _apply_clean_idle(app, selected, running)


def print_clean(plan):
    total = 0
    selection = (set(plan["selection"]) if plan.get("selection") is not None else None)
    for item in plan["items"]:
        blocked = bool(item.get("blocked"))
        if blocked:
            state = "keep"
        elif selection is None:
            state = "remove" if item.get("default") else "available"
        elif item["path"] in selection:
            state = "remove"
        else:
            state = "available"
        if state == "remove":
            total += item["size"]
        print(f"{state:9} {clean_category_label(item):16} {item['path']} "
              f"({item['size']} bytes) - {item['description']}")
    for notice in plan.get("notices", []):
        print(notice)
    if plan.get("blocked"):
        print("Close running RenormTerm work before cleaning: " + plan["blocked"])
    print(f"Total removable: {total} bytes")


def _uninstall_blockers(app):
    running = activity(app)
    return [_activity_message(running)] if _active(running) else []


USER_CONFIG_NAMES = {
    "config.json", "settings.json", "local.lua",
    "menu-theme", "tab-icons", "file-tabs",
}
GENERATED_CONFIG_NAMES = {"settings.lock"}


def _prune_application_store(app):
    """Remove only empty, user-owned application directories left by uninstall."""
    versions = renorm_managed.store(app) / "versions"
    for path in (versions, versions.parent):
        try:
            renorm_managed.private_directory(path)
            marker = path / renorm_managed.DS_STORE
            try:
                info = marker.lstat()
            except FileNotFoundError:
                pass
            else:
                if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid():
                    marker.unlink()
            path.rmdir()
        except (OSError, RuntimeError):
            continue
        print(f"Remove {path}")


def _uninstall_config_items(app, owned_links, keep_config):
    if not app.CONFIG.is_dir() or app.CONFIG.is_symlink():
        return []
    linked = {Path(path) for path in owned_links}
    items = []
    for path in sorted(app.CONFIG.iterdir()):
        if path in linked:
            continue
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
        except OSError:
            continue
        if path.name in GENERATED_CONFIG_NAMES:
            items.append(_clean_item("config", path, "Generated configuration lock"))
        elif not keep_config and path.name in USER_CONFIG_NAMES:
            items.append(_clean_item("config", path, "User configuration"))
    return items


def _uninstall_state_items(app):
    if not app.STATE.is_dir() or app.STATE.is_symlink():
        return []
    journal = _clean_journal(app)
    items = []
    for path in sorted(app.STATE.iterdir()):
        if path in (journal, app.MANIFEST):
            continue
        if path.name == "managed":
            items.append(_clean_item("recovery", path, "Project and terminal recovery records"))
        elif path.name == "dependencies.json":
            items.append(_clean_item("ownership", path, "Dependency ownership records"))
        else:
            items.append(_clean_item("state", path, "RenormTerm state"))
    return items


def _check_uninstall_roots(app):
    """Keep recursive removal separate from configuration and journal storage."""
    sockets = Path(app.zellij_env(False)["ZELLIJ_SOCKET_DIR"])
    roots = [app.CONFIG, app.STATE, app.DATA, app.CACHE, renorm_managed.store(app)]
    if sockets not in (app.CACHE, app.DATA):
        roots.append(sockets)
    resolved = sorted((path.resolve() for path in roots), key=lambda path: len(path.parts))
    for index, path in enumerate(resolved):
        for other in resolved[:index]:
            # Compare directory identities too, including differently cased
            # ancestors on a case-insensitive filesystem.
            ancestor = Path(*path.parts[:len(other.parts)])
            if ancestor == other or (ancestor.exists() and other.exists() and ancestor.samefile(other)):
                raise RuntimeError(f"Uninstall paths overlap: {path} and {other}")
    return sockets


def plan_uninstall(app, keep_config=False):
    sockets = _check_uninstall_roots(app)
    current = app.manifest() if hasattr(app, "manifest") else {}
    deployment = renorm_deployment.inspect(app, current)
    if current and not deployment["registered"]:
        raise RuntimeError("Deployment points to a different application or artifact")
    if deployment["owner"] == "external":
        raise RuntimeError("The application is externally managed")
    if renorm_install.transaction_pending(app):
        raise RuntimeError("Recover the interrupted installation transaction before uninstalling")
    owned_links = [path for path in app.paths()
                   if app.owned_link(path, current.get("links", {}))]
    items = []
    try:
        items.extend(_clean_item(
            "application", entry["path"], "Owned application artifact" if entry["deletable"]
            else entry["reason"], blocked=entry["reason"])
            for entry in renorm_managed.application_cleanup_report(
                app, include_active=True))
    except (OSError, RuntimeError, ValueError) as error:
        raise RuntimeError(f"Application cleanup is unavailable: {error}") from error
    if app.DATA.is_dir() and not app.DATA.is_symlink():
        items.append(_clean_item("runtime", app.DATA, "Private runtime and editor data"))
    if app.CACHE.is_dir() and not app.CACHE.is_symlink():
        items.append(_clean_item("cache", app.CACHE, "Caches and compiled Lua"))
    if (sockets.is_dir() and not sockets.is_symlink()
            and sockets != app.CACHE and sockets != app.DATA):
        items.append(_clean_item("cache", sockets, "Zellij runtime sockets"))
    items.extend(_uninstall_state_items(app))
    items.extend(_clean_item("links", path, "Deployment link") for path in owned_links)
    items.extend(_uninstall_config_items(app, owned_links, keep_config))
    if deployment["artifact"] and any(
        item["category"] not in ("links", "application")
        and app.ROOT.is_relative_to(Path(item["path"]).resolve())
        for item in items
    ):
        raise RuntimeError("Uninstall paths overlap the application directory")
    blockers = _uninstall_blockers(app) if current or items else []
    hooks = app.shell_hook_records(current) if hasattr(app, "shell_hook_records") else []
    hook_actions = (app.shell_hook_removal_plan(hooks)
                    if hasattr(app, "shell_hook_removal_plan") else [])
    return _json({
        "kind": "uninstall", "registered": bool(current),
        "keep_config": bool(keep_config), "items": items,
        "blockers": blockers, "shell_hooks": hooks,
        "shell_hook_actions": hook_actions,
    })


def print_uninstall(plan, dry_run=True):
    if not plan["registered"]:
        print("No RenormTerm deployment is registered.")
    for item in plan["items"]:
        if item["category"] == "application" and item.get("blocked"):
            print(f"Retain {item['category']:8} {item['path']} ({item['size']} bytes) - "
                  f"{item['description']}")
        else:
            print(f"Remove {item['category']:8} {item['path']} ({item['size']} bytes)")
    if plan.get("keep_config"):
        print("Keep user configuration (--keep-config).")
    for action in plan.get("shell_hook_actions") or []:
        label = f"recorded {action['shell'].title()} hook: {action['path']}"
        if action["action"] == "remove":
            print(f"Remove {label}")
        else:
            print(f"Keep {label} ({action['reason']})")
    if plan.get("blockers"):
        print("Uninstall blocked: " + "; ".join(plan["blockers"]))


def apply_uninstall(app, plan, dry_run=False):
    _check_uninstall_roots(app)
    if plan["blockers"]:
        raise RuntimeError("; ".join(plan["blockers"]))
    if renorm_install.transaction_pending(app):
        raise RuntimeError("Recover the interrupted installation transaction before uninstalling")

    def verify():
        messages = _uninstall_blockers(app)
        if messages:
            raise RuntimeError("; ".join(messages))

    applications = [Path(item["path"]) for item in plan["items"]
                    if item["category"] == "application" and not item.get("blocked")]
    if applications:
        available = set(renorm_managed.cleanup_candidates(app, include_active=True))
        if not set(applications) <= available:
            raise RuntimeError("Managed application ownership changed after reviewing uninstall")
        renorm_managed.check_inactive(app, sys.modules[__name__])
    if dry_run:
        return plan
    if plan.get("registered") or plan.get("items"):
        verify()
    _recover_clean(app)

    recorded = app.manifest() if hasattr(app, "manifest") else {}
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
    config_paths = [Path(item["path"]) for item in plan["items"] if item["category"] == "config"]
    if config_paths:
        _quarantine(app, config_paths)
    if hasattr(app, "remove_shell_hooks"):
        app.remove_shell_hooks(plan.get("shell_hooks"), False)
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
    for item in plan["items"]:
        if item["category"] == "application" and item.get("blocked"):
            print(f"Retained {item['path']}: {item['description']}")
    for path in (app.CONFIG, app.STATE):
        with suppress(OSError):
            path.rmdir()
    return plan


def uninstall(app, dry_run, keep_config=False, yes=False):
    if not dry_run and os.path.lexists(_clean_journal(app)):
        _check_uninstall_roots(app)
        _recover_clean(app)
    plan = plan_uninstall(app, keep_config)
    print_uninstall(plan, dry_run)
    if dry_run:
        return plan
    if plan["blockers"]:
        raise RuntimeError("; ".join(plan["blockers"]))
    if not yes:
        if not os.isatty(0):
            raise RuntimeError("Use --yes to confirm uninstall from a script")
        if input("Uninstall RenormTerm? [y/N] ").strip().lower() not in ("y", "yes"):
            raise RuntimeError("Uninstall cancelled")
    return apply_uninstall(app, plan, False)
