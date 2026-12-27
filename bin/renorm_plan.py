"""The single global execution plan shared by all active workspaces.

The plan is a disposable runtime artifact written under the maintenance lock
when the first protected runtime starts. While protected activity exists it is
the only source for targets and capabilities. Live editor preferences may
change which of those capabilities are used, never the bindings themselves.
"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

import renorm_activity
import renorm_config
import renorm_deps
import renorm_private
import renorm_validation

PLAN_FILE = "execution-plan.json"
FIELDS = frozenset((
    "schema", "platform", "tools", "commands", "aliases", "features",
    "components", "configured_features", "configured_components", "reasons",
))


class PlanError(RuntimeError):
    """The global execution plan is missing, unsafe, corrupt or incompatible."""


def plan_path(app):
    return Path(app.STATE) / PLAN_FILE


def commands_dir(app):
    return Path(app.STATE) / renorm_deps.COMMANDS_DIR


def _incompatible(path, error):
    return PlanError(
        f"Execution plan at {path} is incompatible or unreadable: {error}. "
        "Close all protected RenormTerm runtimes before restoring or recreating it.")


def _read_json(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise _incompatible(path, error) from error
    if path.is_symlink() or not os.path.isfile(path):
        raise PlanError(f"Unsafe execution plan path: {path}")
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise PlanError(f"Unsafe execution plan ownership or permissions: {path}")
    try:
        return json.loads(path.read_text())
    except (OSError, UnicodeError, ValueError) as error:
        raise _incompatible(path, error) from error


def _valid_abs(value):
    return isinstance(value, str) and value.startswith("/")


def _validate_entry(entry, name, directory, path):
    if (not isinstance(entry, dict) or set(entry) != {"target", "entry"}
            or not _valid_abs(entry.get("target"))
            or not _valid_abs(entry.get("entry"))):
        raise _incompatible(path, f"invalid command entry {name}")
    if Path(entry["entry"]) != directory / name:
        raise _incompatible(path, f"command entry is outside its runtime directory: {name}")


def validate_plan(value, path, directory):
    if not isinstance(value, dict) or set(value) != FIELDS:
        raise _incompatible(path, "invalid top-level fields")
    if value.get("schema") != renorm_deps.DEPENDENCY_SCHEMA_VERSION:
        raise _incompatible(path, f"unsupported schema {value.get('schema')!r}")
    if value.get("platform") not in ("darwin", "linux"):
        raise _incompatible(path, "invalid platform")
    for key in ("tools", "commands", "aliases", "features", "components",
                "configured_features", "configured_components", "reasons"):
        if not isinstance(value.get(key), dict):
            raise _incompatible(path, f"{key} must be an object")
    for name, tool in value["tools"].items():
        fields = {"available", "provider", "source", "backend", "target",
                  "command", "aliases", "error", "identity"}
        if not isinstance(tool, dict) or set(tool) != fields:
            raise _incompatible(path, f"invalid tool record {name}")
        if type(tool["available"]) is not bool:
            raise _incompatible(path, f"invalid availability for {name}")
        if tool["provider"] not in ("private", "shared"):
            raise _incompatible(path, f"invalid provider for {name}")
        if tool["available"]:
            if (not _valid_abs(tool["target"]) or not _valid_abs(tool["command"])
                    or not isinstance(tool["aliases"], list)
                    or not all(isinstance(alias, str) for alias in tool["aliases"])
                    or not isinstance(tool["identity"], str)
                    or not tool["identity"]):
                raise _incompatible(path, f"invalid available tool record {name}")
        elif (tool["target"] is not None or tool["command"] is not None
              or tool["aliases"] or tool["identity"] is not None):
            raise _incompatible(path, f"invalid unavailable tool record {name}")
        if not isinstance(tool["error"], str):
            raise _incompatible(path, f"invalid error for {name}")
        if tool["available"]:
            command = value["commands"].get(name)
            _validate_entry(command, name, directory, path)
            if Path(tool["command"]) != directory / name or command["target"] != tool["target"]:
                raise _incompatible(path, f"tool command mismatch for {name}")
        elif name in value["commands"]:
            raise _incompatible(path, f"unavailable tool has a command: {name}")
    for name, entry in value["commands"].items():
        if name not in value["tools"]:
            raise _incompatible(path, f"command has no tool record: {name}")
        _validate_entry(entry, name, directory, path)
        if not value["tools"][name]["available"]:
            raise _incompatible(path, f"command for unavailable tool: {name}")
    for alias, entry in value["aliases"].items():
        if not isinstance(alias, str) or not alias:
            raise _incompatible(path, "invalid alias name")
        _validate_entry(entry, alias, directory, path)
    for section in ("features", "configured_features"):
        if not all(isinstance(key, str) and type(item) is bool
                   for key, item in value[section].items()):
            raise _incompatible(path, f"invalid {section}")
    for section in ("components", "configured_components"):
        for language, roles in value[section].items():
            if (not isinstance(language, str) or not isinstance(roles, dict)
                    or not all(isinstance(role, str) and type(flag) is bool
                               for role, flag in roles.items())):
                raise _incompatible(path, f"invalid {section}")
    if not all(isinstance(key, str) and isinstance(item, str)
               for key, item in value["reasons"].items()):
        raise _incompatible(path, "invalid reasons")
    return value


def load_plan(app):
    """Read and structurally validate the current global plan; None if absent."""
    path = plan_path(app)
    value = _read_json(path)
    if value is None:
        return None
    plan = validate_plan(value, path, commands_dir(app))
    if plan["platform"] != ("darwin" if app.host.DARWIN else "linux"):
        raise _incompatible(path, "plan belongs to another platform")
    return plan


def generate(app, *, recheck=False):
    """Compute a fresh plan from current facts without writing any state."""
    catalog = renorm_config.Catalog(app.ROOT)
    config, _source = renorm_config.load_or_default(app, catalog, "darwin" if app.host.DARWIN else "linux")
    platform = "darwin" if app.host.DARWIN else "linux"
    deps = renorm_deps.Dependencies(app)
    directory = commands_dir(app)
    tools = {}
    commands = {}
    aliases = {}
    reasons = {}
    names = sorted(renorm_deps.platform_tools(catalog.tool_names()))
    with deps.observation():
        renorm_deps.require_current_schema(app, deps=deps)
        decisions = {name: deps.resolve(name, config, probe=True, recheck=recheck)
                     for name in names}
        results = {
            name: {"ok": decision["status"] == "compatible" and decision.get("target") is not None,
                   "error": decision.get("error") or ""}
            for name, decision in decisions.items()
        }
        renorm_validation.check_mason_runtimes(catalog, results)
        for name, decision in decisions.items():
            provider = deps.configured_policy(config, name)
            if not results[name]["ok"]:
                error = results[name]["error"] or "configured Provider is unavailable"
                tools[name] = {
                    "available": False, "provider": provider,
                    "source": None, "backend": None, "target": None,
                    "command": None, "aliases": [], "error": str(error),
                    "identity": None,
                }
                reasons[name] = str(error)
                continue
            target = Path(decision["target"])
            target_text = str(target.absolute())
            try:
                origin = deps.origin(name, target)
                backend = deps.backend(name, target, origin)
                source = deps.source(name, target, origin)
            except (OSError, RuntimeError, ValueError):
                origin, backend, source = provider, "External", provider
            identity = None
            if provider == "private":
                record = renorm_private.record(app, name, deps.private_records())
                if record:
                    identity = "|".join((
                        "private", str(record.get("backend")), str(record.get("location")),
                        str(record.get("version")), str(record.get("pin"))))
            if identity is None:
                identity = f"{source}:{target_text}"
            command_name = name
            entry = directory / command_name
            commands[command_name] = {"target": target_text, "entry": str(entry)}
            tool_aliases = []
            if name in deps.mason:
                for alias, alias_target in sorted(renorm_deps.mason_wrapper_aliases(
                        deps, {name: deps.encode(target)}, app.RUNTIME_DATA).items()):
                    if alias == command_name or alias in aliases:
                        continue
                    alias_path = Path(alias_target)
                    if not alias_path.is_absolute():
                        alias_path = app.RUNTIME_DATA / alias_path
                    aliases[alias] = {"target": str(alias_path.absolute()),
                                      "entry": str(directory / alias)}
                    tool_aliases.append(alias)
            tools[name] = {
                "available": True, "provider": provider, "source": source,
                "backend": backend, "target": target_text,
                "command": str(entry), "aliases": tool_aliases,
                "error": "", "identity": identity,
            }
    features, components, _unavailable = renorm_validation.feature_status(
        catalog, config, results, platform)
    plan = {
        "schema": renorm_deps.DEPENDENCY_SCHEMA_VERSION,
        "platform": platform,
        "tools": tools,
        "commands": commands,
        "aliases": aliases,
        "features": features,
        "components": components,
        "configured_features": dict(config["features"]),
        "configured_components": {key: dict(value)
                                  for key, value in config["languages"].items()},
        "reasons": reasons,
    }
    validate_plan(plan, plan_path(app), directory)
    return plan


def _write_wrapper(path, name, target):
    path.write_text(renorm_deps.command_script(name, target))
    os.chmod(path, 0o755)


def materialize(app, plan):
    """Publish wrappers and the plan atomically under the maintenance lock."""
    state = Path(app.STATE)
    if state.is_symlink():
        raise PlanError(f"Unsafe state directory for execution plan: {state}")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = commands_dir(app)
    if os.path.lexists(directory) and (directory.is_symlink() or not directory.is_dir()):
        raise PlanError(f"Unsafe execution command directory: {directory}")
    staged = Path(tempfile.mkdtemp(prefix=".plan-commands-", dir=state))
    os.chmod(staged, 0o700)
    try:
        for name in list(plan["commands"]) + list(plan["aliases"]):
            entry = plan["commands"].get(name) or plan["aliases"][name]
            _write_wrapper(staged / name, name, entry["target"])
        if directory.exists():
            shutil.rmtree(directory)
        staged.rename(directory)
        staged = None
    finally:
        if staged is not None and staged.exists():
            shutil.rmtree(staged)
    data = json.dumps(plan, indent=2, sort_keys=True) + "\n"
    path = plan_path(app)
    if path.is_symlink():
        raise PlanError(f"Unsafe execution plan path: {path}")
    with tempfile.NamedTemporaryFile(mode="w", dir=state, prefix=".renorm-plan-",
                                     delete=False) as staged_plan:
        temporary = Path(staged_plan.name)
        try:
            staged_plan.write(data)
            os.fchmod(staged_plan.fileno(), 0o600)
            staged_plan.flush()
            os.fsync(staged_plan.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return plan


def ensure(app, *, command=None, recheck=False):
    """Return the active plan; generate one only when confirmed idle."""
    running = renorm_activity.activity(app)
    status = running.get("status")
    if status == renorm_activity.UNKNOWN:
        raise PlanError(
            "Cannot confirm that protected RenormTerm runtimes are idle, so the "
            "global execution plan cannot be validated or regenerated: "
            + renorm_activity.activity_message(running))
    if status == renorm_activity.ACTIVE:
        try:
            plan = load_plan(app)
        except PlanError as error:
            raise PlanError(
                "Protected RenormTerm runtimes are active but the global execution "
                "plan is missing, corrupt or incompatible; close all protected "
                f"runtimes before starting another: {error}") from error
        if plan is None:
            raise PlanError(
                "Protected RenormTerm runtimes are active but the global execution "
                "plan is missing; close all protected runtimes before starting another")
    else:
        plan = generate(app, recheck=recheck)
    if command:
        required = ({"nvim"} if command == "browse" else
                    renorm_deps.platform_tools(renorm_config.Catalog(app.ROOT).core))
        missing = [f"{name}: {plan['reasons'].get(name) or 'missing from plan'}"
                   for name in sorted(required)
                   if not plan["tools"].get(name, {}).get("available")]
        if missing:
            raise PlanError("Unavailable dependencies: " + "; ".join(missing))
    if status == renorm_activity.INACTIVE:
        materialize(app, plan)
    return plan


def read(app):
    """Read the active plan for a runtime consumer without re-resolving."""
    try:
        plan = load_plan(app)
    except PlanError:
        raise
    if plan is None:
        raise PlanError("Global execution plan is unavailable")
    return plan


def editor_components(catalog, config, plan):
    """Apply only automatic language preferences to the fixed, validated tool set."""
    languages = {key: dict(values) for key, values in plan["configured_components"].items()}
    for key in catalog.languages:
        for role in catalog.automatic_components(key):
            languages[key][role] = config["languages"][key][role]
    if languages == plan["configured_components"]:
        return plan["components"]
    evidence = {name: {"ok": tool["available"]} for name, tool in plan["tools"].items()}
    _, components, _ = renorm_validation.feature_status(
        catalog, {"languages": languages, "features": plan["configured_features"]},
        evidence, plan["platform"])
    return components


def command(app, name):
    plan = read(app)
    tool = plan["tools"].get(name)
    path = None
    if tool and tool["available"]:
        path = tool["command"]
    if path is None and name in plan["commands"]:
        path = plan["commands"][name]["entry"]
    if path is None and name in plan["aliases"]:
        path = plan["aliases"][name]["entry"]
    if not path:
        error = (plan["reasons"].get(name)
                 or "the command is not available in the global execution plan")
        raise RuntimeError(f"{name} is unavailable from the execution plan: {error}")
    entry = Path(path)
    if entry.is_symlink() or not entry.is_file() or not os.access(entry, os.X_OK):
        raise RuntimeError(f"{name} execution entry is missing or unsafe: {entry}")
    return str(entry)
