"""Standalone RenormTerm Manager entry and reviewed operation service.

The curses interface lives in ``renorm_manager_ui``.  This module keeps the
headless services it displays: overview and configuration warnings derived from
the shared resolver, reviewed plan validation and applying through the same
maintenance/install/clean core used by the CLI.
"""

from concurrent.futures import CancelledError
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

import renorm_config
import renorm_deployment
import renorm_deps
import renorm_install
import renorm_maintenance
import renorm_managed
import renorm_plan
import renorm_private
import renorm_title
import renorm_validation

MANAGER_TITLE = "RenormTerm Manager"
PLAN_VERSION = 1
PLAN_CHANGED = 12
CONFIG_CHANGED = 13
PLAN_LIMIT = 512 * 1024


class PlanChanged(RuntimeError):
    """The reviewed plan no longer matches the plan that would execute."""


class ConfigChanged(RuntimeError):
    """The configuration snapshot changed in another session."""


def renorm_argv(app, *arguments):
    return [sys.executable, "-B", str(Path(app.ROOT) / "bin/renorm"), *map(str, arguments)]


def _jsonable(value):
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    return value


def canonical(value):
    return json.dumps(_jsonable(value), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def signature(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def snapshot_digest(snapshot):
    return None if snapshot is None else hashlib.sha256(snapshot).hexdigest()


def run_manage(app):
    if not sys.stdin.isatty():
        raise RuntimeError("A terminal is required for RenormTerm Manager")
    return run_ui(app)


def run_ui(app):
    from renorm_manager_ui import ManagerUI
    renorm_title.set_title("RenormTerm | Manager")
    return ManagerUI(app).run()


# ---------------------------------------------------------------------------
# Read-only and reviewed services consumed by the Manager UI
# ---------------------------------------------------------------------------


def platform_name(app):
    return "darwin" if app.host.DARWIN else "linux"


def _status_results(status):
    return {
        item["name"]: {
            "ok": item.get("status") == "compatible",
            "error": item.get("error") or "",
            "provider": item.get("provider"),
            "version": item.get("version"),
            "status": item.get("status"),
            "alternative": item.get("alternative"),
        }
        for item in [*status.get("tools", ()), *status.get("mason", {}).get("required_detail", ())]
    }


def _availability_from_status(app, config, status):
    catalog = renorm_config.Catalog(app.ROOT)
    results = _status_results(status)

    def evaluate(evidence):
        renorm_validation.check_mason_runtimes(catalog, evidence)
        return renorm_validation.feature_status(catalog, config, evidence, platform_name(app))

    pending = {name for name, item in results.items() if item["status"] == "not-checked"}
    possible = {name: dict(item, ok=item["ok"] or name in pending)
                for name, item in results.items()} if pending else None
    features, components, unavailable = evaluate(results)
    unchecked = []
    if possible:
        # Only report uncertainty where completing checks could change availability.
        _, _, blocked = evaluate(possible)
        unchecked = [key for key in unavailable if key not in blocked]
        unavailable = blocked
    return {"features": features, "components": components, "unavailable": unavailable,
            "unchecked": unchecked}


def _check_selected(deps, config, names, cancelled):
    """Fill missing evidence for leading candidates only. Never probe alternatives."""
    count = 0
    for name in sorted(names):
        if cancelled.is_set():
            raise CancelledError()
        decision = deps.resolve(name, config, probe=False)
        if decision["status"] == "not-checked":
            deps.candidate_evidence(name, decision["candidates"][0]["path"])
            count += 1
    return count


def switch_evidence(app, config, *, names):
    """Recheck saved evidence before changing preferences, without launching tools."""
    deps = renorm_deps.Dependencies.display_snapshot(app)
    return {name: deps.resolve(name, config, probe=False)["status"]
            for name in sorted(deps.catalog.runtime_closure(names))}


def _bound_status(plan):
    return {name: "compatible" if tool["available"] else "unavailable"
            for name, tool in plan["tools"].items()}


def check_language_tools(app, config, cancelled, *, workspace):
    """Settings checks automatic language services, including currently Off choices."""
    if workspace or renorm_maintenance._active(renorm_maintenance.activity(app)):
        # Never reselect Shared programs from the workspace's private PATH.
        return _bound_status(renorm_plan.read(app))

    deps = renorm_deps.Dependencies.display_snapshot(app, cancelled)
    catalog = deps.catalog
    names = catalog.runtime_closure(
        tool for key in catalog.languages
        for tools in catalog.automatic_components(key).values() for tool in tools)
    if _check_selected(deps, config, names, cancelled):
        deps = renorm_deps.Dependencies.display_snapshot(app, cancelled)
    # Discard any cached pre-check observations before reporting results.
    return {name: deps.resolve(name, config, probe=False)["status"] for name in names}


def switch_tool_problems(catalog, platform, statuses):
    """Explain tool requirements separately from the saved On/Off preference."""
    evidence = {name: {"ok": status == "compatible"} for name, status in statuses.items()}
    renorm_validation.check_mason_runtimes(catalog, evidence)
    # Evaluate even disabled switches, so Settings can explain what would block On.
    _, _, unavailable = renorm_validation.feature_status(
        catalog, catalog.default_config(), evidence, platform)
    problems = {}
    for key in unavailable:
        group, role = key.split(".", 1)
        tools = (catalog.features[role]["tools"] if group == "feature"
                 else catalog.languages[group]["components"][role])
        required = catalog.runtime_closure(tools)
        for status, label in (("uninstalled", "Missing"), ("incompatible", "Incompatible"),
                              ("unavailable", "Unavailable"), ("not-checked", "Not checked")):
            names = sorted(name for name in required if statuses.get(name, "not-checked") == status)
            if names:
                problems[key] = label + ": " + ", ".join(names)
                break
        else:
            problems[key] = "Dependency unavailable"

    return problems


def _check_installations(app, config, deps, cancelled, validate_all):
    """Check only selected, required tools unless the user requests every copy."""
    if not validate_all:
        context = renorm_maintenance.Context(app, config, deps=deps)
        names = context.required_names | context.required_mason
        return _check_selected(deps, config, names, cancelled), []

    count, issues = 0, []
    for record in inventory(app, config, config, deps=deps)["packages"]:
        for candidate in record["candidates"]:
            if cancelled.is_set():
                raise CancelledError()
            name, path = record["name"], candidate["path"]
            result = deps.candidate_evidence(name, path, recheck=True)
            count += 1
            if not result.get("ok"):
                issues.append({"name": name, "path": str(path),
                               "error": result.get("error") or "Check incomplete"})
    return count, issues


def load_display(app, config, cancelled, *, validate_all=False):
    """Refresh evidence and build a Manager snapshot away from the input loop."""
    deps = renorm_deps.Dependencies.display_snapshot(app, cancelled)
    count, issues = _check_installations(app, config, deps, cancelled, validate_all)
    if count:
        # Discard pre-check observations, including stale or absent evidence.
        deps = renorm_deps.Dependencies.display_snapshot(app, cancelled)
    report = overview(app, config, deps=deps)
    packages = inventory(app, config, config, deps=deps)
    if validate_all:
        compatible = {item["name"] for item in packages["packages"] if item["compatible"]}
        for issue in issues:
            issue["provider_ok"] = issue["name"] in compatible
        report["validation"] = {"count": count, "issues": issues}
    return deps, report, packages


def status_report(app, config=None, *, deps=None):
    """Read existing validation evidence without launching dependency probes."""
    if deps is None:
        return renorm_maintenance.status(app, config)
    context = renorm_maintenance.Context(app, config, deps=deps)
    return renorm_maintenance._status(context)


def availability(app, config=None, report=None):
    """Return derived feature/component availability from the shared resolver."""
    if config is None:
        catalog = renorm_config.Catalog(app.ROOT)
        config, _source = renorm_config.load_or_default(app, catalog, platform_name(app))
    report = report if report is not None else status_report(app, config)
    result = _availability_from_status(app, config, report)
    result["report"] = report
    return result


def inventory(app, config=None, base_config=None, *, deps=None):
    """Return the shared package inventory with current compatibility evidence."""
    if config is None:
        catalog = renorm_config.Catalog(app.ROOT)
        config, _source = renorm_config.load_or_default(app, catalog, platform_name(app))
    context = renorm_maintenance.Context(app, config, deps=deps) if deps is not None else None
    return renorm_maintenance.inventory(app, config, base_config, context=context, observe=True)


def installation(app):
    deployment = renorm_deployment.inspect(app)
    return {"deployment": deployment,
            "source": renorm_deployment.revision_info(app, deployment),
            "evidence": renorm_install.transaction_evidence(app)}


def overview_reminders(status):
    """Derive Overview switch reminders from verified provider facts only."""
    reminders = []
    for tool in [*status.get("tools", ()), *status.get("mason", {}).get("required_detail", ())]:
        if tool.get("status") not in ("uninstalled", "incompatible"):
            continue
        configured = tool.get("policy") or tool.get("provider")
        alternative = tool.get("alternative") or {}
        other = alternative.get("source")
        if (configured not in ("private", "shared")
                or other not in ("private", "shared") or other == configured
                or alternative.get("ok") is not True
                or alternative.get("unverified")):
            continue
        reminders.append({
            "severity": "warning",
            "code": "provider-alternative",
            "name": tool["name"],
            "configured": configured,
            "alternative": other,
            "message": (
                f"{tool['name']}  ·  {configured.title()} unavailable. "
                f"{other.title()} verified."),
        })
    return reminders


def overview(app, config=None, *, deps=None):
    """Return facts, deployment information and derived Overview warnings."""
    if config is None:
        catalog = renorm_config.Catalog(app.ROOT)
        config, source_name = renorm_config.load_or_default(app, catalog, platform_name(app))
    else:
        source_name = "staged"
    status = status_report(app, config, deps=deps)
    info = installation(app)
    reminders = overview_reminders(status)
    warnings = []
    catalog = renorm_config.Catalog(app.ROOT)
    missing = set(status.get("missing") or ()) & set(catalog.core)
    results = _status_results(status)
    pending = sorted(name for name, item in results.items()
                     if name in catalog.core and item["status"] == "not-checked")
    missing.difference_update(pending)
    for reminder in reminders:
        if reminder["name"] in missing:
            reminder["severity"] = "error"
            missing.remove(reminder["name"])
    if missing:
        warnings.append({
            "severity": "error", "code": "core-unavailable",
            "message": "Unavailable Core dependencies: " + ", ".join(sorted(missing)),
        })
    if pending:
        warnings.append({"severity": "note", "code": "not-checked",
                         "message": f"Core checks pending ({len(pending)}). Use Maintenance → Validate All."})
    warnings.extend(reminders)
    availability_report = _availability_from_status(app, config, status)
    problems = switch_tool_problems(catalog, platform_name(app),
                                    {name: item["status"] for name, item in results.items()})
    issues = {}
    for key in availability_report["unavailable"] + availability_report["unchecked"]:
        group, role = key.split(".", 1)
        reason = problems.get(key, "Unavailable")
        if group == "feature":
            feature = catalog.features[role]
            name = feature["name"]
            for parent in feature.get("requires", []):
                if not config["features"][parent]:
                    reason = "Enable " + catalog.features[parent]["name"]
                    break
        else:
            # On-demand formatting follows its server. Turning that server off is intentional.
            if any(not config["languages"][group][parent] for parent in catalog.component_requires(group, role)):
                continue
            name = catalog.languages[group]["name"]
        reasons = issues.setdefault(name, [])
        if reason not in reasons:
            reasons.append(reason)
    python = status.get("python") or {}
    if python.get("configured_error"):
        warnings.append({
            "severity": "warning", "code": "python-fallback",
            "message": "Maintenance Python fallback: " + str(python["configured_error"]),
        })
    evidence = info["evidence"]
    if evidence:
        state = evidence.get("state") or "unreadable"
        warnings.append({
            "severity": "error", "code": "installation-evidence",
            "message": f"Unfinished installation transaction ({state}); recovery is required "
                       "before maintenance can continue: " + str(evidence.get("journal")),
        })
    return {
        "status": status,
        **info,
        "configuration_source": source_name,
        "warnings": warnings,
        "reminders": reminders,
        "availability": availability_report,
        "checks": {"compatible": sum(item["ok"] for item in results.values()), "total": len(results)},
        "switch_issues": issues,
    }


def provider_options(app, name):
    """Return supported configured Provider values for one dependency."""
    capabilities = renorm_deps.Dependencies(app).policy_capabilities(name)
    return [value for value in ("private", "shared") if capabilities.get(value)]


def _config_changes(catalog, base, config):
    result = {"features": [], "components": [], "providers": [], "python": None}
    base = base or catalog.default_config()
    for identifier, feature in catalog.features.items():
        before = bool((base.get("features") or {}).get(identifier))
        after = bool((config.get("features") or {}).get(identifier))
        if before != after:
            result["features"].append(
                {"id": identifier, "name": feature["name"], "enabled": after})
    for identifier, language in catalog.languages.items():
        for role in language.get("components", {}):
            before = bool(((base.get("languages") or {}).get(identifier) or {}).get(role))
            after = bool(((config.get("languages") or {}).get(identifier) or {}).get(role))
            if before != after:
                result["components"].append({
                    "id": identifier, "role": role,
                    "name": f"{language['name']} {role.upper()}", "enabled": after,
                })
    before_providers = (base.get("dependencies") or {}).get("providers") or {}
    after_providers = (config.get("dependencies") or {}).get("providers") or {}
    for name in sorted(set(before_providers) | set(after_providers)):
        before = before_providers.get(name)
        after = after_providers.get(name)
        if before != after:
            result["providers"].append({"name": name, "before": before, "after": after})
    if base.get("python") != config.get("python"):
        result["python"] = {
            "before": base.get("python") or {"mode": "auto", "path": None},
            "after": config.get("python") or {"mode": "auto", "path": None},
        }
    return result


def provider_change_warnings(app, base, config, catalog=None):
    """Explain every staged Provider target that is unavailable.

    Core targets are red errors; Optional targets are yellow warnings.  A
    warning is still produced when both Providers are unavailable because the
    user explicitly selected that target.
    """
    catalog = catalog or renorm_config.Catalog(app.ROOT)
    before_providers = ((base or {}).get("dependencies") or {}).get("providers") or {}
    after_providers = (config.get("dependencies") or {}).get("providers") or {}
    changed = [name for name in sorted(after_providers)
               if before_providers.get(name) != after_providers.get(name)]
    if not changed:
        return []
    deps = renorm_deps.Dependencies(app)
    decisions = {}
    with deps.observation(), renorm_managed._ephemeral_probes(app):
        for name in changed:
            provider = after_providers[name]
            try:
                decisions[name] = deps.resolve(name, policy=provider, probe=True)
            except (OSError, RuntimeError, sp.SubprocessError) as error:
                decisions[name] = {
                    "status": "incompatible", "target": None, "error": str(error)}
    warnings = []
    for name in changed:
        provider = after_providers[name]
        decision = decisions[name]
        if decision.get("status") == "compatible" and decision.get("target") is not None:
            continue
        detail = str(decision.get("error") or "").strip()
        core = name in catalog.core
        role = "core" if core else "optional"
        severity = "error" if core else "warning"
        if core:
            message = (
                f"{name} (Core): the staged {provider.title()} Provider is unavailable. "
                "New workspaces may not start, and RenormTerm will not automatically switch "
                "to the other Provider.")
        else:
            message = (
                f"{name} (Optional): the staged {provider.title()} Provider is unavailable; "
                "features that need it will be unavailable. RenormTerm will not automatically "
                "switch to the other Provider.")
        if detail:
            message += " " + detail
        warnings.append({
            "severity": severity,
            "code": "provider-unavailable-" + role,
            "name": name,
            "role": role,
            "provider": provider,
            "message": message,
            "detail": detail,
        })
    return warnings


_CURRENT_SNAPSHOT = object()


def _config_python(app, base, config):
    selection = config.get("python", {"mode": "auto", "path": None})
    if selection == (base or {}).get("python"):
        return None
    value = "auto" if selection.get("mode", "auto") == "auto" else selection["path"]
    info = renorm_maintenance.set_python(app, value, dry_run=True)["interpreter"]
    return {"interpreter": info, "identity": renorm_deps.signature(Path(info["path"]))}


def _config_digest_data(config, base_digest, python, warnings):
    return {"config": config, "base": base_digest, "python": python, "warnings": warnings}


def config_plan(app, config, *, base_snapshot=_CURRENT_SNAPSHOT):
    """Return the pure configuration review plan; never installs software.

    Manager drafts pass the snapshot captured when editing began.  The review
    derives its base and digest from that snapshot and rejects a stale draft
    before building a plan when another session already changed the file.
    """
    catalog = renorm_config.Catalog(app.ROOT)
    normalized = catalog.normalized(config)
    snapshot = renorm_config.snapshot(app)
    if base_snapshot is not _CURRENT_SNAPSHOT and snapshot != base_snapshot:
        raise ConfigChanged("Configuration changed in another session.")
    base = catalog.normalized(json.loads(snapshot)) if snapshot is not None else None
    base_digest = snapshot_digest(snapshot)
    python = _config_python(app, base, normalized)
    changes = _config_changes(catalog, base, normalized)
    warnings = provider_change_warnings(app, base, normalized, catalog)
    digest = signature(_config_digest_data(normalized, base_digest, python, warnings))
    if base == normalized:
        output = "No configuration changes."
    else:
        output = (f"Save configuration version {normalized['version']} with "
                  f"{len(normalized['dependencies']['providers'])} explicit Providers.\n"
                  "Feature, Provider and Python changes update configuration only; "
                  "no packages are installed, repaired or removed.")
    return {
        "kind": "config",
        "output": output,
        "digest": digest,
        "base": base_digest,
        "python": (python or {}).get("interpreter"),
        "providers": dict(normalized["dependencies"]["providers"]),
        "changes": changes,
        "warnings": warnings,
        "paths": {},
        "blockers": [],
        "clangd": None,
    }


def package_operation_actions(app, name, *, deps=None):
    """Return reviewed package operations eligible for the current health state."""
    catalog = renorm_config.Catalog(app.ROOT)
    if name not in catalog.tool_names():
        return []
    try:
        deps = deps or renorm_deps.Dependencies(app)
        with deps.observation():
            state = deps.private_health(name)
            record = renorm_private.record(app, name, deps.private_records())
    except (OSError, RuntimeError, ValueError):
        return []
    if state.get("status") == renorm_private.PENDING or state.get("reason") == "unsafe-path":
        return []
    backend = state.get("backend") or (record or {}).get("backend")
    if backend is None:
        if name in deps.releases:
            backend = renorm_private.BACKEND_RELEASE
        elif name in deps.mason:
            backend = renorm_private.BACKEND_MASON
    actions = []
    if record is None and backend in (
            renorm_private.BACKEND_RELEASE, renorm_private.BACKEND_MASON):
        actions.append({
            "action": "package-install", "label": "Install Private",
            "request": {"kind": "install", "names": [name]},
            "title": "Install " + name,
        })
    if record is not None and state.get("status") == renorm_private.BROKEN:
        actions.append({
            "action": "package-repair", "label": "Repair",
            "request": {"kind": "repair", "names": [name]},
            "title": "Repair " + name,
        })
    if backend in (renorm_private.BACKEND_RELEASE, renorm_private.BACKEND_MASON) and (
            state.get("status") in (renorm_private.HEALTHY, renorm_private.BROKEN,
                                    renorm_private.RESIDUAL)):
        actions.append({
            "action": "package-uninstall", "label": "Uninstall Private",
            "request": {"kind": "package-uninstall", "name": name},
            "title": "Uninstall " + name,
        })
    return actions


def clean_plan(app):
    """Return the shared Clean plan for Manager display and selection."""
    return renorm_maintenance.plan_clean(app)


def clean_category_label(item):
    return renorm_maintenance.clean_category_label(item)


def prepare_upgrade(app, target=None):
    """Verify/stage one target archive and build the shared upgrade review plan."""
    target = (target or "").strip()
    if not target:
        archive = None
        version = None
    else:
        expanded = Path(target).expanduser()
        if (target.endswith(".tar.gz") or "/" in target or "\\" in target
                or expanded.exists()):
            archive = expanded
            if not archive.is_absolute():
                archive = archive.resolve()
            version = None
        else:
            archive = None
            version = target
    temporary = tempfile.mkdtemp(prefix="renorm-manager-upgrade-")
    try:
        source = Path(temporary) / "renormterm"
        if archive is not None:
            metadata = renorm_managed.extract_upgrade_archive(archive, source)
            archive_path = str(archive)
        else:
            downloaded = renorm_managed.download_upgrade_archive(version, Path(temporary))
            metadata = renorm_managed.extract_upgrade_archive(downloaded, source)
            if (metadata["provenance"] != "official"
                    or downloaded.name != f"renormterm-{metadata['version']}.tar.gz"):
                raise RuntimeError("Unexpected release version or provenance")
            archive_path = str(downloaded)
        request = {"kind": "upgrade", "source": str(source),
                   "artifact_id": metadata["artifact_id"]}
        plan = build_operation_plan(app, request)
        return {
            "temporary": temporary,
            "source": str(source),
            "archive": archive_path,
            "metadata": metadata,
            "request": request,
            "plan": plan,
        }
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise


def build_operation_plan(app, request):
    kind = request.get("kind")
    if kind == "package-uninstall":
        name = request.get("name")
        if not name:
            raise RuntimeError("Select a package to remove")
        return renorm_maintenance.plan_package_uninstall(
            app, name, installation=request.get("installation"))
    if kind == "install":
        names = sorted(set(request.get("names") or []))
        if not names:
            raise RuntimeError("Select a package to install")
        return renorm_maintenance.plan_package_install(app, names)
    if kind == "repair":
        names = sorted(set(request.get("names") or []))
        if not names:
            raise RuntimeError("Select a package to repair")
        return renorm_maintenance.plan_package_repair(app, names)
    if kind == "clean":
        paths = sorted(set(request.get("paths") or []))
        plan = renorm_maintenance.plan_clean(app)
        return renorm_maintenance.select_clean(plan, paths)
    if kind == "upgrade":
        return renorm_managed.handoff_upgrade(
            app, request["source"], request["artifact_id"], mode="review",
            archives=request.get("archives"))
    raise RuntimeError(f"Unknown Manager operation: {kind}")


def plan_digest(plan):
    if plan.get("kind") == "upgrade" and "digest" in plan:
        return plan["digest"]
    if plan.get("kind") in ("install", "repair", "package-uninstall", "upgrade"):
        return renorm_install.plan_fingerprint(plan)
    return signature(plan)


def operation_problems(plan):
    problems = []
    for key in ("errors", "conflicts", "blockers", "blocked"):
        values = plan.get(key) or []
        if isinstance(values, str):
            values = [values]
        for value in values:
            text = str(value)
            if text and text not in problems:
                problems.append(text)
    return problems


_operation_problems = operation_problems


def operation_review_lines(plan):
    """Return shared presentation lines for one reviewed operation plan."""
    kind = plan.get("kind") if isinstance(plan, dict) else None
    if kind == "upgrade" and "lines" in plan:
        return plan["lines"]
    if kind in ("install", "repair", "package-uninstall", "upgrade", "first-install"):
        lines = []
        for role, text in renorm_install.plan_review_lines(plan):
            if role == "title":
                role = "section"
            lines.append((role, text))
        return lines
    if kind == "clean":
        lines = [("section", "Selected cleanup")]
        for item in plan.get("items") or []:
            state = "Blocked" if item.get("blocked") else "Remove"
            lines.append((
                "warning" if item.get("blocked") else "body",
                f"{state}: {Path(item['path']).name} | "
                f"{renorm_maintenance.clean_category_label(item)} | "
                f"{item.get('size', 0)} bytes | {item.get('description', '')}"))
        for notice in plan.get("notices") or ():
            lines.append(("hint", notice))
        if plan.get("blocked"):
            lines.append(("warning", "Blocked: " + str(plan["blocked"])))
        return lines
    return [("warning", "Unknown operation plan")]


def apply_operation(app, request, plan):
    problems = _operation_problems(plan)
    if problems:
        raise RuntimeError("; ".join(problems))
    kind = request.get("kind")
    if kind in ("install", "repair", "package-uninstall"):
        renorm_maintenance.print_package_plan(plan)
        renorm_install.apply_package_plan(app, plan)
        return
    if kind == "clean":
        renorm_maintenance.apply_clean(app, plan)
        return
    raise RuntimeError(f"Unknown Manager operation: {kind}")


APPLY_CHECKING = "Checking reviewed configuration and dependencies…"
APPLY_INSTALLING = "Installing or preparing dependency changes…"
APPLY_STAGING = "Staging and verifying the runtime…"
APPLY_MILESTONES = frozenset((APPLY_CHECKING, APPLY_INSTALLING, APPLY_STAGING))


def save_language_settings(app, changes, base_snapshot, *, workspace=None):
    """Save only automatic roles. Never mutate a running plan or accept package edits."""
    catalog = renorm_config.Catalog(app.ROOT)
    tools = set()
    for (key, role), value in changes.items():
        roles = catalog.automatic_components(key) if key in catalog.languages else {}
        if role not in roles or type(value) is not bool:
            raise ValueError("Expected an automatic language setting")
        tools.update(roles[role])
    with renorm_maintenance.locked(app):
        renorm_deps.require_current_schema(app)
        config, _, current = renorm_config.load_snapshot(app, catalog)
        if current != base_snapshot:
            raise ConfigChanged("Language settings changed in another session.")
        running = renorm_maintenance.activity(app)
        if running.get("unknown") or running.get("status") == "unknown":
            raise RuntimeError("Cannot verify running workspaces. Check Manager before retrying.")
        plan = renorm_plan.read(app) if workspace or renorm_maintenance._active(running) else None
        statuses = _bound_status(plan) if plan else switch_evidence(app, config, names=tools)
        problems = switch_tool_problems(catalog, platform_name(app), statuses)
        skipped = []
        for (key, role), value in changes.items():
            reason = problems.get(f"{key}.{role}")
            if reason:
                skipped.append(reason)
            else:
                config["languages"][key][role] = value
        if len(skipped) == len(changes):
            return skipped, [], False
        components = renorm_plan.editor_components(catalog, config, plan) if plan else None
        renorm_config.save(app, config)
        sessions = {name for name, state in running.get("workspace_states", {}).items()
                    if state["workspace_live"]}
        if workspace:
            sessions.add(workspace)

    # Do not hold the maintenance lock while waiting for editor RPC.
    failed = []
    if sessions:
        callback = "require('renorm.tools').apply_languages(_A)"
        expression = f"luaeval({json.dumps(callback)},{json.dumps(json.dumps(components))})"
        for name in sorted(sessions):
            try:
                if app.manager().editor(name, expression, timeout=3) == "1":
                    continue
            except (OSError, RuntimeError, sp.SubprocessError):
                pass
            failed.append(name)
    return skipped, failed, True


def save_configuration(app, config, *, dry_run=False, base_snapshot=_CURRENT_SNAPSHOT):
    """Unified CLI/Manager pure configuration save using the reviewed core."""
    catalog = renorm_config.Catalog(app.ROOT)
    normalized = catalog.normalized(config)
    plan = config_plan(app, normalized, base_snapshot=base_snapshot)
    plan["config"] = normalized
    return apply_config_plan(app, plan, dry_run)


def apply_config_plan(app, plan, dry_run=False, *, progress=False):
    """Validate and save complete v3 configuration only, under the lock."""
    renorm_deps.require_current_schema(app)
    catalog = renorm_config.Catalog(app.ROOT)
    config = catalog.normalized(plan.get("config"))
    expected_base = plan.get("base")
    if expected_base is not None and not re.fullmatch(r"[0-9a-f]{64}", str(expected_base)):
        raise RuntimeError("Invalid Manager plan snapshot")
    with renorm_maintenance.locked(app):
        current = renorm_config.snapshot(app)
        if snapshot_digest(current) != expected_base:
            raise ConfigChanged("Configuration changed in another session.")
        old_config = renorm_config.load(app, catalog)
        if old_config == config:
            if dry_run:
                print("No configuration changes.")
            return 0
        running = renorm_maintenance.activity(app)
        if renorm_maintenance._active(running):
            raise RuntimeError(
                "Close running RenormTerm work before changing configuration: "
                + renorm_maintenance._activity_message(running))
        reviewed_digest = plan.get("digest")
        if not reviewed_digest:
            raise RuntimeError("Missing reviewed configuration plan")
        python = _config_python(app, old_config, config)
        warnings = provider_change_warnings(app, old_config, config, catalog)
        actual = signature(_config_digest_data(config, expected_base, python, warnings))
        if reviewed_digest != actual:
            raise PlanChanged(
                "The configuration or its Python validation changed. "
                "Review it again before applying.")
        if dry_run:
            print("No configuration changes." if old_config == config else
                  "Save complete configuration only; no package changes.")
            return 0
        renorm_config.save(app, config)
        return 0


def apply_request(app, value):
    """Recompute a reviewed operation under the lock, then apply the same plan."""
    request = value.get("request") if isinstance(value, dict) else None
    if not isinstance(request, dict):
        raise RuntimeError("Invalid Manager operation")
    expected = value.get("expect")
    if request.get("kind") == "upgrade":
        if not renorm_deployment.digest(expected):
            raise PlanChanged("Review the upgrade before applying.")
        return renorm_managed.handoff_upgrade(
            app, request["source"], request["artifact_id"], mode="apply",
            expected=expected, archives=request.get("archives"))
    plan = build_operation_plan(app, request)
    actual = plan_digest(plan)
    if expected != actual:
        raise PlanChanged("The operation plan changed. Review it again before applying.")
    problems = _operation_problems(plan)
    if problems:
        raise RuntimeError("; ".join(problems))
    with renorm_maintenance.locked(app, recover=request.get("kind") != "clean"):
        locked_plan = build_operation_plan(app, request)
        if plan_digest(locked_plan) != actual:
            raise PlanChanged("The operation plan changed. Review it again before applying.")
        problems = _operation_problems(locked_plan)
        if problems:
            raise RuntimeError("; ".join(problems))
        apply_operation(app, request, locked_plan)


def _safe_plan_file(app, path):
    path = Path(path)
    if path.is_symlink():
        raise RuntimeError("Unsafe Manager plan file")
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_size > PLAN_LIMIT):
        raise RuntimeError("Unsafe Manager plan file")
    if not path.resolve().is_relative_to(Path(app.STATE).resolve()):
        raise RuntimeError("Manager plan file is outside the state directory")
    return path


def load_plan(app, path):
    path = _safe_plan_file(app, path)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise RuntimeError(f"Invalid Manager plan: {error}") from error
    finally:
        try:
            path.unlink()
        except OSError:
            pass
    if not isinstance(data, dict) or data.get("version") != PLAN_VERSION:
        raise RuntimeError("Invalid Manager plan")
    if data.get("kind") == "config":
        if not isinstance(data.get("config"), dict):
            raise RuntimeError("Invalid Manager configuration plan")
        if not isinstance(data.get("digest"), str) or not re.fullmatch(r"[0-9a-f]{64}", data["digest"]):
            raise RuntimeError("Invalid Manager plan digest")
        return data
    if not isinstance(data.get("request"), dict):
        raise RuntimeError("Invalid Manager operation plan")
    if not isinstance(data.get("expect"), str) or not re.fullmatch(r"[0-9a-f]{64}", data["expect"]):
        raise RuntimeError("Invalid Manager operation digest")
    return data


def write_plan(app, value):
    app.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", prefix=".renorm-manager-", suffix=".json",
                                     dir=app.STATE, delete=False) as staged:
        path = Path(staged.name)
        try:
            os.fchmod(staged.fileno(), 0o600)
            staged.write(json.dumps(value, indent=2) + "\n")
            staged.flush()
            os.fsync(staged.fileno())
        except BaseException:
            path.unlink(missing_ok=True)
            raise
    return path
