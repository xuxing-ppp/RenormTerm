"""Shared installation planning, preparation and durable commit facilities.

The first-install planner resolves one complete plan from the explicit
configuration and observed Catalog facts.  Its execution side stages Private
packages in a transaction-owned runtime, captures records only after the
staged content matches the current specification, and commits runtime,
configuration, records and deployment files through one journal.
"""

from contextlib import contextmanager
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
}

ACTION_LABELS = {
    "install": "install",
    "reuse": "reuse healthy Private installation",
    "verify-shared": "verify Shared installation",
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
               operation="first-install", deps=None, catalog=None, archives=None):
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
            decision = deps.resolve(name, config, probe=True)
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
            }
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
        "installations": [item for item in items if item["action"] == "install"],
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

    selected = [entry(item) for item in plan["items"]
                if not item["additional"] and item["action"] != "blocked"]
    additional = [entry(item) for item in plan["additional"]]
    blocked = [entry(item) for item in plan["blocked"]]
    return {
        "title": f"Installation plan (preset: {plan.get('preset') or 'existing scope'})",
        "sections": [
            {"id": "selected", "heading": "Selected scope and complete plan", "items": selected},
            {"id": "additional", "heading": "Additional Installations", "items": additional},
            {"id": "blocked", "heading": "Blocked", "items": blocked},
        ],
    }


def format_plan(plan):
    """Render the shared structured plan for the CLI."""
    presentation = plan_presentation(plan)
    lines = [presentation["title"]]
    for section in presentation["sections"]:
        lines.append(section["heading"] + ":")
        if not section["items"]:
            lines.append("  None")
            continue
        for item in section["items"]:
            identity = item["name"]
            if item["version"]:
                identity += f"@{item['version']}"
            lines.append(
                f"  {identity}: {item['action_label']} | type={item['type_label']} | "
                f"provider={item['provider']} | source={item['source'] or 'unavailable'} | "
                f"target={item['target'] or 'unavailable'}")
            if section["id"] == "additional":
                lines.append(f"    reason: {item['reason']}")
                lines.append(f"    chain: {' -> '.join(item['chain'])}")
            elif section["id"] == "blocked":
                lines.append(f"    error: {item['error']}")
    return "\n".join(lines)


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
    nvim = None
    for item in release_items:
        if item["name"] == "nvim":
            candidate = stage / "tools/nvim" / deps.release_entry("nvim")
            if candidate.is_file() and os.access(candidate, os.X_OK):
                nvim = str(candidate)
    app.install_lazy(stage)
    mason_names = sorted(item["name"] for item in mason_items)
    app.editor_check(stage, sync=True, mason_selection=mason_names, nvim=nvim)
    app.relocate_links(stage)

    installs = {}
    for item in release_items:
        name = item["name"]
        directory = stage / "tools" / name
        entry = directory / deps.release_entry(name)
        if not entry.is_file():
            raise InstallError(f"Prepared Private {name} executable is missing: {entry}")
        version, error = deps.check(name, entry)
        if error:
            raise InstallError(f"Prepared Private {name} is not compatible: {error}")
        ownership_error = deps.private_release_target_error(name, entry, runtime=stage)
        if ownership_error:
            raise InstallError(f"Prepared Private {name} is outside its installation: {ownership_error}")
        installs[name] = (renorm_private.BACKEND_RELEASE, str(version))
    for item in mason_items:
        name = item["name"]
        package = stage / "mason/packages" / name
        executable = stage / "mason/bin" / deps.mason[name]["executable"]
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise InstallError(f"Prepared Mason {name} executable is missing: {executable}")
        version = _mason_receipt_version(package, name)
        _evidence, ready = deps._mason_probe(
            name, executable, env=app.editor_env(stage), runtime=stage)
        if not ready:
            raise InstallError(f"Prepared Mason {name} did not start successfully")
        installs[name] = (renorm_private.BACKEND_MASON, version)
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
