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
import socket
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
import renorm_validation


PACKAGE_JOURNAL = "package-transaction.json"
PACKAGE_TOKEN = "package-install.json"
PACKAGE_JOURNAL_VERSION = 1
PACKAGE_TRANSACTION_PREFIX = ".package-txn-"
PACKAGE_STATES = {"staging", "staged", "installing", "installed", "cleanup", "committed"}
PACKAGE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._+-]*$")


@contextmanager
def locked(app, *, deploying=False, expected_root=None):
    """Serialize every operation that can change a deployment."""
    if app.STATE.is_symlink():
        raise RuntimeError(f"Unexpected symlink: {app.STATE}")
    app.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(app.STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if expected_root is not None:
            current = app.manifest() if hasattr(app, "manifest") else {}
            deployment = renorm_deployment.inspect(app, current)
            if (Path(expected_root) != Path(app.ROOT)
                    or deployment["owner"] != "renormterm"
                    or not deployment["registered"]):
                raise RuntimeError(
                    "The active RenormTerm installation changed; rerun the operation")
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
            self.config, self.config_source = renorm_config.load_or_default(
                app, self.catalog, self.platform)
        else:
            self.config, self.config_source = config, "staged"
        self.usage = self.catalog.tool_usage(self.config, self.platform)
        self.saved = self.deps.saved()
        self.choices = dict(self.saved.get("selected", {}) or {})
        self.required = self.catalog.runtime_tools(self.config, self.platform)
        self.required_names = {name for name in self.required if name in self.deps.names}
        self.required_mason = {name for name in self.required if name in self.deps.mason}
        self._inventory = None
        self._observation = None
        self._policies = {}

    def observation(self):
        if self._observation is None:
            names = sorted(set(self.required_names) | set(self.required_mason))
            self._observation = self.deps.inventory(names, probe=False)
        return self._observation

    def observed(self, name):
        inventory = self.observation()
        if name in inventory:
            return inventory[name]
        return self.deps.inventory([name], probe=False)[name]

    def policy(self, name):
        """Return the configured provider decision for inventory presentation."""
        if name not in self._policies:
            decision = self.deps.resolve(name, self.config, probe=False)
            capabilities = self.deps.policy_capabilities(name)
            overrides = ((self.config.get("dependencies") or {})
                         .get("overrides") or {})
            configured = decision["provider"]
            self._policies[name] = {
                "name": name,
                "configured": configured,
                "provider": configured,
                "target": (str(decision["target"])
                           if decision["target"] is not None else None),
                "explicit": name in overrides,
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
    config, _ = renorm_config.load_or_default(app, catalog)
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
    choices = dict(deps.saved().get("selected") or {})
    mason_selected = set(deps.mason_selection() or ())
    refresh_names = {name for name in deps.release_refresh_names(choices)
                     if name in context.required_names}
    commands = runtime / "commands"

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
                      | set(shared_records) | set(choices))
    if names is not None:
        observed_names &= names
    observation = deps.inventory(sorted(catalog_names | observed_names), probe=False)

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
        if not path.is_file() or not os.access(path, os.X_OK):
            if path.is_dir():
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
        configured_target = resolution.get("target")
        binding_provider = None
        binding_path = None
        if selected_candidate is not None:
            record["selected"] = True
            binding_path = Path(selected_candidate["path"])
            binding_provider = ("private" if selected_candidate["source"] == "private"
                                else "shared")
        if configured_target is not None:
            aliases = None
            if name in deps.mason:
                aliases = renorm_deps.mason_wrapper_aliases(
                    deps, {name: deps.encode(Path(configured_target))}, runtime)
            binding_ok, applied, binding_error = renorm_validation.binding_state(
                deps, name, configured_target, aliases=aliases,
                primary=name not in deps.mason)
            if applied:
                binding_path = Path(applied)
                binding_provider = ("private" if (
                    binding_path.is_relative_to(app.RUNTIME_DATA)
                    or deps.managed_resolved(binding_path)) else "shared")
        elif selected_candidate is not None:
            binding_error = "configured provider is not installed"
        record["binding"] = {
            "provider": binding_provider,
            "path": str(binding_path) if binding_path is not None else None,
            "ok": binding_ok,
            "error": binding_error,
        }
        record["mismatch"] = bool(
            configured_target is not None and not binding_ok
            and selected_candidate is not None
            and binding_provider != provider)
        record["activation_pending"] = bool(
            provider_status == "compatible" and not binding_ok)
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
    validation = None
    if context.config_source != "staged":
        validation = renorm_validation.load_status(
            context.app, context=os.environ.get("RENORM_VALIDATION_CONTEXT"),
            deps=context.deps)
    require_binding = context.config_source != "staged"
    if not require_binding:
        try:
            base_config = renorm_config.load(context.app, context.catalog)
        except (OSError, RuntimeError, ValueError):
            base_config = None
        # Activation-only proposals leave existing wrappers untouched, so a
        # compatible but unbound installation is not usable after Apply.
        require_binding = renorm_config.activation_only(base_config, context.config)
    if validation is None:
        try:
            validation = renorm_validation.evaluate(
                context.app, context.config, platform=context.platform,
                require_binding=require_binding)
        except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
            report["validation_error"] = str(error)
    report["validation"] = validation
    duplicates = _inventory(context, context.config)["duplicates"]
    report["duplicates"] = duplicates
    names = {item["name"] for item in duplicates}
    for item in report["tools"]:
        item["duplicate"] = item["name"] in names
    return report


def _status(context, *, include_python=True):
    app = context.app
    installed, mason = context.installed()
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
    return _json(report)


def _manager_index(manager):
    """Read the existing project index once without creating a missing store."""
    empty = {"workspaces": {}, "terminals": {}, "operations": []}
    store = getattr(manager, "store", None)
    if store is None or not os.path.lexists(store):
        return empty, False
    try:
        with manager.locked() as data:
            workspaces = data.get("workspaces") or {}
            terminals = data.get("terminals") or {}
            registry = {name: record.get("path") for name, record in workspaces.items()
                        if isinstance(record, dict) and isinstance(record.get("path"), str)
                        and record["path"]}
            records = {identifier: dict(record) for identifier, record in terminals.items()
                       if isinstance(record, dict)}
            operations = [name for name, record in workspaces.items()
                          if isinstance(record, dict) and record.get("operation")]
    except (OSError, RuntimeError, ValueError, AttributeError, TypeError, KeyError):
        return empty, True
    return {"workspaces": registry, "terminals": records,
            "operations": operations}, False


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


def _session_labels(app, registry, origin, sessions):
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


def _endpoint_state(path):
    """Return (live, unknown) for one Unix socket endpoint."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False, False
    except OSError:
        return False, True
    if not stat.S_ISSOCK(info.st_mode):
        return False, True
    live = _session_endpoint_live(path)
    return bool(live), live is None


_ZELLIJ_INFRASTRUCTURE = {"api", "web_server_bus"}


def _zellij_sockets(root, exclude=None):
    """Return (session states, unknown) from direct Zellij session sockets."""
    states, unknown = {}, False
    try:
        entries = list(root.iterdir())
    except OSError:
        return states, True
    directories = [root]
    for entry in entries:
        if not entry.name.startswith("contract_version_"):
            continue
        try:
            if entry.is_symlink() or not entry.is_dir():
                unknown = True
                continue
        except OSError:
            unknown = True
            continue
        directories.append(entry)
    for directory in directories:
        try:
            children = list(directory.iterdir())
        except OSError:
            unknown = True
            continue
        for path in children:
            if path == exclude:
                continue
            if path.name in _ZELLIJ_INFRASTRUCTURE or path.name.startswith("."):
                continue
            try:
                info = path.lstat()
            except OSError:
                unknown = True
                continue
            if not stat.S_ISSOCK(info.st_mode):
                continue
            live = _session_endpoint_live(path)
            if live is None:
                unknown = True
            elif live:
                states[path.name] = True
            else:
                states.setdefault(path.name, False)
    return states, unknown


def _zellij_activity(app, manager):
    """Read direct Zellij session sockets without executing any client."""
    root = Path(app.zellij_env(False)["ZELLIJ_SOCKET_DIR"])
    try:
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            return {}, True
        if not root.exists():
            return {}, False
    except OSError:
        return {}, True
    return _zellij_sockets(root, getattr(manager, "socket", None))


def _terminal_label(records, identifier):
    record = records.get(identifier) or {}
    return record.get("name") or identifier


def _tmux_terminals(manager, records):
    """Return (labels, unknown) from bounded private tmux socket evidence."""
    control = getattr(manager, "socket", None)
    if control is None:
        return [], False
    live, unknown = _endpoint_state(control)
    if not live:
        return [], unknown
    labels = [_terminal_label(records, identifier) for identifier in sorted(records)]
    return labels or ["private backend"], unknown


def _platform_activity(app, manager, records):
    """Return (workspace sessions, terminal labels, unknown) from host evidence."""
    sessions, terminals, unknown = set(), [], False
    if app.host.DARWIN and hasattr(manager, "backend_owner"):
        try:
            owner = manager.backend_owner()
        except (OSError, RuntimeError, ValueError, AttributeError):
            owner = None
        if owner is None:
            unknown = True
        elif owner:
            terminals.append("private backend")
    elif app.host.MANAGED and hasattr(manager, "activity_scopes"):
        try:
            workspaces, identifiers, backend, uncertain = manager.activity_scopes()
        except (OSError, RuntimeError, ValueError, AttributeError):
            workspaces, identifiers, backend, uncertain = set(), set(), False, True
        sessions.update(workspaces)
        terminals.extend(_terminal_label(records, identifier)
                          for identifier in sorted(identifiers))
        if backend:
            terminals.append("private backend")
        unknown = uncertain
    return sessions, terminals, unknown


def activity(app):
    """Describe running components without changing them."""
    manager = app.manager()
    result = {"sessions": [], "terminals": [], "previews": [],
              "workspaces": [], "operations": [], "unknown": False}
    snapshot, index_unknown = _manager_index(manager)
    result["operations"] = snapshot["operations"]
    result["unknown"] |= index_unknown
    try:
        snapshot_method = getattr(manager, "client_snapshot", None)
        if snapshot_method is None:
            clients, client_unknown = {}, False
        else:
            clients, client_unknown = snapshot_method()
    except (OSError, RuntimeError, ValueError, AttributeError):
        clients, client_unknown = {}, True
    result["unknown"] |= client_unknown

    sessions, session_unknown = _zellij_activity(app, manager)
    result["unknown"] |= session_unknown
    states = dict(sessions)
    for name in clients:
        states[name] = True
    scope_sessions, terminals, scope_unknown = _platform_activity(
        app, manager, snapshot["terminals"])
    for name in scope_sessions:
        states[name] = True
    result["unknown"] |= scope_unknown

    tmux_terminals, tmux_unknown = _tmux_terminals(manager, snapshot["terminals"])
    result["unknown"] |= tmux_unknown
    for label in (*terminals, *tmux_terminals):
        if label not in result["terminals"]:
            result["terminals"].append(label)

    result["sessions"] = sorted(name for name, live in states.items() if live)
    try:
        origin = manager.origin(snapshot["workspaces"])
    except TypeError:
        try:
            origin = manager.origin()
        except (OSError, RuntimeError, AttributeError):
            origin = None
    except (OSError, RuntimeError, AttributeError):
        origin = None
    _labels, result["workspaces"] = _session_labels(
        app, snapshot["workspaces"], origin, result["sessions"])

    previews = [app.CACHE / "preview"]
    workspaces = app.CACHE / "workspaces"
    try:
        if workspaces.is_symlink():
            result["unknown"] = True
        else:
            previews.extend(path / "preview" for path in workspaces.iterdir()
                            if path.name.startswith(app.APP + "-")
                            and not path.is_symlink())
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError:
        result["unknown"] = True
    for preview in previews:
        try:
            info = preview.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            result["unknown"] = True
            continue
        if stat.S_ISLNK(info.st_mode):
            result["unknown"] = True
            continue
        if not stat.S_ISDIR(info.st_mode):
            continue
        try:
            entries = list(preview.iterdir())
        except OSError:
            result["unknown"] = True
            continue
        for path in entries:
            if path.name.isdecimal() and not app.host.preview_ended(path.name):
                result["previews"].append(str(path))
    return result


def _active(activity_result, include_previews=True):
    return bool(activity_result.get("sessions") or activity_result.get("terminals")
                or activity_result.get("operations")
                or activity_result.get("unknown")
                or (include_previews and activity_result.get("previews")))


def _activity_message(activity_result):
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
    try:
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


def update_reason(app, name, deps=None, installed=None):
    """Explain why one installed private release needs a refresh."""
    deps = deps or renorm_deps.Dependencies(app)
    release = deps.releases.get(name) or {}
    target_pin = release.get("sha256")
    saved = deps.saved()
    old_pin = (saved.get("releases") or {}).get(name)
    if installed is None:
        installed = _installed_version(deps, app, name)
    else:
        installed = _version_number(installed)
    target = _release_version(deps, name)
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


def install(app, options):
    if getattr(options, "prune_unused_private", False) and not getattr(options, "dry_run", False):
        running = activity(app)
        if _active(running):
            raise RuntimeError("Close running RenormTerm work before pruning private dependencies: "
                               + _activity_message(running))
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
    for name in required | required_mason:
        value = (deps.saved().get("selected") or {}).get(name)
        applied[name] = is_private_path(value) if isinstance(value, str) else False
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


def _config_copy(config):
    return json.loads(json.dumps(config))


def _config_digest_value(snapshot):
    return None if snapshot is None else hashlib.sha256(snapshot).hexdigest()


def _install_options(config, *, update=False, local=False, dry_run=False,
                     expected_config=None, archives=None, pilot=False,
                     repair=(), install_token=None, excluded_packages=(),
                     removed_mason=()):
    """Build the same option shape used by the CLI and Manager installs."""
    options = SimpleNamespace(
        config_data=_config_copy(config), update=update, local=local,
        dry_run=dry_run, archives=archives, mode=None, dep=[], preset=None,
        feature=[], language=[], component=[], pilot=pilot,
        prune_unused_private=False, full_scan=True,
        repair=sorted(set(repair or ())), install_token=install_token,
        excluded_packages=sorted(set(excluded_packages or ())),
        removed_mason=sorted(set(removed_mason or ())),
    )
    if expected_config is not None:
        options.expected_config = expected_config
    return options


def _capture_install(app, options, refresh=()):
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        app.install(options, refresh=refresh)
    return "\n".join(line.rstrip() for line in buffer.getvalue().splitlines()).strip()


def _provider_from_method(method):
    return "private" if method in ("private", "mason") else None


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


def _link_items(links, names):
    features, components = {}, {}
    for name in names:
        for item in links.get("features", {}).get(name, []):
            features[item["id"]] = item
        for item in links.get("components", {}).get(name, []):
            components[(item["language"], item["role"])] = item
    return features, components


def _config_changes(base, staged):
    features, components, policies = [], [], []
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
    base_overrides = (base.get("dependencies") or {}).get("overrides") or {}
    staged_overrides = (staged.get("dependencies") or {}).get("overrides") or {}
    for name in sorted(set(base_overrides) | set(staged_overrides)):
        before = base_overrides.get(name)
        after = staged_overrides.get(name)
        if before != after:
            policies.append({"name": name, "before": before, "after": after})
    return {"features": features, "components": components,
            "retention": [], "policies": policies}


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
    return {"kind": "external", "name": name}


def _decision_label(decision):
    if not decision or not decision.get("target"):
        return ""
    result = decision.get("result") or {}
    return " · ".join(str(value) for value in (
        decision.get("provider") or "", result.get("version") or "") if value)



def _availability_results(app, deps, report):
    status = renorm_validation.load_status(
        app, context=os.environ.get("RENORM_VALIDATION_CONTEXT"), deps=deps)
    results = {}
    if status:
        for tool, value in (status.get("tools") or {}).items():
            results[tool] = {"ok": bool(value.get("ok")),
                             "error": value.get("error") or ""}
    if not results:
        for item in report.get("packages", []):
            if item.get("kind") == "python":
                continue
            results[item["name"]] = {
                "ok": bool(item.get("installed") and not item.get("damaged")),
                "error": item.get("error") or "",
            }
    return results


def plan_package_uninstall(app, name, config=None, installation=None):
    """Plan removing one logical package and its real dependents.

    Removal never changes feature/component preferences. The plan reports which
    enabled functionality loses its provider and whether the configured
    provider remains compatible after the removal.
    """
    context = Context(app, config)
    base = renorm_config.load_or_default(app, context.catalog, context.platform)[0]
    if config is None:
        config = base
    staged = _config_copy(config)
    catalog, platform, deps = context.catalog, context.platform, context.deps
    report = inventory(app, staged, base_config=base, observe=True)
    record = report["by_name"].get(name)
    if record is None:
        raise RuntimeError(f"Unknown package: {name}")
    private_tools = deps.private_tools(with_size=True)
    mason_packages = deps.mason_receipts(with_size=True)
    unknown_mason = set(deps.mason_unknown())
    base_links = catalog.links(platform, base)
    staged_links = catalog.links(platform, staged)
    catalog_links = catalog.links(platform)
    dependents = sorted(
        dependent for dependent in catalog.runtime_dependents({name})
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

    targets = [name] if candidate else [name] + dependents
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
    retained = []

    normalized = catalog.normalized(staged)

    if removals:
        running = activity(app)
        if _active(running):
            blockers.append("Close running RenormTerm work before removing packages: "
                            + _activity_message(running))

    excluded_names, replacement_names = [], []
    impact = {"features": [], "components": [], "provider_after": ""}

    def excluded_by_removal(tool, path):
        for item in removals:
            if item.get("name") != tool:
                continue
            if (_same_install(path, item.get("path"))
                    or _same_install(path, item.get("link"))):
                return True
            try:
                target = Path(path).resolve()
                for root in (item.get("path"), item.get("link")):
                    if not root:
                        continue
                    directory = Path(root).resolve()
                    if target == directory or target.is_relative_to(directory):
                        return True
            except (OSError, RuntimeError):
                pass
        return False

    def resolved(tool, exclude=None, policy=None):
        try:
            return deps.resolve(tool, normalized, policy=policy,
                                exclude=exclude, probe=True, recheck=True)
        except (OSError, RuntimeError, sp.SubprocessError) as error:
            return {"target": None, "provider": None, "candidates": [],
                    "status": "uninstalled", "error": str(error)}

    if candidate is not None and not candidate["active"]:
        current = resolved(name)
        if current.get("target"):
            candidate = dict(candidate, preserve_target=str(current["target"]))

    before_results = _availability_results(app, deps, report)
    after_results = dict(before_results)
    tools = set()
    for identifier in affected_features:
        tools.update((catalog.features.get(identifier) or {}).get("tools", []))
    for item in affected_components.values():
        tools.update(((catalog.languages.get(item["language"]) or {})
                      .get("components", {}).get(item["role"], [])))
    tools.update(item["name"] for item in removals)
    tools.update(dependents)
    before_decisions, after_decisions = {}, {}
    for tool in sorted(tools):
        before_decisions[tool] = resolved(tool)
        after_decisions[tool] = resolved(tool, excluded_by_removal)
        before_results[tool] = {
            "ok": bool(before_decisions[tool].get("target")),
            "error": before_decisions[tool].get("error") or "",
        }
        after_results[tool] = {
            "ok": bool(after_decisions[tool].get("target")),
            "error": after_decisions[tool].get("error") or "",
        }
    before_features, before_components, _ = renorm_validation.feature_status(
        catalog, normalized, before_results, platform)
    after_features, after_components, _ = renorm_validation.feature_status(
        catalog, normalized, after_results, platform)
    for identifier, item in affected_features.items():
        item["enabled"] = bool(item.get("enabled_staged")
                               or item.get("enabled_applied"))
        item["available_before"] = bool(before_features.get(identifier))
        item["available_after"] = bool(after_features.get(identifier))
        tools_for_feature = (catalog.features.get(identifier) or {}).get("tools", [])
        item["provider_after"] = (_decision_label(after_decisions.get(name))
                                  if name in tools_for_feature else "")
    for key, item in affected_components.items():
        item["enabled"] = bool(item.get("enabled_staged")
                               or item.get("enabled_applied"))
        item["available_before"] = bool(
            (before_components.get(item["language"]) or {}).get(item["role"]))
        item["available_after"] = bool(
            (after_components.get(item["language"]) or {}).get(item["role"]))
        tools_for_component = ((catalog.languages.get(item["language"]) or {})
                               .get("components", {}).get(item["role"], []))
        item["provider_after"] = (_decision_label(after_decisions.get(name))
                                  if name in tools_for_component else "")
    impact["features"] = [{"name": item["name"],
                           "available": item["available_after"],
                           "available_before": item["available_before"],
                           "provider": item["provider_after"]}
                          for item in affected_features.values() if item["enabled"]]
    impact["components"] = [{"name": item["label"],
                             "available": item["available_after"],
                             "available_before": item["available_before"],
                             "provider": item["provider_after"]}
                            for item in affected_components.values() if item["enabled"]]
    target_decision = after_decisions.get(name) or resolved(name, excluded_by_removal)
    impact["provider_after"] = _decision_label(target_decision)
    if name in catalog.core and target_decision.get("target") is None:
        errors.append(f"{name}: removing this installation would leave a core "
                      "dependency without a compatible configured provider")
    for item in removals:
        target = item["name"]
        decision = after_decisions.get(target) or resolved(
            target, excluded_by_removal)
        if decision.get("target") is None:
            excluded_names.append(target)
        else:
            replacement_names.append(target)

    changes = _config_changes(base, normalized)
    for feature in changes["features"]:
        if feature["id"] in catalog.features:
            feature["name"] = catalog.features[feature["id"]]["name"]
    for component in changes["components"]:
        language = catalog.languages.get(component["language"]) or {}
        component["label"] = f"{language.get('name', component['language'])} "\
                             f"{component['role'].upper()}"
    if not removals and not external and candidate is None:
        notes.append("No installation files will be removed")
    external_name = next((item for item in targets
                          if (by_name.get(item) or {}).get("kind") == "external"), None)
    if external:
        notes.insert(0, f"{name} is provided outside RenormTerm and will not be deleted.")

    plan_output, plan_providers, plan_actions = "", {}, {}
    plan_blockers, install_signature = [], None
    if not errors:
        excluded = excluded_names
        repair = replacement_names
        options = _package_install_options(normalized, name, candidate,
                                           excluded=excluded, repair=repair,
                                           scope=repair, dry_run=True)
        try:
            plan_output = _capture_install(app, options)
            normalized = catalog.normalized(options.config_data)
            install_signature = _install_signature(options)
            plan_providers = install_signature["providers"]
            plan_actions = install_signature["actions"]
            plan_blockers = install_signature["blockers"]
            expected_paths = {}
            for target in set(replacement_names) | (
                    {name} if candidate is not None else set()):
                decision = (target_decision if target == name
                            else after_decisions.get(target) or {})
                if decision.get("target"):
                    expected_paths[target] = decision["target"]
            for target, expected in expected_paths.items():
                replacement = install_signature["paths"].get(target)
                replacement_path = Path(replacement) if replacement else None
                if replacement_path is not None and not replacement_path.is_absolute():
                    replacement_path = app.RUNTIME_DATA / replacement_path
                if (replacement_path is None
                        or replacement_path.resolve() != Path(expected).resolve()):
                    errors.append("The resolver cannot guarantee the reviewed configured "
                                  f"provider for {target}; review it again")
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
                   "external" if external else "remove"),
        "installation": installation,
        "excluded_installation": dict(candidate, name=name) if candidate is not None else None,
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
        "excluded_packages": sorted(excluded_names),
        "replacement_names": sorted(set(replacement_names)),
        "impact": impact,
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
        if path == package:
            if _lexists(path) and (path.is_symlink() or not path.is_dir()):
                raise RuntimeError(f"Unsafe Mason package path: {path}")
            return path
        if path == staging:
            if (_lexists(path) and not path.is_symlink()
                    and not path.is_dir()):
                raise RuntimeError(f"Unsafe Mason staging path: {path}")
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
        commands = app.RUNTIME_DATA / "commands"
        if commands.is_symlink():
            raise RuntimeError("command wrapper directory is a symlink or unsafe")
        command = commands / item["name"]
        if _lexists(command):
            if command.is_symlink() or not command.is_file():
                paths.append(command)
                return paths
            parsed = renorm_deps.command_target(app.RUNTIME_DATA, item["name"])
            try:
                owned = bool(parsed and (parsed.is_relative_to(root)
                                         or parsed.resolve().is_relative_to(root.resolve())))
            except (OSError, RuntimeError):
                owned = False
            if owned:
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
                raise RuntimeError("Shared cleanup is no longer supported; resolve this "
                                   "interrupted legacy transaction manually")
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
        "bindings": dict(getattr(options, "plan_bindings", None) or {}),
        "binding_changes": list(getattr(options, "plan_binding_changes", None) or []),
        "blockers": list(getattr(options, "plan_blockers", None) or []),
    }
    if getattr(options, "manager_apply", False):
        signature["execution"] = getattr(options, "plan_execution", None)
        signature["deployment"] = getattr(options, "plan_deployment", None)
    if getattr(options, "plan_clangd", None):
        signature["clangd"] = options.plan_clangd
    return signature


def _package_install_options(config, name, installation=None, excluded=(), scope=None, **kwargs):
    options = _install_options(config, excluded_packages=excluded, **kwargs)
    options.review_observation = True
    options.preserve_policy = True
    options.forced_scope = sorted(set(scope or ()))
    options.scoped = scope is not None
    if installation is not None:
        options.manager_apply = True
        options.installation_to_remove = dict(installation, name=name)
    elif scope is not None:
        options.manager_apply = True
    return options


def _package_install_signature(app, config, name=None, installation=None, excluded=(),
                               scope=(), repair=()):
    options = _package_install_options(config, name, installation, excluded=excluded,
                                       scope=scope, repair=repair, dry_run=True)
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
    excluded = plan.get("excluded_packages")
    if excluded is None:
        excluded = ([item["name"] for item in removals]
                    if plan.get("excluded_installation") is None else ())
    repair = list(plan.get("replacement_names") or ())
    data = _stage_package_removals(
        app, removals, base=base, target=target,
        shared=shared, private=private, mason=mason)
    try:
        installation = plan.get("excluded_installation")
        if installation is not None:
            signature = _package_install_signature(
                app, config, plan["name"], installation, excluded=excluded,
                scope=repair, repair=repair)
        else:
            signature = _package_install_signature(
                app, config, excluded=excluded, scope=repair, repair=repair)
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
            config, plan["name"], installation, excluded=excluded,
            repair=repair, scope=repair,
            removed_mason=mason,
            expected_config=current, pilot=True,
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


def plan_package_repair(app, names, config=None, *, install_missing=False, activate=False):
    """Plan an explicit package install, redeploy or readiness repair."""
    context = Context(app, config)
    report = inventory(app, context.config, base_config=renorm_config.load_or_default(
        app, context.catalog, context.platform)[0])
    deps = context.deps
    items, errors = [], []
    refresh_private = []
    # An explicitly named package is repaired on its own evidence, even when
    # configuration no longer requires it.
    refreshable = deps.release_refresh_names(context.choices)
    for name in sorted(dict.fromkeys(names or ())):
        record = report["by_name"].get(name)
        if record is None:
            errors.append(f"{name}: not a supported package")
            continue
        # An explicit repair validates the named installation now; listing
        # evidence is deliberately cached.
        decision = deps.resolve(name, context.config, probe=True, recheck=True)
        aliases = (renorm_deps.mason_wrapper_aliases(
            deps, {name: deps.encode(decision["target"])}, app.RUNTIME_DATA)
            if name in deps.mason and decision["target"] is not None else None)
        bound, _applied, binding_error = renorm_validation.binding_state(
            deps, name, decision["target"], aliases=aliases,
            primary=name not in deps.mason)
        record = dict(
            record,
            installed=decision["status"] == "compatible",
            compatible=decision["status"] == "compatible" and bound,
            damaged=decision["status"] == "incompatible" or (
                decision["status"] == "compatible" and not bound),
            unverified=decision["status"] == "not-checked",
            error=decision["error"] or binding_error,
        )
        if activate:
            if decision["status"] != "compatible":
                errors.append(f"{name}: configured provider is not compatible: "
                              + decision["error"])
            elif bound:
                errors.append(f"{name}: execution binding is already active")
            else:
                items.append({"name": name, "action": "activate",
                              "reason": binding_error or "execution binding needs activation"})
            continue
        installed = bool(record.get("installed"))
        present = bool(record.get("evidence") or installed)
        if name in deps.mason:
            if record.get("ownership") not in (None, "renormterm"):
                errors.append(f"{name}: a manual Mason package cannot be changed automatically")
                continue
            if context.policy(name)["configured"] != "private":
                errors.append(f"{name}: configured for Shared use; manage Shared software "
                              "outside RenormTerm")
                continue
            if install_missing and not installed and not context.policy(name)["installable"]:
                errors.append(f"{name}: configured for Shared use; install Shared software "
                              "outside RenormTerm")
                continue
            if not install_missing and not (record.get("damaged") or record.get("unverified")):
                errors.append(f"{name}: no Mason readiness repair is needed")
                continue
            if install_missing and installed and not record.get("damaged"):
                errors.append(f"{name}: the package is already installed")
                continue
            items.append({"name": name,
                          "action": "mason-reinstall" if present else "mason-install",
                          "reason": ("Mason executable is not ready" if present else
                                     "not installed")})
        elif name in deps.releases:
            policy = context.policy(name)["configured"]
            if policy != "private":
                errors.append(f"{name}: configured for Shared use; manage Shared software "
                              "outside RenormTerm")
                continue
            needs_update = bool(record.get("needs_update") or name in refreshable)
            if install_missing and not installed:
                items.append({"name": name, "action": "private-install",
                              "reason": "not installed"})
                continue
            reason = record.get("refresh_reason") or (
                update_reason(app, name, deps=deps) if needs_update else None)
            if not install_missing and not (record.get("damaged") or needs_update):
                errors.append(f"{name}: no release repair is needed")
                continue
            if install_missing and installed and not (record.get("damaged") or needs_update):
                errors.append(f"{name}: the package is already installed")
                continue
            shared = record.get("source") == "shared"
            if shared:
                errors.append(f"{name}: external Shared software is managed by the user; "
                              "repair it outside RenormTerm")
                continue
            if needs_update:
                refresh_private.append(name)
            items.append({"name": name, "action": "private-redeploy",
                          "reason": reason or ("damaged installation" if not installed
                                               else "redeploy")})
        else:
            errors.append(f"{name}: this package has no supported automatic installation")
    options = _package_install_options(
        context.config, names[0] if names else None, scope=names,
        update=bool(refresh_private), dry_run=True,
        repair=[] if activate else names)
    output = ""
    if not errors:
        try:
            output = _capture_install(app, options, refresh=refresh_private)
        except (OSError, RuntimeError, sp.SubprocessError) as error:
            errors.append(str(error))
    blockers = list(getattr(options, "plan_blockers", []) or [])
    if refresh_private:
        running = activity(app)
        if _active(running):
            blockers.append("Close running RenormTerm work before replacing packages: "
                            + _activity_message(running))
    return _json({
        "kind": "repair",
        "items": items,
        "refresh_private": refresh_private,
        "update": bool(refresh_private),
        "errors": errors,
        "blockers": blockers,
        "output": output,
        "install_signature": _install_signature(options) if not errors else None,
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
    names = [item["name"] for item in plan.get("items") or []]
    options = _package_install_options(
        config, names[0] if names else None, scope=names,
        update=bool(plan.get("update")), expected_config=current,
        pilot=True,
        repair=([] if all(item.get("action") == "activate"
                          for item in plan.get("items") or ()) else names))
    options.reviewed_signature = plan.get("install_signature")
    options.yes = True
    app.install(options, refresh=list(plan.get("refresh_private") or []))
    return plan


def print_package_uninstall(plan):
    print(f"Uninstall {plan['label']}: {plan['action']} | "
          f"{plan.get('record', {}).get('source') or 'unknown'} | "
          f"{plan.get('record', {}).get('ownership') or 'unknown'}")
    impact = plan.get("impact") or {}
    for item in impact.get("features", []):
        state = ("Remaining" if item.get("available") else
                 "Unavailable" if item.get("available_before") else "Already unavailable")
        print(f"{state} feature: " + item["name"]
              + (f" via {item['provider']}" if item.get("provider") and item.get("available") else ""))
    for item in impact.get("components", []):
        state = ("Remaining" if item.get("available") else
                 "Unavailable" if item.get("available_before") else "Already unavailable")
        print(f"{state} component: " + item["name"]
              + (f" via {item['provider']}" if item.get("provider") and item.get("available") else ""))
    if plan.get("dependents"):
        print("Affected packages: " + ", ".join(plan["dependents"]))
    if plan.get("retained"):
        print("Release retention: " + ", ".join(plan["retained"]))
    for item in plan.get("remove", []):
        print(f"Remove {item['kind']} {item['name']}: {item.get('path') or item.get('link')}")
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








def plan_mason_removal(app, names, owned_only=False):
    """Plan explicit removal of named Mason packages."""
    context = Context(app)
    packages = context.deps.mason_receipts(with_size=True)
    unknown = set(context.deps.mason_unknown())
    items, errors = [], []
    for name in sorted(dict.fromkeys(names)):
        if name in context.required_mason:
            errors.append(f"{name}: selected for execution; remove it from Dependencies first")
            continue
        package = packages.get(name)
        if package:
            owned = context.deps.mason_owned(name, packages)
            if owned_only and not owned:
                errors.append(f"{name}: manual or unverified Mason package; preserve it")
                continue
            items.append({"name": name, "path": package["path"],
                          "version": package["version"], "size": package["size"],
                          "receipt_sha256": package["receipt_sha256"],
                          "backend": "Mason", "source": "private",
                          "ownership": "renormterm" if owned else "user"})
        elif name in unknown:
            if owned_only:
                errors.append(f"{name}: Mason ownership is unverified; preserve it")
                continue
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
    """Remove named owned Mason packages through the reviewed package transaction."""
    _recover_package_transaction(app)
    report = inventory(app)
    plans, errors = [], []
    for name in sorted(dict.fromkeys(names)):
        record = report["by_name"].get(name)
        candidates = [item for item in (record or {}).get("candidates", [])
                      if item.get("source") == "private"
                      and item.get("backend") == "Mason"
                      and item.get("ownership") == "renormterm"]
        if not candidates:
            errors.append(f"{name}: no removable RenormTerm-owned Mason package")
            continue
        candidate = next((item for item in candidates if item.get("active")),
                         candidates[0])
        plan = plan_package_uninstall(
            app, name, installation=package_installation(candidate))
        if plan.get("errors") or plan.get("blockers"):
            errors.extend(plan.get("errors") or plan.get("blockers"))
            continue
        plans.append(plan)
    result = {"items": [item for plan in plans for item in plan.get("remove", [])],
              "errors": errors}
    for plan in plans:
        print_package_uninstall(plan)
    if errors or dry_run:
        return result
    if not confirmed:
        if not os.isatty(0):
            raise RuntimeError("Use --yes to confirm explicit Mason removal from a script")
        if input("Remove the Mason packages shown above? [y/N] ").strip().lower() not in ("y", "yes"):
            return result
    for plan in plans:
        current = plan_package_uninstall(
            app, plan["name"], installation=plan.get("installation"))
        if current.get("errors") or current.get("blockers"):
            raise RuntimeError("; ".join(current.get("errors")
                                         or current.get("blockers")))
        apply_package_uninstall(app, current)
    return result


def clean_category_label(item):
    return {
        "disposable": "Disposable",
        "inactive": "Inactive Private",
        "unused": "Unused Private",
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


def _package_clean_items(context, blocked):
    """Classify owned Private installations from authoritative resolver targets."""
    usage = context.catalog.runtime_closure(
        context.catalog.runtime_tools(context.config, context.platform)
        | set(context.catalog.install))
    items, notices = [], []
    decisions = {}

    def decision(name):
        if name not in decisions:
            decisions[name] = context.deps.resolve(name, context.config, probe=False)
        return decisions[name]

    def active_private(name, path):
        saved = context.choices.get(name)
        if isinstance(saved, str):
            value = Path(saved)
            if not value.is_absolute():
                value = context.app.RUNTIME_DATA / value
            try:
                if value.resolve().is_relative_to(Path(path).resolve()):
                    return True
            except (OSError, RuntimeError):
                pass
        target = decision(name).get("target")
        if target is None:
            return False
        try:
            return Path(target).resolve().is_relative_to(Path(path).resolve())
        except (OSError, RuntimeError):
            return False

    def configured(name):
        return decision(name).get("provider") or "shared"

    def add(name, path, source, backend, version, group, description):
        items.append(_clean_item(
            group, path, description, blocked=blocked, kind="package",
            name=name, group=group,
            installation={"source": source, "backend": backend,
                          "installation": str(path)},
            source=source, backend=backend, version=version,
            default_selected=False))

    private_tools = context.deps.private_tools(with_size=True)
    for name, info in sorted(private_tools.items()):
        directory = Path(info["directory"])
        if active_private(name, directory):
            if name in usage:
                continue
            add(name, directory, "private", "Official Release", None, "unused",
                f"Private {name} is not needed by configured-On features or components")
        else:
            add(name, directory, "private", "Official Release", None, "inactive",
                f"Inactive Private copy; configured provider is "
                f"{str(configured(name)).title()}")

    packages = context.deps.mason_receipts(with_size=True)
    for name, package in sorted(packages.items()):
        if not context.deps.mason_owned(name, packages):
            notices.append(f"Keep manual or unverified Mason package {name}")
            continue
        directory = Path(package["path"])
        if active_private(name, directory):
            if name in usage:
                continue
            add(name, directory, "private", "Mason", package.get("version"), "unused",
                f"Private {name} is not needed by configured-On features or components")
        else:
            add(name, directory, "private", "Mason", package.get("version"), "inactive",
                f"Inactive Private copy; configured provider is "
                f"{str(configured(name)).title()}")
    for name in context.deps.mason_unknown():
        notices.append(f"Keep manual or unverified Mason package {name}")
    return items, notices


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
    package_items, package_notices = _package_clean_items(context, blocked)
    items.extend(package_items)
    notices.extend(package_notices)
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
        for entry in renorm_managed.application_cleanup_report(app):
            reason = entry["reason"]
            items.append(_clean_item(
                "application", entry["path"],
                "Inactive owned application artifact" if not reason else reason,
                blocked=reason))
    except (OSError, RuntimeError, ValueError) as error:
        notices.append(f"Application cleanup is unavailable: {error}")
    for path, mode in _recover_clean(app, dry=True):
        item = _clean_item("recovery", None, "Interrupted clean transaction", name=path.name)
        item.update(path=str(path), size=0 if stat.S_ISLNK(mode) else _size(path))
        items.append(item)
    return _json({"kind": "clean", "items": items, "notices": notices,
                  "default_selection": [item["path"] for item in items
                                        if item.get("default") and not item.get("blocked")],
                  "total": sum(item["size"] for item in items if not item["blocked"]),
                  "blocked": blocked, "running": running})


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


def _quarantine(app, paths, identities=None):
    versions = renorm_managed.store(app) / "versions"
    for path in paths:
        if (path.parent == versions and deployment.digest(path.name)
                and not renorm_managed.deletable_version(app, path)):
            raise RuntimeError(f"Application version changed before removal: {path}")
    entries = [{"path": str(path),
                "quarantine": str(path.with_name(f".renorm-clean-{uuid.uuid4().hex}-{path.name}"))}
               for path in paths]
    identities = identities or {}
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

    def stage(entry):
        path, quarantine = Path(entry["path"]), Path(entry["quarantine"])
        identity = identities.get(entry["path"])
        if identity is None:
            if not os.path.lexists(path):
                return
            if os.path.lexists(quarantine):
                raise RuntimeError(f"Clean quarantine already exists: {quarantine}")
            path.rename(quarantine)
            return
        with _open_clean_directory(path.parent) as directory:
            if directory is None:
                return
            parent = os.fstat(directory)
            if (parent.st_dev != identity["directory_device"]
                    or parent.st_ino != identity["directory_inode"]
                    or parent.st_uid != identity["directory_uid"]):
                raise RuntimeError(f"Private filetype directory changed before removal: {path.parent}")
            try:
                info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                return
            if (not stat.S_ISREG(info.st_mode) or info.st_dev != identity["device"]
                    or info.st_ino != identity["inode"] or info.st_uid != identity["uid"]
                    or stat.S_IFMT(info.st_mode) != identity["type"]):
                raise RuntimeError(f"Private filetype file changed before removal: {path}")
            try:
                os.stat(quarantine.name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise RuntimeError(f"Clean quarantine already exists: {quarantine}")
            os.rename(path.name, quarantine.name, src_dir_fd=directory, dst_dir_fd=directory)

    write("staging")
    try:
        for entry in entries:
            stage(entry)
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
    context = Context(app)
    packages = deps.mason_receipts()
    for item in plan["items"]:
        if item.get("kind") != "package" or item.get("blocked"):
            continue
        removal = plan_package_uninstall(
            app, item["name"], installation=item.get("installation"))
        if removal.get("errors") or removal.get("blockers"):
            item["skipped"] = True
            print(f"Keep {item['path']}: "
                  + "; ".join(removal.get("errors") or removal.get("blockers")))
            continue
        apply_package_uninstall(app, removal)
        item["removed"] = True
    paths, mason, private = [], [], set()
    applications = None
    for item in plan["items"]:
        if item.get("kind") == "package":
            continue
        if item.get("blocked"):
            print(f"Keep {item['path']}: {item['blocked']}")
            continue
        if item["category"] == "recovery":
            continue  # Existing journal entries have already been handled by recovery.
        path = Path(item["path"])
        if (item["category"] in ("private", "mason")
                and context.deps.configured_policy(context.config, item.get("name")) == "private"
                and item.get("name") in context.required):
            print(f"Keep {path}: now required by the configured provider")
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
    chosen = list(select) if select else plan.get("default_selection", [])
    selected = (select_clean(plan, chosen) if chosen
                else dict(plan, items=[], selection=[], total=0))
    if dry_run:
        if not select:
            kept = {item["path"] for item in selected["items"]}
            selected["items"] = [
                item for item in plan["items"]
                if item["path"] in kept
                or (item["category"] == "application" and item.get("blocked"))]
        print_clean(selected)
        return selected
    return apply_clean(app, selected)


def print_clean(plan):
    total = 0
    for item in plan["items"]:
        state = "keep" if item.get("blocked") else "remove"
        total += 0 if item.get("blocked") else item["size"]
        print(f"{state:6} {clean_category_label(item):16} {item['path']} "
              f"({item['size']} bytes) - {item['description']}")
    for notice in plan.get("notices", []):
        print(notice)
    if plan.get("blocked"):
        print("Live components block private and Mason removal: " + plan["blocked"])
    print(f"Total removable: {total} bytes")


def _uninstall_blockers(app):
    running = activity(app)
    return [_activity_message(running)] if _active(running) else []


USER_CONFIG_NAMES = {
    "config.json", "settings.json", "local.lua",
    "menu-theme", "tab-icons", "file-tabs",
}
GENERATED_CONFIG_NAMES = {"settings.lock"}
PRIVATE_FTPLUGIN_NAME = re.compile(r"^[A-Za-z0-9_-]+\.lua$")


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


def _private_ftplugin_directories(app):
    config = app.CONFIG
    if not config.is_dir() or config.is_symlink():
        return None
    directories = []
    current = config
    for name in ("after", "ftplugin"):
        current = current / name
        try:
            info = current.lstat()
        except OSError:
            return None
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return None
        directories.append(current)
    return directories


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
    directories = None if keep_config else _private_ftplugin_directories(app)
    if directories:
        try:
            with _open_clean_directory(directories[1]) as directory:
                if directory is None:
                    return items
                parent = os.fstat(directory)
                if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid()):
                    return items
                for name in sorted(os.listdir(directory)):
                    if not PRIVATE_FTPLUGIN_NAME.match(name):
                        continue
                    try:
                        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    except OSError:
                        continue
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                        continue
                    items.append(_clean_item(
                        "config", directories[1] / name, "Private filetype configuration",
                        size=info.st_size,
                        identity={
                            "directory_device": parent.st_dev,
                            "directory_inode": parent.st_ino,
                            "directory_uid": parent.st_uid,
                            "device": info.st_dev,
                            "inode": info.st_ino,
                            "uid": info.st_uid,
                            "type": stat.S_IFMT(info.st_mode),
                        }))
        except OSError:
            pass
    return items


def _prune_private_ftplugin_directories(app):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        with _open_clean_directory(app.CONFIG) as config_fd:
            if config_fd is None:
                return
            try:
                after_fd = os.open("after", flags, dir_fd=config_fd)
            except OSError:
                return
            try:
                try:
                    ftplugin_fd = os.open("ftplugin", flags, dir_fd=after_fd)
                except OSError:
                    return
                try:
                    if (os.fstat(after_fd).st_uid != os.getuid()
                            or os.fstat(ftplugin_fd).st_uid != os.getuid()):
                        return
                    removed = []
                    for parent_fd, name in ((after_fd, "ftplugin"), (config_fd, "after")):
                        try:
                            os.rmdir(name, dir_fd=parent_fd)
                        except OSError:
                            break
                        removed.append(app.CONFIG / ("after" if name == "after" else "after/ftplugin"))
                    for path in removed:
                        print(f"Remove {path}")
                finally:
                    os.close(ftplugin_fd)
            finally:
                os.close(after_fd)
    except OSError:
        return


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
    deps = renorm_deps.Dependencies(app)
    current = app.manifest() if hasattr(app, "manifest") else {}
    deployment = renorm_deployment.inspect(app, current)
    if current and not deployment["registered"]:
        raise RuntimeError("Deployment points to a different application or artifact")
    if deployment["owner"] == "external":
        raise RuntimeError("The application is externally managed")
    if renorm_managed.pending(app):
        raise RuntimeError("Recover the interrupted application activation before uninstalling")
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
    removing_runtime = any(item["category"] == "runtime" for item in items)
    private = sorted(deps.private_tools()) if removing_runtime else []
    manual_mason = _unowned_uninstall_mason(deps) if removing_runtime else []
    blockers = _uninstall_blockers(app) if current or items else []
    if manual_mason:
        blockers.append(
            "Manual or unverified Mason packages would be removed with the runtime: "
            + ", ".join(manual_mason) + ". Remove them outside RenormTerm first")
    hooks = app.shell_hook_records(current) if hasattr(app, "shell_hook_records") else []
    hook_actions = (app.shell_hook_removal_plan(hooks)
                    if hasattr(app, "shell_hook_removal_plan") else [])
    return _json({
        "kind": "uninstall", "registered": bool(current),
        "keep_config": bool(keep_config), "items": items,
        "blockers": blockers, "private": private,
        "manual_mason": manual_mason, "shell_hooks": hooks,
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
    if plan.get("private"):
        print("Private releases removed with the runtime: "
              + ", ".join(plan["private"]))
    if plan.get("manual_mason"):
        print("Manual or unverified Mason packages block runtime removal: "
              + ", ".join(plan["manual_mason"])
              + " (remove them outside RenormTerm first)")
    if plan.get("blockers"):
        print("Uninstall blocked: " + "; ".join(plan["blockers"]))


def apply_uninstall(app, plan, dry_run=False):
    _check_uninstall_roots(app)
    deps = renorm_deps.Dependencies(app)
    if plan["blockers"]:
        raise RuntimeError("; ".join(plan["blockers"]))
    if renorm_managed.pending(app):
        raise RuntimeError("Recover the interrupted application activation before uninstalling")
    removing_runtime = any(item["category"] == "runtime" for item in plan["items"])

    def verify():
        messages = _uninstall_blockers(app)
        if removing_runtime:
            manual_mason = _unowned_uninstall_mason(deps)
            if manual_mason:
                messages.append("Manual or unverified Mason packages changed after review: "
                                + ", ".join(manual_mason))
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
    config_items = [item for item in plan["items"] if item["category"] == "config"]
    config_paths = [Path(item["path"]) for item in config_items]
    if config_paths:
        identities = {item["path"]: item["identity"] for item in config_items if item.get("identity")}
        _quarantine(app, config_paths, identities=identities)
    if not plan.get("keep_config"):
        _prune_private_ftplugin_directories(app)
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
