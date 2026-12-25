"""Shared installation planning, preparation and durable commit facilities.

The first-install planner resolves one complete plan from the explicit
configuration and observed Catalog facts.  Its execution side stages Private
packages in a transaction-owned runtime, captures records only after the
staged content matches the current specification, and commits runtime,
configuration, records and deployment files through one journal.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess as sp
import sys
import tempfile
import uuid

import renorm_config
import renorm_deployment
import renorm_deps
import renorm_managed
import renorm_private
import renorm_validation
import renorm_platform as host

JOURNAL = "install-transaction.json"
JOURNAL_VERSION = 1
ROOT_PREFIX = ".renorm-install-"
STATES = frozenset(("staging", "prepared", "installing", "committed", "rollback-failed"))

TYPE_LABELS = {
    "selected": "selected installation",
    "selected-core": "selected Core",
    "selected-preparation": "selected preparation tool",
    "preparation-only": "preparation-only tool",
    "direct-runtime-prerequisite": "direct runtime prerequisite",
    "indirect-runtime-prerequisite": "indirect runtime prerequisite",
    "prerequisite": "installation prerequisite",
    "reused-private": "reused healthy Private installation",
    "shared": "verified Shared installation",
    "upgrade-core": "upgrade-added Core installation",
    "recorded-maintenance": "recorded Private installation maintenance",
    "new-optional": "new Optional dependency",
    "removed-private": "removed Catalog Private installation",
    "removed-reference": "removed Catalog configuration reference",
}

ACTION_LABELS = {
    "install": "install",
    "repair": "repair",
    "refresh": "refresh recorded Private installation",
    "reuse": "reuse healthy Private installation",
    "verify-shared": "verify Shared installation",
    "remove": "remove removed Catalog Private installation",
    "remove-config": "drop removed Catalog references",
    "optional": "leave new Optional dependency uninstalled",
    "blocked": "blocked",
}


class InstallError(RuntimeError):
    """The first installation or its transaction could not be completed safely."""


def journal_path(app):
    return Path(app.STATE) / JOURNAL


def _lexists(path):
    return os.path.lexists(os.fspath(path))


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _private_dir(path):
    path = Path(path)
    if path.is_symlink():
        raise InstallError(f"Unsafe symlinked directory: {path}")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise InstallError(f"Unsafe installation directory: {path}")
    if info.st_mode & 0o077:
        try:
            os.chmod(path, 0o700)
        except OSError as error:
            raise InstallError(f"Could not secure installation directory {path}: {error}") from error


def _write_parent(parent):
    """Validate or create a write parent without changing existing directory modes."""
    parent = Path(parent)
    if not _lexists(parent):
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = parent.lstat()
    if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()):
        raise InstallError(f"Unsafe installation write directory: {parent}")


def _atomic_write(path, data, mode, *, temporary=None):
    path = Path(path)
    parent = path.parent
    _write_parent(parent)
    if path.is_symlink() or (_lexists(path) and not path.is_file()):
        raise InstallError(f"Unsafe installation file: {path}")
    if temporary is None:
        with tempfile.NamedTemporaryFile(dir=parent, prefix=f".{path.name}.renorm-install-",
                                         delete=False) as staged:
            temporary = Path(staged.name)
            try:
                staged.write(data)
                os.fchmod(staged.fileno(), mode)
                staged.flush()
                os.fsync(staged.fileno())
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
    else:
        temporary = Path(temporary)
        if temporary.parent != parent:
            raise InstallError(f"Unsafe installation temporary path: {temporary}")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(temporary, flags, mode)
        except OSError as error:
            raise InstallError(f"Could not stage installation file {path}: {error}") from error
        try:
            with os.fdopen(fd, "wb", closefd=True) as staged:
                staged.write(data)
                os.fchmod(staged.fileno(), mode)
                staged.flush()
                os.fsync(staged.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _read_regular(path, label):
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise InstallError(f"Unsafe {label}: {path}")
    return path.read_bytes(), stat.S_IMODE(info.st_mode)


def _file_state(path):
    value = _read_regular(path, "installation target")
    if value is None:
        return None
    data, mode = value
    return {"sha256": _sha256(data), "mode": mode}


# ---------------------------------------------------------------------------
# Structured planning
# ---------------------------------------------------------------------------


def _mason_pin(app, name):
    for filename in ("deps/mason.txt", "deps/mason-optional.txt"):
        try:
            lines = (Path(app.ROOT) / filename).read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            if "@" not in line or line.startswith("#"):
                continue
            key, version = line.split("@", 1)
            if key == name:
                return version
    return None


def _dependency_chains(catalog, goals):
    """Return shortest prerequisite chain from an explicitly selected goal."""
    chains = {name: [name] for name in sorted(goals)}
    pending = sorted(goals)
    while pending:
        parent = pending.pop(0)
        for child in (catalog.mason.get(parent) or {}).get("runtime", ()):
            if child in chains:
                continue
            chains[child] = chains[parent] + [child]
            pending.append(child)
    return chains


def _classify(name, goals, catalog, chains):
    if name in goals:
        if name in catalog.install:
            kind = "selected-preparation"
            reason = "Preparation tool included in the selected preset range"
        elif name in catalog.core:
            kind = "selected-core"
            reason = "Applicable Core dependency included in the selected range"
        else:
            kind = "selected"
            reason = "Explicitly selected installation range"
        return kind, reason, [name], False
    if name in chains:
        chain = chains[name]
        if len(chain) == 2:
            kind = "direct-runtime-prerequisite"
            reason = f"Runtime prerequisite required directly by {chain[-2]}"
        else:
            kind = "indirect-runtime-prerequisite"
            reason = "Transitive runtime prerequisite required by " + " -> ".join(chain)
        return kind, reason, chain, True
    if name in catalog.install:
        goal = sorted(goals)[0] if goals else "the installation target"
        return ("preparation-only", f"Preparation-only tool required to install {goal}",
                [goal, name], True)
    goal = sorted(goals)[0] if goals else "the installation target"
    return ("prerequisite", f"Required by {goal}", [goal, name], True)


def build_plan(app, config, *, goals, required=None, preset=None,
               operation="first-install", deps=None, catalog=None, archives=None,
               package_actions=None):
    """Resolve one complete installation plan without writing installation state.

    ``goals`` is the explicitly chosen range/target; ``required`` is the
    complete set of tools needed by that range.  Anything required beyond the
    explicitly chosen goals is disclosed as additional only when it is a new
    installation; healthy reuse and compatible Shared installations are listed
    separately and never counted as additional installations.
    """
    catalog = catalog or renorm_config.Catalog(app.ROOT)
    config = catalog.normalized(config)
    deps = deps or renorm_deps.Dependencies(app)
    platform = "darwin" if app.host.DARWIN else "linux"
    goals = set(goals)
    required = set(required or goals) | goals
    chains = _dependency_chains(catalog, goals)
    archives = Path(archives) if archives is not None else None
    items = []
    blockers = []
    with deps.observation():
        for name in sorted(required):
            provider = deps.configured_policy(config, name)
            decision = None
            kind, reason, chain, additional_candidate = _classify(
                name, goals, catalog, chains)
            item = {
                "name": name,
                "provider": provider,
                "backend": None,
                "source": None,
                "version": None,
                "target": None,
                "action": "blocked",
                "selected": name in goals,
                "additional": False,
                "type": kind,
                "type_label": TYPE_LABELS[kind],
                "reason": reason,
                "chain": chain,
                "error": "",
                "archive": None,
                "health": None,
                "health_reason": None,
            }
            if package_actions and name in package_actions:
                requested = package_actions[name]
                state = renorm_private.health(app, name)
                item.update(
                    provider="private", health=state["status"],
                    health_reason=state.get("reason"),
                    reason=("Explicit Private installation target"
                            if requested == "install"
                            else "Repair recorded broken Private installation"),
                )
                blocked_error = None
                if requested == "install":
                    if state["status"] == renorm_private.PENDING:
                        blocked_error = ("installation cannot be verified right now; "
                                         "recheck later")
                    elif state["status"] == renorm_private.BROKEN:
                        blocked_error = ("recorded Private installation is broken; "
                                         "use Repair instead of Install")
                    elif state["status"] == renorm_private.HEALTHY:
                        blocked_error = "the package is already installed; no Install is needed"
                    elif (state["status"] == renorm_private.RESIDUAL
                          and state.get("reason") == "unsafe-path"):
                        blocked_error = ("unsafe dedicated installation path: "
                                         + str(state.get("detail") or state.get("reason")))
                    backend = (renorm_private.BACKEND_RELEASE
                               if name in deps.releases else
                               renorm_private.BACKEND_MASON if name in deps.mason else None)
                    if backend is None and blocked_error is None:
                        blocked_error = "no supported Private installation backend is available"
                else:
                    if state["status"] != renorm_private.BROKEN:
                        if state["status"] == renorm_private.PENDING:
                            blocked_error = ("installation cannot be verified right now; "
                                             "recheck later")
                        elif state["status"] == renorm_private.HEALTHY:
                            blocked_error = "the package is healthy; no Repair is needed"
                        else:
                            blocked_error = "no recorded Private installation; use Install instead"
                    elif state.get("reason") == "unsafe-path":
                        blocked_error = ("unsafe dedicated installation path: "
                                         + str(state.get("detail") or state.get("reason")))
                    backend = state.get("backend")
                    supported = ((backend == renorm_private.BACKEND_RELEASE
                                  and name in deps.releases)
                                 or (backend == renorm_private.BACKEND_MASON
                                     and name in deps.mason))
                    if blocked_error is None and not supported:
                        blocked_error = "recorded Private installation backend is unavailable"
                if blocked_error is not None:
                    item["error"] = blocked_error
                    blockers.append(f"{name}: {blocked_error}")
                    items.append(item)
                    continue
                if backend == renorm_private.BACKEND_RELEASE:
                    release = deps.releases[name]
                    archive = None
                    source = release["url"]
                    if archives is not None:
                        candidate = archives / source.rsplit("/", 1)[-1]
                        if candidate.is_file() and not candidate.is_symlink():
                            archive = str(candidate)
                            source = str(candidate)
                    item.update(
                        action=requested, backend=backend, source=source,
                        archive=archive,
                        version=state.get("version") if requested == "repair" else
                                (release.get("version") or source.rsplit("/", 1)[-1]),
                        target=str(Path(app.RUNTIME_DATA) / "tools" / name
                                   / deps.release_entry(name)),
                    )
                else:
                    version = _mason_pin(app, name)
                    executable = deps.mason[name]["executable"]
                    item.update(
                        action=requested, backend=backend,
                        source=f"Mason package {name}" + (f"@{version}" if version else ""),
                        version=state.get("version") if requested == "repair" else version,
                        target=str(Path(app.RUNTIME_DATA) / "mason/bin" / executable),
                    )
                items.append(item)
                continue
            decision = deps.resolve(name, config, probe=True)
            if provider == "shared":
                if decision.get("status") == "compatible" and decision.get("target") is not None:
                    target = Path(decision["target"])
                    result = decision.get("result") or {}
                    item.update(
                        action="verify-shared", backend="Shared",
                        source=f"Shared installation {target}", target=str(target),
                        version=result.get("version"),
                        reason="Already available Shared installation; verify only and reuse",
                    )
                else:
                    item["error"] = str(decision.get("error") or "no compatible Shared installation")
                    blockers.append(f"{name}: {item['error']}")
                items.append(item)
                continue

            state = renorm_private.health(app, name)
            item["health"] = state["status"]
            item["health_reason"] = state.get("reason")
            if decision.get("status") == "compatible" and decision.get("target") is not None:
                if state["status"] == renorm_private.HEALTHY:
                    item.update(
                        action="reuse", backend=state.get("backend"),
                        source=f"Healthy Private {state.get('backend')} installation "
                               f"at {state.get('location')}",
                        target=str(decision["target"]), version=state.get("version"),
                        type="reused-private",
                        type_label=TYPE_LABELS["reused-private"],
                        reason="Already healthy Private installation; verify only and reuse",
                    )
                else:
                    item.update(
                        action="blocked", backend=state.get("backend"),
                        source=state.get("location"),
                        version=state.get("version"),
                        error=(f"recorded Private installation is {state['status']} "
                               f"({state.get('reason')}): {state.get('detail')}"),
                    )
                    blockers.append(
                        f"{name}: recorded Private installation requires explicit "
                        f"Repair or Uninstall before installation ({state.get('reason')})")
                items.append(item)
                continue

            if state["status"] == renorm_private.PENDING:
                item["error"] = str(state.get("detail") or "installation cannot be verified")
                blockers.append(f"{name}: installation cannot be verified right now: "
                                + item["error"])
                items.append(item)
                continue
            if state["status"] == renorm_private.BROKEN:
                item["error"] = (f"recorded Private installation is broken "
                                 f"({state.get('reason')}): {state.get('detail')}")
                blockers.append(f"{name}: recorded Private installation is broken; use Repair "
                                "or Uninstall instead of overwriting it")
                items.append(item)
                continue
            if state["status"] == renorm_private.RESIDUAL and state.get("reason") == "unsafe-path":
                item["error"] = str(state.get("detail") or "unsafe dedicated installation path")
                blockers.append(f"{name}: unsafe dedicated installation path: {item['error']}")
                items.append(item)
                continue

            release = deps.releases.get(name)
            if release is not None:
                archive = None
                source = release["url"]
                if archives is not None:
                    candidate = archives / source.rsplit("/", 1)[-1]
                    if candidate.is_file() and not candidate.is_symlink():
                        archive = str(candidate)
                        source = str(candidate)
                item.update(
                    action="install", backend=renorm_private.BACKEND_RELEASE,
                    source=source, archive=archive,
                    version=release.get("version") or release["url"].rsplit("/", 1)[-1],
                    target=str(Path(app.RUNTIME_DATA) / "tools" / name
                               / deps.release_entry(name)),
                )
            elif name in deps.mason:
                version = _mason_pin(app, name)
                executable = deps.mason[name]["executable"]
                item.update(
                    action="install", backend=renorm_private.BACKEND_MASON,
                    source=f"Mason package {name}" + (f"@{version}" if version else ""),
                    version=version,
                    target=str(Path(app.RUNTIME_DATA) / "mason/bin" / executable),
                )
            else:
                item["error"] = "no supported Private installation backend is available"
                blockers.append(f"{name}: {item['error']}")
                items.append(item)
                continue
            if additional_candidate:
                item["additional"] = True
            items.append(item)

    available = {
        "installations": [item for item in items
                          if item["action"] in ("install", "repair")],
        "additional": [item for item in items
                       if item["action"] == "install" and item["additional"]],
        "reuse": [item for item in items if item["action"] in ("reuse", "verify-shared")],
        "blocked": [item for item in items if item["action"] == "blocked"],
    }
    return {
        "kind": operation,
        "preset": preset,
        "platform": platform,
        "config": config,
        "scope": sorted(goals),
        "required": sorted(required),
        "core": sorted(set(catalog.core) & set(renorm_deps.platform_tools(set(catalog.core)))),
        "items": items,
        **available,
        "blockers": blockers,
        "errors": [],
        "package_actions": dict(sorted((package_actions or {}).items())),
    }


def plan_first_install(app, options, *, deps=None, catalog=None):
    """Build the complete first-install plan from explicit settings and facts."""
    catalog = catalog or renorm_config.Catalog(app.ROOT)
    if renorm_config.legacy_evidence(app):
        raise RuntimeError(renorm_config.legacy_error())
    if renorm_config.load(app, catalog) is not None:
        raise InstallError("First-install planning requires an installation with no configuration")
    if getattr(options, "update", False):
        raise InstallError("Application update is not a first installation")
    if getattr(options, "local", False):
        raise InstallError("First installation must prepare its runtime; --local is not supported")
    config = renorm_config.from_options(app, options)
    deps = deps or renorm_deps.Dependencies(app)
    platform = "darwin" if app.host.DARWIN else "linux"
    preset = getattr(options, "preset", None) or "minimal"
    if preset not in catalog.presets:
        raise RuntimeError(f"Unknown installation preset: {preset}")
    scope = set(catalog.preset_tools(preset, platform))
    applicable_core = set(catalog.core) & set(
        renorm_deps.platform_tools(set(catalog.core)))
    scope |= applicable_core
    scope &= set(renorm_deps.platform_tools(set(catalog.tool_names())))
    required = set(scope) | set(catalog.runtime_closure(scope))
    return build_plan(
        app, config, goals=scope, required=required, preset=preset,
        operation="first-install", deps=deps, catalog=catalog,
        archives=getattr(options, "archives", None),
    )


def plan_fingerprint(plan):
    """Stable digest of reviewed package-operation plan contents."""
    return _sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode())


def _activity_blocker(app, action):
    import renorm_maintenance
    running = renorm_maintenance.activity(app)
    if renorm_maintenance._active(running):
        return ("Close running RenormTerm work before " + action + ": "
                + renorm_maintenance._activity_message(running))
    return None


def _records_digest(app):
    data = renorm_private.snapshot(app)
    return None if data is None else _sha256(data)


def _config_digest(app):
    data = renorm_config.snapshot(app)
    return None if data is None else _sha256(data)


def plan_package_operation(app, kind, names, *, archives=None, deps=None, catalog=None):
    """Plan Install or Repair for existing Private installation targets."""
    if kind not in ("install", "repair"):
        raise InstallError(f"Unknown package operation: {kind}")
    catalog = catalog or renorm_config.Catalog(app.ROOT)
    config = renorm_config.load(app, catalog)
    if config is None:
        raise RuntimeError("No existing RenormTerm configuration; use first installation instead")
    names = sorted(set(names or ()))
    if not names:
        raise RuntimeError("Select at least one package")
    known = set(catalog.tool_names())
    unknown = set(names) - known
    if unknown:
        raise RuntimeError("Unknown packages: " + ", ".join(sorted(unknown)))
    deps = deps or renorm_deps.Dependencies(app)
    goals = set(names)
    required = goals | set(catalog.runtime_closure(goals))
    plan = build_plan(
        app, config, goals=goals, required=required, operation=kind,
        deps=deps, catalog=catalog, archives=archives,
        package_actions={name: kind for name in names})
    blocker = _activity_blocker(
        app, "changing packages" if kind == "repair" else "installing packages")
    if blocker and blocker not in plan["blockers"]:
        plan["blockers"].append(blocker)
    plan["archives"] = str(Path(archives)) if archives is not None else None
    plan["records_digest"] = _records_digest(app)
    return plan


def _availability_results(deps, config, catalog, platform, names, excluded=None):
    results = {}
    def exclude(tool, path):
        if excluded is None:
            return False
        target = Path(excluded)
        try:
            resolved = Path(path).resolve(strict=False)
            root = target.resolve(strict=False)
            return resolved == root or resolved.is_relative_to(root)
        except (OSError, RuntimeError):
            return False
    for name in sorted(names):
        try:
            decision = deps.resolve(name, config, probe=True,
                                    exclude=exclude if excluded is not None else None)
            target = decision.get("target")
            ok = decision.get("status") == "compatible" and target is not None
            results[name] = {
                "ok": bool(ok), "error": decision.get("error") or "",
                "provider": (decision.get("result") or {}).get("provider") or None,
                "version": (decision.get("result") or {}).get("version"),
            }
        except (OSError, RuntimeError, sp.SubprocessError) as error:
            results[name] = {"ok": False, "error": str(error), "provider": None,
                             "version": None}
    for name in sorted(catalog.mason):
        if name not in results or not results[name]["ok"]:
            continue
        missing = [runtime for runtime in catalog.mason[name].get("runtime", ())
                   if runtime in results and not results[runtime]["ok"]]
        if missing:
            results[name] = {
                "ok": False,
                "error": "Mason runtime prerequisite is unavailable: " + ", ".join(missing),
                "provider": results[name].get("provider"),
                "version": results[name].get("version"),
            }
    return results


def _dedicated_path(root, name, backend):
    """Validate the dedicated directory boundary without following symlinks."""
    root = Path(root)
    if root.is_symlink() or (_lexists(root) and not root.is_dir()):
        raise InstallError(f"Unsafe Private runtime root: {root}")
    relative = (("tools", name) if backend == renorm_private.BACKEND_RELEASE
                else ("mason", "packages", name))
    current = root
    for part in relative:
        current = current / part
        if _lexists(current):
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise InstallError(f"Unsafe symlink in dedicated installation path: {current}")
            if not stat.S_ISDIR(info.st_mode):
                raise InstallError(f"Unsafe non-directory in dedicated installation path: {current}")
        else:
            break
    return root.joinpath(*relative)


def _path_inside(path, root):
    try:
        left = Path(path).resolve(strict=False)
        right = Path(root).resolve(strict=False)
        return left == right or left.is_relative_to(right)
    except (OSError, RuntimeError):
        return False


def plan_package_uninstall(app, name, config=None, installation=None):
    """Plan removing one complete Private dedicated installation only."""
    if not isinstance(name, str) or not name:
        raise RuntimeError("Select a package to remove")
    catalog = renorm_config.Catalog(app.ROOT)
    if config is None:
        config = renorm_config.load(app, catalog)
    if config is None:
        raise RuntimeError("No existing RenormTerm configuration; nothing to uninstall")
    config = catalog.normalized(config)
    deps = renorm_deps.Dependencies(app)
    record = renorm_private.record(app, name)
    if installation is not None:
        source = installation.get("source") if isinstance(installation, dict) else None
        if source not in (None, "private"):
            raise RuntimeError(f"{name} is provided outside RenormTerm and cannot be removed")
    backend = (record or {}).get("backend")
    if backend is None:
        if name in deps.releases:
            backend = renorm_private.BACKEND_RELEASE
        elif name in deps.mason:
            backend = renorm_private.BACKEND_MASON
    state = renorm_private.health(app, name)
    blockers, errors, notes, warnings = [], [], [], []
    target = None
    path_error = None
    if backend is not None:
        try:
            target = _dedicated_path(app.RUNTIME_DATA, name, backend)
            if record is not None and Path(record["location"]) != target:
                path_error = f"recorded location is outside the dedicated Private directory: {record['location']}"
        except (InstallError, OSError, RuntimeError) as error:
            path_error = str(error)
    if backend is None:
        errors.append(f"{name}: no Private installation backend is available; Shared software "
                      "is managed externally")
    elif state["status"] == renorm_private.PENDING:
        blockers.append(f"{name}: installation cannot be verified right now; recheck later: "
                        + str(state.get("detail") or state.get("reason")))
    elif path_error is not None or state.get("reason") == "unsafe-path":
        blockers.append(f"{name}: unsafe dedicated installation path: "
                        + (path_error or str(state.get("detail") or state.get("reason"))))
    elif state["status"] == renorm_private.NOT_INSTALLED and record is None:
        errors.append(f"{name}: no Private installation or dedicated directory exists")
    action = ("remove-installation"
              if not errors and not blockers and state["status"] != renorm_private.RESIDUAL
              else "remove-residual" if not errors and not blockers else "blocked")
    activity_blocker = _activity_blocker(app, "removing packages")
    if activity_blocker:
        blockers.append(activity_blocker)
    platform = "darwin" if app.host.DARWIN else "linux"
    tool_names = sorted(set(renorm_deps.platform_tools(set(catalog.tool_names()))))
    impact = {"features": [], "components": [], "core": None}
    if target is not None and backend is not None and not errors and not path_error:
        before_results = _availability_results(deps, config, catalog, platform, tool_names)
        after_results = _availability_results(
            deps, config, catalog, platform, tool_names, excluded=target)
        before_features, before_components, _ = renorm_validation.feature_status(
            catalog, config, before_results, platform)
        after_features, after_components, _ = renorm_validation.feature_status(
            catalog, config, after_results, platform)
        links = catalog.links(platform, config)
        for feature in sorted(links["features"].get(name, []), key=lambda item: item["id"]):
            identifier = feature["id"]
            if (config.get("features") or {}).get(identifier) is not True:
                continue
            before = bool(before_features.get(identifier))
            after = bool(after_features.get(identifier))
            impact["features"].append({
                "id": identifier, "name": feature["name"],
                "available_before": before, "available": after,
            })
            if before and not after:
                warnings.append({
                    "severity": "warning", "code": "feature-unavailable",
                    "message": (f"Feature {feature['name']} will become unavailable after "
                                f"removing {name}."),
                })
        for component in sorted(links["components"].get(name, []),
                                key=lambda item: (item["language"], item["role"])):
            language = config.get("languages", {}).get(component["language"], {})
            if language.get(component["role"]) is not True:
                continue
            before = bool((before_components.get(component["language"]) or {}).get(component["role"]))
            after = bool((after_components.get(component["language"]) or {}).get(component["role"]))
            impact["components"].append({
                "language": component["language"], "role": component["role"],
                "label": component["label"],
                "available_before": before, "available": after,
            })
            if before and not after:
                warnings.append({
                    "severity": "warning", "code": "component-unavailable",
                    "message": (f"Component {component['label']} will become unavailable "
                                f"after removing {name}."),
                })
        if name in catalog.core:
            provider = config["dependencies"]["providers"][name]
            before_usable = bool(before_results[name]["ok"])
            after_usable = bool(after_results[name]["ok"])
            impact["core"] = {"name": name, "provider": provider,
                              "available_before": before_usable,
                              "available": after_usable}
            if after_usable:
                notes.append(f"{name}: the configured {provider} Provider remains available "
                             "for this Core dependency after removal.")
            elif not before_usable:
                warnings.append({
                    "severity": "warning", "code": "core-already-unavailable",
                    "message": (f"{name}: new workspaces cannot start with the configured "
                                f"{provider} Provider; it was already unavailable before this "
                                "removal. Removing this Private installation does not change "
                                "that, and RenormTerm does not automatically switch to the "
                                "other Provider."),
                })
            else:
                warnings.append({
                    "severity": "error", "code": "core-breaks-selected",
                    "message": (f"{name}: removing this Private installation makes the "
                                f"configured {provider} Provider unavailable for this Core "
                                "dependency. New workspaces may fail to start, and RenormTerm "
                                "will not automatically switch to the other Provider even if "
                                "it is usable. Confirm explicitly to continue."),
                })
    plan = {
        "kind": "package-uninstall",
        "operation": "uninstall",
        "name": name,
        "label": str((record or {}).get("dependency") or name),
        "backend": backend,
        "state": {"status": state["status"], "reason": state.get("reason"),
                  "detail": state.get("detail")},
        "record": None if record is None else {
            "backend": record.get("backend"), "location": record.get("location"),
            "version": record.get("version"), "pin": record.get("pin"),
        },
        "action": action,
        "target": None if target is None else str(target),
        "remove": [] if action == "blocked" or target is None else [{
            "name": name, "kind": "private", "backend": backend,
            "path": str(target), "complete_directory": True,
        }],
        "items": [{
            "name": name, "action": action, "backend": backend,
            "status": state["status"], "reason": state.get("reason"),
            "target": None if target is None else str(target),
            "version": (record or {}).get("version") or state.get("version"),
        }],
        "impact": impact,
        "warnings": warnings,
        "notes": notes,
        "blockers": blockers,
        "errors": errors,
        "config": config,
        "records_digest": _records_digest(app),
        "activity": None,
    }
    return plan


def package_plan_title(plan):
    if plan.get("kind") == "install":
        return "Installation plan: install " + ", ".join(plan["scope"])
    if plan.get("kind") == "repair":
        return "Installation plan: repair " + ", ".join(plan["scope"])
    if plan.get("kind") == "package-uninstall":
        return "Uninstall Private installation: " + str(plan.get("name"))
    if plan.get("kind") == "upgrade":
        current = plan.get("current") or {}
        target = plan.get("target") or {}
        return (f"Application upgrade plan: {current.get('version')} "
                f"({str(current.get('artifact_id') or '')[:12]}) -> "
                f"{target.get('version')} ({str(target.get('artifact_id') or '')[:12]})")
    return f"Installation plan (preset: {plan.get('preset') or 'existing scope'})"


def plan_presentation(plan):
    """Return one structured presentation shared by every plan consumer."""
    def entry(item):
        return {
            "name": item["name"],
            "category": "additional" if item["additional"] else "selected",
            "action": item["action"],
            "action_label": ACTION_LABELS[item["action"]],
            "provider": item["provider"],
            "backend": item["backend"],
            "source": item["source"],
            "version": item["version"],
            "target": item["target"],
            "type": item["type"],
            "type_label": item["type_label"],
            "reason": item["reason"],
            "chain": list(item["chain"]),
            "error": item["error"],
        }

    if plan.get("kind") == "upgrade":
        selected = [entry(item) for item in plan["items"]
                    if item["action"] in ("reuse", "verify-shared")]
        additional = [entry(item) for item in plan["additional"]]
        removed = [entry(item) for item in plan["items"]
                   if item["action"] in ("remove", "remove-config")]
        optional = [entry(item) for item in plan["items"]
                    if item["action"] == "optional"]
        blocked = [entry(item) for item in plan["blocked"]]
        return {
            "title": package_plan_title(plan),
            "sections": [
                {"id": "selected", "heading": "Maintained installations and reuse",
                 "items": selected},
                {"id": "additional", "heading": "Additional Installations",
                 "items": additional},
                {"id": "removed", "heading": "Removed Catalog dependencies",
                 "items": removed},
                {"id": "optional", "heading": "New Optional dependencies (not installed)",
                 "items": optional},
                {"id": "blocked", "heading": "Blocked", "items": blocked},
            ],
        }
    selected = [entry(item) for item in plan["items"]
                if not item["additional"] and item["action"] != "blocked"]
    additional = [entry(item) for item in plan["additional"]]
    blocked = [entry(item) for item in plan["blocked"]]
    if plan.get("kind") == "first-install":
        title = package_plan_title(plan)
        selected_heading = "Selected scope and complete plan"
    else:
        title = package_plan_title(plan)
        selected_heading = ("Selected Private targets and complete plan"
                            if plan.get("kind") in ("install", "repair") else
                            "Selected scope and complete plan")
    return {
        "title": title,
        "sections": [
            {"id": "selected", "heading": selected_heading, "items": selected},
            {"id": "additional", "heading": "Additional Installations", "items": additional},
            {"id": "blocked", "heading": "Blocked", "items": blocked},
        ],
    }


def plan_review_lines(plan):
    """Return styled presentation lines shared by CLI and Manager."""
    if plan.get("kind") == "package-uninstall":
        lines = [("title", package_plan_title(plan))]
        lines.append(("section", "Package:"))
        record = plan.get("record")
        if record:
            lines.append(("body", "  " + " | ".join(str(value) for value in (
                plan["name"], record.get("backend"), record.get("version"),
                plan["state"]["status"]) if value)))
            lines.append(("body", "  Location: " + str(record.get("location"))))
        else:
            lines.append(("body", "  " + " | ".join(str(value) for value in (
                plan["name"], plan.get("backend"), plan["state"]["status"]) if value)))
            if plan.get("backend"):
                lines.append(("hint", "  No installation record; target is directory-owned residue."))
        if plan.get("target"):
            lines.append(("section", "Remove:"))
            lines.append(("body", "  " + str(plan["target"])))
            lines.append(("body", "  Entire dedicated installation directory, its content, "
                                 "record and package entry are removed together."))
            lines.append(("hint", "  Other installations, Provider and Feature settings are "
                                 "unchanged."))
        impact = plan.get("impact") or {}
        if impact.get("features") or impact.get("components"):
            lines.append(("section", "Availability After Removal:"))
            for item in impact.get("features") or []:
                if item.get("available"):
                    lines.append(("hint", f"Feature {item['name']} remains available"))
                elif item.get("available_before"):
                    lines.append(("warning", f"Feature {item['name']} becomes unavailable after removal"))
                else:
                    lines.append(("hint", f"Feature {item['name']} was already unavailable"))
            for item in impact.get("components") or []:
                if item.get("available"):
                    lines.append(("hint", f"Component {item['label']} remains available"))
                elif item.get("available_before"):
                    lines.append(("warning", f"Component {item['label']} becomes unavailable after removal"))
                else:
                    lines.append(("hint", f"Component {item['label']} was already unavailable"))
        if plan.get("warnings"):
            lines.append(("section", "Warnings:"))
            for warning in plan["warnings"]:
                role = "error" if warning.get("severity") == "error" else "warning"
                lines.append((role, "  " + warning["message"]))
        if plan.get("notes"):
            lines.append(("section", "Notes:"))
            for note in plan["notes"]:
                lines.append(("hint", "  " + note))
        if plan.get("blockers"):
            lines.append(("section", "Blocked:"))
            for blocker in plan["blockers"]:
                lines.append(("warning", "  " + blocker))
        if plan.get("errors"):
            lines.append(("section", "Cannot apply:"))
            for error in plan["errors"]:
                lines.append(("error", "  " + error))
        return lines
    presentation = plan_presentation(plan)
    lines = [("title", presentation["title"])]
    for section in presentation["sections"]:
        heading_role = "warning" if section["id"] == "additional" else (
            "error" if section["id"] == "blocked" else "section")
        lines.append((heading_role, section["heading"] + ":"))
        if not section["items"]:
            lines.append(("hint", "  None"))
            continue
        for item in section["items"]:
            identity = item["name"]
            if item["version"]:
                identity += f"@{item['version']}"
            role = "error" if section["id"] == "blocked" else (
                "hint" if item["action"] in ("reuse", "verify-shared") else "body")
            lines.append((role,
                          f"  {identity}: {item['action_label']} | type={item['type_label']} | "
                          f"provider={item['provider']} | source={item['source'] or 'unavailable'} | "
                          f"target={item['target'] or 'unavailable'}"))
            if section["id"] == "additional":
                lines.append(("hint", f"    reason: {item['reason']}"))
                lines.append(("hint", f"    chain: {' -> '.join(item['chain'])}"))
            elif section["id"] in ("removed", "optional"):
                lines.append(("hint", f"    reason: {item['reason']}"))
            elif section["id"] == "blocked":
                lines.append(("error", f"    error: {item['error']}"))
    shown = {f"{item['name']}: {item['error']}" for item in plan.get("blocked", [])}
    extra = [blocker for blocker in plan.get("blockers", []) if blocker not in shown]
    if extra:
        lines.append(("warning", "Blocked:"))
        for blocker in extra:
            lines.append(("warning", "  " + blocker))
    return lines


def format_plan(plan):
    """Render the shared structured plan for the CLI."""
    return "\n".join(text for _role, text in plan_review_lines(plan))


# ---------------------------------------------------------------------------
# Durable installation transaction
# ---------------------------------------------------------------------------


def _directory_identity(path):
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()):
        raise InstallError(f"Unsafe installation directory identity: {path}")
    return [info.st_dev, info.st_ino]


def _identity_pair(value, label):
    if value is None:
        return None
    if (not isinstance(value, list) or len(value) != 2
            or any(type(part) is not int for part in value)):
        raise InstallError(f"Invalid {label} directory identity in installation journal")
    return value


def _journal_root(app, txid):
    if not isinstance(txid, str) or not re.fullmatch(r"[0-9a-f]{32}", txid):
        raise InstallError("Invalid installation transaction id")
    data = Path(app.DATA)
    if data.is_symlink():
        raise InstallError(f"Unsafe data directory: {data}")
    return data / f"{ROOT_PREFIX}{txid}"


def _validate_journal(app, data):
    fields = {"version", "txid", "state", "root", "runtime", "files", "links"}
    if not isinstance(data, dict) or set(data) != fields:
        raise InstallError("Installation journal has an invalid shape; evidence preserved")
    if data["version"] != JOURNAL_VERSION:
        raise InstallError("Unsupported installation journal version; evidence preserved")
    txid = data["txid"]
    root = _journal_root(app, txid)
    if data["root"] != str(root):
        raise InstallError("Installation journal root does not match its identity")
    if data["state"] not in STATES:
        raise InstallError("Installation journal has an invalid state")
    runtime = data["runtime"]
    if not isinstance(runtime, dict) or set(runtime) != {"target", "staged", "previous", "old", "new"}:
        raise InstallError("Installation journal has invalid runtime evidence")
    if runtime["target"] != str(Path(app.RUNTIME_DATA)):
        raise InstallError("Installation journal runtime target changed")
    if runtime["staged"] != str(root / "runtime") or runtime["previous"] != str(root / "previous"):
        raise InstallError("Installation journal runtime paths are unsafe")
    runtime["old"] = _identity_pair(runtime["old"], "old runtime")
    runtime["new"] = _identity_pair(runtime["new"], "new runtime")
    files = data["files"]
    if not isinstance(files, list):
        raise InstallError("Installation journal files are invalid")
    seen = set()
    for index, entry in enumerate(files):
        if (not isinstance(entry, dict)
                or set(entry) != {"path", "backup", "before", "after"}):
            raise InstallError("Installation journal file entry is malformed")
        path = Path(str(entry["path"]))
        if not path.is_absolute() or str(path) in seen:
            raise InstallError("Installation journal file path is unsafe or duplicated")
        seen.add(str(path))
        backup = entry["backup"]
        if backup is not None:
            backup = Path(str(backup))
            if (backup.is_absolute() or ".." in backup.parts
                    or backup.parts[:1] != ("backups",)):
                raise InstallError("Installation journal backup path is unsafe")
            backup = root / backup
            if backup != root / "backups" / str(index):
                raise InstallError("Installation journal backup identity is invalid")
            if _lexists(backup):
                value = _read_regular(backup, "installation backup")
                if value is None:
                    raise InstallError("Installation journal backup is missing")
        for label in ("before", "after"):
            state = entry[label]
            if state is None:
                continue
            if (not isinstance(state, dict) or set(state) != {"sha256", "mode"}
                    or not isinstance(state["sha256"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", state["sha256"])
                    or type(state["mode"]) is not int or not 0 <= state["mode"] <= 0o777):
                raise InstallError(f"Installation journal {label} evidence is invalid")
        if entry["before"] is not None and entry["backup"] is None:
            raise InstallError("Installation journal is missing a required backup")
        if entry["before"] is None and entry["backup"] is not None:
            raise InstallError("Installation journal has an unexpected backup")
        if entry["after"] is None:
            raise InstallError("Installation journal file has no target state")
    links = data["links"]
    if not isinstance(links, list):
        raise InstallError("Installation journal links are invalid")
    seen = set()
    for entry in links:
        if (not isinstance(entry, dict) or set(entry) != {"path", "before", "after"}):
            raise InstallError("Installation journal link entry is malformed")
        path = Path(str(entry["path"]))
        if not path.is_absolute() or str(path) in seen:
            raise InstallError("Installation journal link path is unsafe or duplicated")
        seen.add(str(path))
        if (entry["after"] is None or not isinstance(entry["after"], str)
                or (entry["before"] is not None and not isinstance(entry["before"], str))):
            raise InstallError("Installation journal link states are invalid")
    return data


def _read_journal(app):
    path = journal_path(app)
    if path.is_symlink():
        raise InstallError(f"Unsafe installation journal path: {path}")
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise InstallError(
            f"Installation journal is unreadable; evidence preserved at {path}: {error}") from error
    return _validate_journal(app, data)


def _write_journal(app, journal):
    path = journal_path(app)
    if path.is_symlink():
        raise InstallError(f"Unsafe installation journal path: {path}")
    data = (json.dumps(journal, indent=2, sort_keys=True) + "\n").encode()
    _atomic_write(path, data, 0o600)


def transaction_pending(app):
    path = journal_path(app)
    return _lexists(path)


def transaction_evidence(app):
    path = journal_path(app)
    if not _lexists(path):
        return None
    evidence = {"journal": str(path), "state": None, "root": None, "error": None}
    try:
        data = _read_journal(app)
        evidence.update(state=data["state"], root=data["root"])
    except (InstallError, OSError) as error:
        evidence["error"] = str(error)
    return evidence


def _remove_root(app, journal):
    root = Path(journal["root"])
    if not _lexists(root):
        return
    info = root.lstat()
    if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid() or root != _journal_root(app, journal["txid"])):
        raise InstallError(f"Unsafe installation evidence directory: {root}")
    shutil.rmtree(root)


def _unlink_journal(app):
    path = journal_path(app)
    if path.is_symlink():
        raise InstallError(f"Unsafe installation journal path: {path}")
    try:
        path.unlink()
    except FileNotFoundError:
        return
    except OSError as error:
        raise InstallError(f"Could not clear installation journal {path}: {error}") from error


def _runtime_paths(app, journal):
    runtime = journal["runtime"]
    return Path(runtime["target"]), Path(runtime["staged"]), Path(runtime["previous"])


def _restore_runtime(app, journal):
    target, staged, previous = _runtime_paths(app, journal)
    runtime = journal["runtime"]
    old, new = runtime["old"], runtime["new"]
    current = _directory_identity(target) if _lexists(target) else None
    staged_id = _directory_identity(staged) if _lexists(staged) else None
    previous_id = _directory_identity(previous) if _lexists(previous) else None
    if new is None:
        if current != old or previous_id is not None:
            raise InstallError("Runtime changed outside the installation transaction")
        return
    if current == new:
        if staged_id is not None:
            raise InstallError("Both staged and installed runtime copies exist")
        target.rename(staged)
        staged_id, current = new, None
    if current is None:
        if old is None:
            if new is not None and staged_id != new and staged_id is not None:
                raise InstallError("Staged runtime identity is unverifiable")
        elif previous_id == old:
            previous.rename(target)
            previous_id, current = None, old
        else:
            raise InstallError("Previous runtime cannot be verified for restoration")
    elif current != old:
        raise InstallError("Installed runtime is neither the original nor staged runtime")
    if previous_id is not None or _lexists(previous):
        raise InstallError("Unexpected runtime backup remains during restoration")


def _restore_files(journal, txid):
    root = Path(journal["root"])
    for entry in reversed(journal["files"]):
        path = Path(entry["path"])
        temporary = path.parent / f".{path.name}.renorm-install-{txid}"
        if _lexists(temporary):
            info = temporary.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid():
                temporary.unlink()
            else:
                raise InstallError(f"Unsafe installation temporary file: {temporary}")
        current = _file_state(path)
        before, after = entry["before"], entry["after"]
        if before is None:
            if current is None:
                continue
            if current != after:
                raise InstallError(f"Installation file changed outside the transaction: {path}")
            path.unlink()
            continue
        if current == before:
            continue
        if current != after:
            raise InstallError(f"Installation file cannot be restored safely: {path}")
        backup = root / entry["backup"]
        value = _read_regular(backup, "installation backup")
        if value is None:
            raise InstallError(f"Installation backup is missing: {backup}")
        data, _mode = value
        if _sha256(data) != before["sha256"]:
            raise InstallError(f"Installation backup content is invalid: {backup}")
        _atomic_write(path, data, before["mode"], temporary=temporary)


def _restore_links(app, journal):
    for entry in reversed(journal["links"]):
        path = Path(entry["path"])
        try:
            current = renorm_managed.link_value(path)
        except (OSError, RuntimeError) as error:
            raise InstallError(f"Unsafe deployment link during restoration: {path}: {error}") from error
        before, after = entry["before"], entry["after"]
        if before is None:
            if current is None:
                continue
            if current != after:
                raise InstallError(f"Deployment link changed outside the transaction: {path}")
            app.replace_deployment_link(path, None)
            continue
        if current == before:
            continue
        if current != after:
            raise InstallError(f"Deployment link cannot be restored safely: {path}")
        app.replace_deployment_link(path, before)


def _restore_targets(app, journal):
    _restore_runtime(app, journal)
    _restore_files(journal, journal["txid"])
    _restore_links(app, journal)


def _cleanup(app, journal):
    _remove_root(app, journal)
    _unlink_journal(app)


def recover(app):
    """Recover or preserve an unfinished installation transaction under the lock."""
    if not transaction_pending(app):
        return
    journal = _read_journal(app)
    state = journal["state"]
    if state in ("staging", "prepared", "committed"):
        try:
            _cleanup(app, journal)
        except OSError as error:
            raise InstallError(
                f"Could not settle {state} installation evidence at {journal['root']}: {error}"
            ) from error
        return
    try:
        _restore_targets(app, journal)
        _cleanup(app, journal)
    except (OSError, InstallError, RuntimeError) as error:
        journal["state"] = "rollback-failed"
        try:
            _write_journal(app, journal)
        except (OSError, InstallError):
            pass
        raise InstallError(
            "Cannot prove or complete restoration of the interrupted installation; "
            f"journal and backups were preserved at {journal_path(app)} and {journal['root']}: "
            f"{error}") from error


def _current_file_regular(path):
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid():
        raise InstallError(f"Installation target changed type or ownership: {path}")
    data = path.read_bytes()
    return {"sha256": _sha256(data), "mode": stat.S_IMODE(info.st_mode)}


def _prepare_file_entries(app, root, specs):
    entries, payloads = [], {}
    seen = set()
    backups = root / "backups"
    for index, (path, data, mode) in enumerate(specs):
        path = Path(path)
        if not path.is_absolute() or str(path) in seen:
            raise InstallError(f"Installation file target is unsafe or duplicated: {path}")
        seen.add(str(path))
        before = _file_state(path)
        if _lexists(path):
            raw, _previous_mode = _read_regular(path, "installation target")
            if raw is None:
                raise InstallError(f"Installation target is missing: {path}")
        else:
            raw = None
        backup = None
        if before is not None:
            backup = f"backups/{index}"
            _private_dir(backups)
            _atomic_write(root / backup, raw, 0o600)
        after = {"sha256": _sha256(data), "mode": mode}
        entries.append({"path": str(path), "backup": backup,
                        "before": before, "after": after})
        payloads[str(path)] = data
    return entries, payloads


def _prepare_links(app, targets, current):
    links = []
    known = (current or {}).get("links", {})
    seen = set()
    for path, target in targets.items():
        path = Path(path)
        if not path.is_absolute() or str(path) in seen:
            raise InstallError(f"Unsafe deployment link target: {path}")
        seen.add(str(path))
        if (_lexists(path) or path.is_symlink()) and not app.owned_link(path, known):
            raise InstallError(f"Conflicting unowned path: {path}")
        before = str(path.readlink()) if path.is_symlink() else None
        if (_lexists(path) or path.is_symlink()) and before is None:
            raise InstallError(f"Conflicting non-link deployment path: {path}")
        after = str(target)
        if before != after:
            links.append({"path": str(path), "before": before, "after": after})
    return links


def _begin(app):
    if Path(app.STATE).is_symlink() or Path(app.DATA).is_symlink():
        raise InstallError("Unsafe RenormTerm state or data directory")
    if transaction_pending(app):
        raise InstallError(
            "An unfinished installation transaction is present; recover it from a maintenance "
            f"command before starting another: {journal_path(app)}")
    _private_dir(app.STATE)
    txid = uuid.uuid4().hex
    root = _journal_root(app, txid)
    _private_dir(Path(app.DATA))
    old = _directory_identity(Path(app.RUNTIME_DATA)) if _lexists(Path(app.RUNTIME_DATA)) else None
    journal = {
        "version": JOURNAL_VERSION,
        "txid": txid,
        "state": "staging",
        "root": str(root),
        "runtime": {
            "target": str(Path(app.RUNTIME_DATA)),
            "staged": str(root / "runtime"),
            "previous": str(root / "previous"),
            "old": old,
            "new": None,
        },
        "files": [],
        "links": [],
    }
    _write_journal(app, journal)
    try:
        _private_dir(root)
        _private_dir(root / "runtime")
    except BaseException as error:
        try:
            if _lexists(root):
                _remove_root(app, journal)
            _unlink_journal(app)
        except BaseException as cleanup:
            raise InstallError(
                f"Could not discard unfinished staging for installation {txid}; "
                f"evidence preserved at {root}: {cleanup}") from error
        raise
    return journal


def _discard_staging(app, journal):
    if journal["state"] not in ("staging", "prepared"):
        raise InstallError("Transaction already started modifying installation targets")
    try:
        _cleanup(app, journal)
    except (OSError, InstallError) as error:
        raise InstallError(
            "Could not discard installation staging; evidence preserved at "
            f"{journal_path(app)} and {journal['root']}: {error}") from error


def _apply(app, journal, payloads):
    runtime = journal["runtime"]
    target, staged, previous = _runtime_paths(app, journal)
    journal["state"] = "installing"
    _write_journal(app, journal)
    if runtime["new"] is None:
        current = _directory_identity(target) if _lexists(target) else None
        if current != runtime["old"]:
            raise InstallError(f"Runtime changed before installation: {target}")
    else:
        if _lexists(target):
            if runtime["old"] is None or _directory_identity(target) != runtime["old"]:
                raise InstallError(f"Runtime changed before installation: {target}")
            if _lexists(previous):
                raise InstallError(f"Unexpected installation runtime backup: {previous}")
            target.rename(previous)
        if _directory_identity(staged) != runtime["new"]:
            raise InstallError("Prepared runtime changed before installation")
        staged.rename(target)
    manifest = Path(app.MANIFEST) if hasattr(app, "MANIFEST") else None
    deferred = [entry for entry in journal["files"] if manifest is not None
                and Path(entry["path"]) == manifest]
    for entry in journal["files"]:
        if entry in deferred:
            continue
        path = Path(entry["path"])
        temporary = path.parent / f".{path.name}.renorm-install-{journal['txid']}"
        _atomic_write(path, payloads[str(path)], entry["after"]["mode"], temporary=temporary)
    for entry in journal["links"]:
        app.replace_deployment_link(Path(entry["path"]), entry["after"])
    # The deployment manifest is written last; the journal's committed state
    # remains the authoritative recovery commit point.
    for entry in deferred:
        path = Path(entry["path"])
        temporary = path.parent / f".{path.name}.renorm-install-{journal['txid']}"
        _atomic_write(path, payloads[str(path)], entry["after"]["mode"], temporary=temporary)
    journal["state"] = "committed"
    _write_journal(app, journal)


def _run_transaction(app, prepare):
    journal = _begin(app)
    try:
        prepared = prepare(journal)
        payloads = prepared.pop("payloads")
        journal.update(prepared)
        journal["state"] = "prepared"
        _write_journal(app, journal)
    except BaseException as error:
        try:
            _discard_staging(app, journal)
        except BaseException as cleanup:
            raise InstallError(
                f"First installation failed ({error}); its staging evidence was preserved: "
                f"{cleanup}") from error
        raise
    try:
        _apply(app, journal, payloads)
    except BaseException as error:
        try:
            _restore_targets(app, journal)
            _cleanup(app, journal)
        except BaseException as rollback:
            journal["state"] = "rollback-failed"
            try:
                _write_journal(app, journal)
            except BaseException:
                pass
            raise InstallError(
                f"First installation failed ({error}); automatic rollback also failed and "
                f"evidence was preserved at {journal_path(app)} and {journal['root']}: "
                f"{rollback}") from error
        raise
    try:
        _cleanup(app, journal)
    except (OSError, InstallError) as error:
        raise InstallError(
            "First installation committed, but temporary transaction evidence could not be "
            f"removed; it will be recovered by the next maintenance operation: {error}"
        ) from error


# ---------------------------------------------------------------------------
# First installation preparation and execution
# ---------------------------------------------------------------------------


def _mason_receipt_version(root, name):
    try:
        data = json.loads((Path(root) / "mason-receipt.json").read_text())
    except (OSError, ValueError, TypeError) as error:
        raise InstallError(f"Mason {name}: receipt is missing or unreadable: {error}") from error
    source = data.get("source")
    identifier = source.get("id") if isinstance(source, dict) else None
    if not isinstance(identifier, str) or "@" not in identifier:
        raise InstallError(f"Mason {name}: receipt has no source version")
    return identifier.rsplit("@", 1)[1]


def _compile_macos_helper(app, root, stage):
    source = Path(app.ROOT) / "bin/renorm_macos.swift"
    digest = _sha256(source.read_bytes())
    native = stage / "native"
    _private_dir(native)
    cache = root / "native-cache"
    _private_dir(cache)
    env = dict(os.environ, CLANG_MODULE_CACHE_PATH=str(cache / "clang"),
               SWIFT_MODULE_CACHE_PATH=str(cache / "swift"))
    try:
        result = sp.run(
            ["/usr/bin/swiftc", "-O", "-module-cache-path", str(cache / "swift"),
             source, "-o", native / "renorm-macos"],
            env=env, capture_output=True, text=True, timeout=600, check=False)
    except (OSError, sp.SubprocessError) as error:
        raise InstallError(f"Could not prepare the macOS runtime helper: {error}") from error
    if result.returncode:
        detail = (result.stderr or result.stdout or "").strip()
        raise InstallError(f"Could not prepare the macOS runtime helper: {detail}")
    os.chmod(native / "renorm-macos", 0o755)
    (native / ".source").write_text(digest)


def _verify_release_stage(app, deps, stage, name):
    directory = Path(stage) / "tools" / name
    entry = directory / deps.release_entry(name)
    if not entry.is_file():
        raise InstallError(f"Prepared Private {name} executable is missing: {entry}")
    version, error = deps.check(name, entry)
    if error:
        raise InstallError(f"Prepared Private {name} is not compatible: {error}")
    ownership_error = deps.private_release_target_error(name, entry, runtime=stage)
    if ownership_error:
        raise InstallError(f"Prepared Private {name} is outside its installation: {ownership_error}")
    return renorm_private.BACKEND_RELEASE, str(version), entry


def _verify_mason_stage(app, deps, stage, name):
    package = Path(stage) / "mason/packages" / name
    executable = Path(stage) / "mason/bin" / deps.mason[name]["executable"]
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise InstallError(f"Prepared Mason {name} executable is missing: {executable}")
    version = _mason_receipt_version(package, name)
    _evidence, ready = deps._mason_probe(
        name, executable, env=app.editor_env(stage), runtime=stage)
    if not ready:
        raise InstallError(f"Prepared Mason {name} did not start successfully")
    return renorm_private.BACKEND_MASON, version


def _mason_nvim(app, config, stage, deps, prepared=None):
    """Return one verified absolute Neovim path for Mason preparation."""
    if prepared and "nvim" in prepared:
        return str(Path(prepared["nvim"]).absolute())
    provider = deps.configured_policy(config, "nvim")
    order = [provider, "shared" if provider == "private" else "private"]
    errors = []
    for policy in order:
        if policy == "private":
            try:
                state = renorm_private.health(app, "nvim")
            except (OSError, RuntimeError, ValueError) as error:
                errors.append(str(error))
                continue
            if state["status"] != renorm_private.HEALTHY:
                errors.append(f"Private nvim is not healthy: {state.get('reason')}")
                continue
        try:
            decision = deps.resolve("nvim", config, policy=policy, probe=True)
        except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
            errors.append(str(error))
            continue
        target = decision.get("target")
        if decision.get("status") == "compatible" and target is not None:
            path = Path(os.path.abspath(os.fspath(target)))
            if path.is_absolute():
                return str(path)
        errors.append(str(decision.get("error") or f"{policy} nvim is unavailable"))
    raise InstallError(
        "No verified compatible Neovim is available for Mason preparation: "
        + "; ".join(errors))


def _prepare_runtime(app, plan, root, options, deps):
    stage = root / "runtime"
    release_items = [item for item in plan["installations"]
                     if item["backend"] == renorm_private.BACKEND_RELEASE]
    mason_items = [item for item in plan["installations"]
                   if item["backend"] == renorm_private.BACKEND_MASON]
    for item in release_items:
        name = item["name"]
        destination = stage / "tools" / name
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        archive = Path(item["archive"]) if item.get("archive") else None
        deps.unpack(name, destination, archive)
    if host.DARWIN:
        _compile_macos_helper(app, root, stage)
    installs = {}
    prepared = {}
    for item in release_items:
        name = item["name"]
        backend, version, entry = _verify_release_stage(app, deps, stage, name)
        installs[name] = (backend, version)
        prepared[name] = str(entry)
    nvim = _mason_nvim(app, plan["config"], stage, deps, prepared)
    app.install_lazy(stage)
    mason_names = sorted(item["name"] for item in mason_items)
    app.editor_check(stage, sync=True, mason_selection=mason_names, nvim=nvim)
    app.relocate_links(stage)
    for item in mason_items:
        name = item["name"]
        backend, version = _verify_mason_stage(app, deps, stage, name)
        installs[name] = (backend, version)
    current_records = renorm_private.load(app)
    updated = renorm_private.records_with_changes(
        app, current_records, stage, installs=installs)
    return updated, current_records != updated, deps


def _prepare_transaction(app, plan, options, journal):
    root = Path(journal["root"])
    deps = renorm_deps.Dependencies(app)
    records, records_changed, deps = _prepare_runtime(app, plan, root, options, deps)
    config = plan["config"]
    current = app.manifest() if hasattr(app, "manifest") else {}
    deployment = renorm_deployment.inspect(app, current)
    renorm_deployment.check_install(app, current, deployment)
    source = renorm_deployment.revision_info(
        app, deployment, strict=not getattr(options, "dry_run", False), display=False)
    if deployment["artifact"]:
        renorm_deployment.verify_tree(app.ROOT, deployment["artifact"])
    targets = getattr(options, "managed_targets", None) or app.paths()
    links = _prepare_links(app, targets, current)
    managed = deployment["owner"] == "renormterm"
    specs = [(renorm_config.config_path(app),
              (json.dumps(config, indent=2) + "\n").encode(), 0o600)]
    if records_changed:
        specs.append((renorm_private.record_path(app),
                      renorm_private.serialize(records).encode(), 0o600))
    hook_records = []
    if not getattr(options, "pilot", False):
        hook_plans, hook_records = app.shell_hook_plan(app, current)
        for entry in hook_plans:
            specs.append((Path(entry["path"]), entry["after"], entry["mode"]))
    if managed:
        info = {
            "root": deployment["root"],
            "revision": source["revision"],
            "application_owner": deployment["owner"],
            "index_version": renorm_managed.INDEX_VERSION,
            "links": {str(path): str(target) for path, target in targets.items()},
        }
        if deployment["artifact"]:
            info["artifact_id"] = deployment["artifact_id"]
        info["activation"] = uuid.uuid4().hex
        if hook_records:
            info["shell_hooks"] = hook_records
        specs.append((Path(app.MANIFEST), (json.dumps(info, indent=2) + "\n").encode(), 0o600))
    files, payloads = _prepare_file_entries(app, root, specs)
    return {
        "runtime": dict(journal["runtime"], new=_directory_identity(root / "runtime")),
        "files": files,
        "links": links,
        "payloads": payloads,
    }


def _safe_path_under(root, parts):
    root = Path(root)
    if root.is_symlink() or (_lexists(root) and not root.is_dir()):
        raise InstallError(f"Unsafe directory root: {root}")
    current = root
    for part in parts:
        current = current / part
        if _lexists(current):
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise InstallError(f"Unsafe symlink in installation path: {current}")
            if not stat.S_ISDIR(info.st_mode):
                raise InstallError(f"Unsafe non-directory in installation path: {current}")
        else:
            break
    return root.joinpath(*parts)


def _remove_stage_package(app, stage, name, backend, deps):
    path = _dedicated_path(stage, name, backend)
    if backend == renorm_private.BACKEND_MASON:
        bin_dir = _safe_path_under(stage, ("mason", "bin"))
        package = path
        if _lexists(bin_dir):
            for link in deps._mason_bin_links(
                    bin_dir, package, Path(app.RUNTIME_DATA) / "mason/packages" / name):
                if link.parent != bin_dir or not link.is_symlink():
                    raise InstallError(f"Unsafe Mason bin link: {link}")
                link.unlink()
        staging = _safe_path_under(stage, ("mason", "staging", name))
        if _lexists(staging):
            shutil.rmtree(staging)
    if _lexists(path):
        shutil.rmtree(path)


def _prepare_package_transaction(app, plan, journal):
    root = Path(journal["root"])
    stage = root / "runtime"
    runtime = Path(app.RUNTIME_DATA)
    if _lexists(runtime):
        if runtime.is_symlink() or not runtime.is_dir():
            raise InstallError(f"Unsafe Private runtime root: {runtime}")
        copier = getattr(getattr(app, "host", None), "copy_runtime", None)
        if copier is None:
            copier = host.copy_runtime
        copier(runtime, stage)
    deps = renorm_deps.Dependencies(app)
    current = renorm_private.load(app)
    updated = json.loads(json.dumps(current))
    installs = {}
    changed = False
    if plan["kind"] == "package-uninstall":
        name = plan["name"]
        backend = plan["backend"]
        _remove_stage_package(app, stage, name, backend, deps)
        updated = renorm_private.drop_record(updated, name)
        changed = updated != current
    else:
        items = {item["name"]: item for item in plan["items"]}
        actions = {name: action for name, action in
                   sorted(plan.get("package_actions", {}).items())
                   if action in ("install", "repair")}
        releases = []
        mason = []
        for name in actions:
            backend = items[name]["backend"]
            if backend == renorm_private.BACKEND_RELEASE:
                releases.append(name)
            elif backend == renorm_private.BACKEND_MASON:
                mason.append(name)
            else:
                raise InstallError(f"{name}: unsupported Private installation backend")
        prepared = {}
        for name in releases:
            item = items[name]
            backend = item["backend"]
            _remove_stage_package(app, stage, name, backend, deps)
            path = _dedicated_path(stage, name, backend)
            path.parent.mkdir(mode=0o700, exist_ok=True)
            archive = Path(item["archive"]) if item.get("archive") else None
            deps.unpack(name, path, archive)
            backend, version, entry = _verify_release_stage(app, deps, stage, name)
            installs[name] = (backend, version)
            prepared[name] = str(entry)
        if mason:
            nvim = _mason_nvim(app, plan["config"], stage, deps, prepared)
            for name in mason:
                backend = items[name]["backend"]
                _remove_stage_package(app, stage, name, backend, deps)
                app.editor_check(stage, mason_names=[name], nvim=nvim)
                app.relocate_links(stage)
                backend, version = _verify_mason_stage(app, deps, stage, name)
                installs[name] = (backend, version)
        if installs:
            updated = renorm_private.records_with_changes(
                app, current, stage, installs=installs)
            changed = updated != current
    specs = []
    if changed:
        specs.append((renorm_private.record_path(app),
                      renorm_private.serialize(updated).encode(), 0o600))
    files, payloads = _prepare_file_entries(app, root, specs)
    return {
        "runtime": dict(journal["runtime"], new=_directory_identity(stage)),
        "files": files,
        "links": [],
        "payloads": payloads,
    }


def _prepare_upgrade_transaction(app, plan, journal):
    root = Path(journal["root"])
    stage = root / "runtime"
    if plan.get("config_snapshot") != _config_digest(app):
        raise InstallError("Configuration changed after the upgrade plan was reviewed")
    if plan.get("records_digest") != _records_digest(app):
        raise InstallError("Private installation records changed after the upgrade plan was reviewed")
    current_records = renorm_private.load(app)
    updated_records = json.loads(json.dumps(current_records))
    runtime_changed = bool(plan.get("runtime_changed"))
    if runtime_changed:
        live_runtime = Path(app.RUNTIME_DATA)
        if _lexists(live_runtime):
            if live_runtime.is_symlink() or not live_runtime.is_dir():
                raise InstallError(f"Unsafe Private runtime root: {live_runtime}")
            copier = getattr(getattr(app, "host", None), "copy_runtime", None)
            if copier is None:
                copier = host.copy_runtime
            copier(live_runtime, stage)
        target_root = Path(plan["target"]["root"])
        with renorm_managed.using_root(app, target_root):
            deps = renorm_deps.Dependencies(app)
            installs = {}
            prepared = {}
            for removal in plan.get("removed_private") or []:
                _remove_stage_package(app, stage, removal["name"], removal["backend"], deps)
            release_items = sorted(
                (item for item in plan["installations"]
                 if item["backend"] == renorm_private.BACKEND_RELEASE),
                key=lambda item: item["name"])
            mason_items = sorted(
                (item for item in plan["installations"]
                 if item["backend"] == renorm_private.BACKEND_MASON),
                key=lambda item: item["name"])
            if host.DARWIN and plan.get("native_rebuild"):
                _compile_macos_helper(app, root, stage)
            for item in release_items:
                name = item["name"]
                _remove_stage_package(app, stage, name, renorm_private.BACKEND_RELEASE, deps)
                path = _dedicated_path(stage, name, renorm_private.BACKEND_RELEASE)
                path.parent.mkdir(mode=0o700, exist_ok=True)
                archive = Path(item["archive"]) if item.get("archive") else None
                deps.unpack(name, path, archive)
                backend, version, entry = _verify_release_stage(app, deps, stage, name)
                installs[name] = (backend, version)
                prepared[name] = str(entry)
            if plan.get("lazy_sync") or mason_items:
                nvim = _mason_nvim(app, plan["config"], stage, deps, prepared)
                for item in mason_items:
                    _remove_stage_package(app, stage, item["name"], item["backend"], deps)
                if plan.get("lazy_sync"):
                    app.install_lazy(stage)
                    app.editor_check(
                        stage, sync=True,
                        mason_selection=plan.get("mason_selection") or [],
                        nvim=nvim)
                else:
                    app.editor_check(
                        stage, mason_names=[item["name"] for item in mason_items],
                        nvim=nvim)
                for item in mason_items:
                    backend, version = _verify_mason_stage(app, deps, stage, item["name"])
                    installs[item["name"]] = (backend, version)
            if release_items or mason_items or plan.get("lazy_sync"):
                app.relocate_links(stage)
            for name in plan.get("core") or []:
                provider = deps.configured_policy(plan["config"], name)
                if provider == "shared":
                    decision = deps.resolve(name, plan["config"], probe=True, recheck=True)
                    if (decision.get("status") != "compatible"
                            or decision.get("target") is None):
                        raise InstallError(
                            f"Target Core dependency is unavailable after upgrade: {name}: "
                            + str(decision.get("error")
                                  or "configured Shared Provider is missing or incompatible"))
                    continue
                existing = current_records["installations"].get(name)
                if name in installs:
                    continue
                if existing is None:
                    raise InstallError(
                        f"Target Core Private dependency was not prepared: {name}")
                backend = existing["backend"]
                if backend == renorm_private.BACKEND_RELEASE:
                    _verify_release_stage(app, deps, stage, name)
                elif backend == renorm_private.BACKEND_MASON:
                    _verify_mason_stage(app, deps, stage, name)
                else:
                    raise InstallError(
                        f"Target Core Private dependency has an unsupported backend: {name}")
            removal_names = [entry["name"] for entry in plan.get("removed_private") or []]
            updated_records = renorm_private.records_with_changes(
                app, current_records, stage, installs=installs, removed=removal_names)
    specs = []
    if plan.get("config_changed"):
        specs.append((renorm_config.config_path(app),
                      (json.dumps(plan["config"], indent=2) + "\n").encode(), 0o600))
    records_changed = updated_records != current_records
    if records_changed:
        specs.append((renorm_private.record_path(app),
                      renorm_private.serialize(updated_records).encode(), 0o600))
    current_manifest = app.manifest() if hasattr(app, "manifest") else {}
    target = plan["target"]
    destination = Path(target["root"])
    targets = app.paths(destination)
    links = _prepare_links(app, targets, current_manifest)
    info = dict(current_manifest)
    info.update({
        "root": str(destination),
        "revision": target["revision"],
        "artifact_id": target["artifact_id"],
        "application_owner": "renormterm",
        "index_version": renorm_managed.INDEX_VERSION,
        "links": {str(path): str(link_target) for path, link_target in targets.items()},
    })
    info.pop("previous_artifact_id", None)
    info.pop("python", None)
    specs.append((Path(app.MANIFEST), (json.dumps(info, indent=2) + "\n").encode(), 0o600))
    files, payloads = _prepare_file_entries(app, root, specs)
    runtime = dict(journal["runtime"],
                   new=_directory_identity(stage) if runtime_changed else None)
    return {"runtime": runtime, "files": files, "links": links, "payloads": payloads}


def apply_upgrade_plan(app, plan):
    """Execute one reviewed application, configuration and Private-record upgrade."""
    if not isinstance(plan, dict) or plan.get("kind") != "upgrade":
        raise InstallError("Unknown upgrade plan")
    problems = list(plan.get("errors") or []) + list(plan.get("blockers") or [])
    if problems:
        raise InstallError("; ".join(problems))
    _run_transaction(app, lambda journal: _prepare_upgrade_transaction(app, plan, journal))
    return plan


def apply_package_plan(app, plan):
    """Revalidate and execute one reviewed package Install/Repair/Uninstall."""
    kind = plan.get("kind") if isinstance(plan, dict) else None
    if kind not in ("install", "repair", "package-uninstall"):
        raise InstallError(f"Unknown package operation plan: {kind!r}")
    if kind == "package-uninstall":
        fresh = plan_package_uninstall(app, plan.get("name"))
    else:
        archives = Path(plan["archives"]) if plan.get("archives") else None
        fresh = plan_package_operation(app, kind, plan.get("scope") or (), archives=archives)
    if plan_fingerprint(fresh) != plan_fingerprint(plan):
        import renorm_manager
        raise renorm_manager.PlanChanged(
            "The operation plan changed. Review it again before applying.")
    problems = list(fresh.get("errors") or []) + list(fresh.get("blockers") or [])
    if problems:
        raise InstallError("; ".join(problems))
    _run_transaction(app, lambda journal: _prepare_package_transaction(app, fresh, journal))
    return fresh


def _confirmed(options, plan):
    if getattr(options, "yes", False):
        return True
    explicit = bool(
        getattr(options, "preset", None)
        or getattr(options, "dep", None)
        or getattr(options, "feature", None)
        or getattr(options, "language", None)
        or getattr(options, "component", None))
    if not sys.stdin.isatty():
        if explicit:
            return True
        raise InstallError("Pass --yes or choose a preset/Provider for unattended first installation")
    count = len(plan["additional"])
    label = (f"Apply the complete installation plan"
             + (f" including {count} additional installation(s)" if count else "")
             + "? [y/N] ")
    if input(label).strip().lower() not in ("y", "yes"):
        raise InstallError("Installation cancelled")
    return True


def install_first(app, options):
    """Validate, confirm and apply a fresh first installation transaction."""
    for label, path in (("configuration", app.CONFIG), ("data", app.DATA),
                        ("state", app.STATE), ("cache", app.CACHE),
                        ("runtime", app.RUNTIME_DATA)):
        if Path(path).is_symlink():
            raise InstallError(f"An XDG RenormTerm directory is itself a symlink: {path}")
    plan = plan_first_install(app, options)
    print(format_plan(plan), flush=True)
    if getattr(options, "dry_run", False):
        return 0
    if plan["blockers"]:
        raise InstallError("First installation blocked; no configuration, package or deployment "
                           "was changed: " + "; ".join(plan["blockers"]))
    _confirmed(options, plan)
    import renorm_maintenance
    running = renorm_maintenance.activity(app)
    if renorm_maintenance._active(running):
        raise InstallError("Close running RenormTerm work before installation: "
                           + renorm_maintenance._activity_message(running))
    _run_transaction(app, lambda journal: _prepare_transaction(app, plan, options, journal))
    print("Installation complete.", flush=True)
    return 0
