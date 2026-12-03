"""RenormTerm Manager entry, workspace lifecycle and reviewed operations.

The curses interface lives in ``renorm_manager_ui``.  This module keeps the
parts that must also work without a terminal: opening or focusing the Manager
pane, validating a reviewed plan, and applying it through the same service
layer as the CLI.
"""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import difflib
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess as sp
import sys
import tempfile
import time
from types import SimpleNamespace

import renorm_config
import renorm_deps
import renorm_maintenance

MANAGER_TITLE = "RenormTerm Manager"
MANAGER_ARGUMENT = "_manager"
PLAN_VERSION = 1
PLAN_CHANGED = 12
CONFIG_CHANGED = 13
PLAN_LIMIT = 512 * 1024
SESSION_ENV = "RENORM_MANAGER_SESSION"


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


def manager_store(app):
    store = app.manager().store
    app.manager().private(store)
    return store


@contextmanager
def file_lock(path, *, blocking=True):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise RuntimeError(f"Unsafe Manager lock: {path}")
        operation = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        try:
            fcntl.flock(fd, operation)
        except BlockingIOError:
            raise RuntimeError("RenormTerm Manager is already open in this workspace")
        yield fd
    finally:
        os.close(fd)


def record_path(app, session=None):
    store = manager_store(app)
    if not session:
        return store / "manager.json"
    tag = hashlib.sha256(session.encode()).hexdigest()[:16]
    return store / f"manager-{tag}.json"


def read_record(app, session=None):
    path = record_path(app, session)
    try:
        if path.is_symlink():
            return None
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > 8192):
            return None
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("pid"), int) or not isinstance(data.get("started"), (int, float)):
        return None
    if not isinstance(data.get("session"), str) or not isinstance(data.get("pane"), str):
        return None
    if session is not None and data.get("session") != session:
        return None
    return data


def process_live(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def clear_record(app, pid=None, session=None):
    path = record_path(app, session)
    data = read_record(app, session)
    try:
        if data is None or (pid is not None and data.get("pid") != pid):
            return
        path.unlink()
    except FileNotFoundError:
        pass


def write_record(app, session, pane):
    data = {
        "version": 1,
        "pid": os.getpid(),
        "started": time.time(),
        "session": session,
        "pane": pane,
        "revision": revision(app),
    }
    app.manager().write_file(record_path(app, session),
                             json.dumps(data, indent=2) + "\n")


def stale_record(app, session=None):
    data = read_record(app, session)
    if data is None:
        return None
    if not process_live(data["pid"]):
        clear_record(app, data["pid"], session)
        return None
    return data


def revision(app):
    """Return the checked-out revision summary without failing outside git."""
    try:
        result = sp.run(["git", "-C", str(app.ROOT), "describe", "--tags", "--always", "--dirty"],
                        capture_output=True, text=True, timeout=3)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except (OSError, sp.SubprocessError):
        pass
    try:
        return app.manifest().get("revision", "unrecorded")[:12]
    except (OSError, ValueError, RuntimeError, AttributeError):
        return "unrecorded"


def branch(app):
    try:
        result = sp.run(["git", "-C", str(app.ROOT), "branch", "--show-current"],
                        capture_output=True, text=True, timeout=3)
        return result.stdout.strip() or None
    except (OSError, sp.SubprocessError):
        return None


def terminal_parts(pane):
    command = pane.get("terminal_command") or ""
    if not command:
        return []
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def is_manager_pane(pane):
    """Match the exact internal argument, not a title or a substring."""
    if pane.get("is_plugin") or pane.get("exited"):
        return False
    parts = terminal_parts(pane)
    if MANAGER_ARGUMENT not in parts:
        return False
    return any(Path(part).name == "renorm" or part.endswith("/bin/renorm") for part in parts)


def manager_pane(panes, record=None):
    candidates = [pane for pane in panes or [] if is_manager_pane(pane)]
    if not candidates:
        return None
    if record:
        for pane in candidates:
            if pane_id(pane) == record.get("pane"):
                return pane
    return candidates[0]


def pane_id(pane):
    value = pane.get("pane_id")
    if value:
        return str(value)
    identifier = pane.get("id")
    if identifier is None:
        return None
    return f"plugin_{identifier}" if pane.get("is_plugin") else f"terminal_{identifier}"


def pane_is_focused(pane):
    return bool(pane.get("is_focused"))


def parse_clients(output):
    clients = []
    lines = (output or "").strip().splitlines()
    for line in lines[1:] if lines and "CLIENT_ID" in lines[0].upper() else lines:
        match = re.match(r"^\s*\*?\s*(\d+)\*?\s+(terminal_\d+|plugin_\d+)\b", line)
        if match:
            clients.append({"client": match[1], "pane": match[2]})
    return clients


def origin_pane():
    return (os.environ.get("ZELLIJ_ORIGIN_PANE_ID")
            or (f"terminal_{os.environ['ZELLIJ_PANE_ID']}"
                if os.environ.get("ZELLIJ_PANE_ID") else None))


def _run_zellij(manager, session, *arguments):
    if session:
        arguments = ("--session", session) + arguments
    return manager.zellij(*arguments)


def show_floating(manager, session):
    try:
        _run_zellij(manager, session, "action", "show-floating-panes")
    except (OSError, RuntimeError, sp.SubprocessError):
        pass


def focus_manager(manager, session, pane):
    """Focus a Manager pane for the originating client and verify the result."""
    show_floating(manager, session)
    target = pane_id(pane)
    if not target:
        return False
    origin = origin_pane()
    clients = []
    try:
        result = _run_zellij(manager, session, "action", "list-clients")
        if result.returncode == 0:
            clients = parse_clients(result.stdout)
    except (OSError, RuntimeError, sp.SubprocessError):
        clients = []
    selected = [entry for entry in clients if origin and entry["pane"] == origin]
    if not selected and len(clients) == 1:
        selected = clients
    if selected:
        for entry in selected:
            try:
                _run_zellij(manager, session, "pipe", "--name", "renorm-focus-pane",
                            "--args", "client=" + entry["client"], "--", target)
            except (OSError, RuntimeError, sp.SubprocessError):
                pass
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            try:
                result = _run_zellij(manager, session, "action", "list-clients")
                current = parse_clients(result.stdout) if result.returncode == 0 else []
            except (OSError, RuntimeError, sp.SubprocessError):
                current = []
            if selected and all(any(row["client"] == entry["client"] and row["pane"] == target
                                    for row in current) for entry in selected):
                return True
            time.sleep(0.05)
    try:
        result = _run_zellij(manager, session, "action", "focus-pane-id", target)
        focused = result.returncode == 0
    except (OSError, RuntimeError, sp.SubprocessError):
        focused = False
    if not focused:
        return False
    # The CLI focus action is the reliable cross-client fallback. Confirm that
    # the target still exists and is no longer reported as exited.
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        panes = manager.panes(session) or []
        existing = next((row for row in panes if pane_id(row) == target), None)
        if existing is not None:
            if pane_is_focused(existing):
                return True
            try:
                listed = _run_zellij(manager, session, "action", "list-clients")
                current = parse_clients(listed.stdout) if listed.returncode == 0 else []
            except (OSError, RuntimeError, sp.SubprocessError):
                current = []
            if any(row["pane"] == target for row in current):
                return True
        time.sleep(0.05)
    return False


def workspace_path(app, session):
    manager = app.manager()
    with manager.locked() as data:
        record = data["workspaces"].get(session)
        if not record:
            raise RuntimeError(f"Unknown workspace: {session}")
        return Path(record["path"])


def open_workspace(app, session=None):
    """Open exactly one floating Manager pane in the current workspace."""
    manager = app.manager()
    session = session or manager.origin()
    if not session:
        raise RuntimeError("RenormTerm Manager can only open a pane inside a RenormTerm workspace")
    manager.private(manager.store)
    with file_lock(manager.store / "manager-open.lock"):
        panes = manager.panes(session)
        if panes is None:
            raise RuntimeError(f"Could not query workspace: {session}")
        existing = manager_pane(panes, stale_record(app, session))
        if existing is not None:
            if focus_manager(manager, session, existing):
                return 0
            raise RuntimeError("The existing RenormTerm Manager pane could not be focused")
        record = stale_record(app, session)
        if record and record.get("pane") not in {pane_id(pane) for pane in panes}:
            clear_record(app, session=session)
        cwd = workspace_path(app, session)
        try:
            result = _run_zellij(
                manager, session, "action", "new-pane", "--floating",
                "--width", "100%", "--height", "100%", "--close-on-exit",
                "--name", MANAGER_TITLE, "--no-focus", "--cwd", str(cwd),
                "--", str(Path(app.ROOT) / "bin/renorm"), MANAGER_ARGUMENT)
        except (OSError, sp.SubprocessError) as error:
            raise RuntimeError(f"Could not open RenormTerm Manager: {error}") from error
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "Could not open RenormTerm Manager")
        created = None
        for token in result.stdout.split():
            if re.fullmatch(r"terminal_\d+", token):
                created = token
                break
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            panes = manager.panes(session) or []
            existing = manager_pane(panes, {"pane": created} if created else None)
            if existing is not None:
                break
            time.sleep(0.05)
        if existing is None:
            raise RuntimeError("The RenormTerm Manager pane was not created")
        if not focus_manager(manager, session, existing):
            raise RuntimeError("RenormTerm Manager opened, but its pane could not be focused")
        return 0


def run_manage(app, direct=False):
    if not sys.stdin.isatty():
        raise RuntimeError("A terminal is required for RenormTerm Manager")
    if direct:
        return run_ui(app)
    session = app.manager().origin()
    if session:
        return open_workspace(app, session)
    return run_ui(app)


def run_ui(app):
    from renorm_manager_ui import ManagerUI
    return ManagerUI(app).run()


# ---------------------------------------------------------------------------
# Reviewed plans
# ---------------------------------------------------------------------------


def config_install_options(app, config, prune_unused_private, dry_run, full_scan=True):
    return SimpleNamespace(
        config_data=json.loads(json.dumps(config)),
        update=False, local=False, dry_run=dry_run, archives=None,
        mode=None, dep=[], preset=config.get("preset", "custom"),
        feature=[], language=[], component=[], pilot=False,
        prune_unused_private=bool(prune_unused_private),
        full_scan=full_scan, manager_apply=True,
    )


def capture_install(app, options):
    output = io.StringIO()
    with redirect_stdout(output), redirect_stderr(output):
        renorm_maintenance.install(app, options)
    return "\n".join(line.rstrip() for line in output.getvalue().splitlines()).strip()


def _config_python(app, base, config):
    selection = config.get("python", {"mode": "auto", "path": None})
    if selection == (base or {}).get("python"):
        return None
    value = "auto" if selection.get("mode", "auto") == "auto" else selection["path"]
    info = renorm_maintenance.set_python(app, value, dry_run=True)["interpreter"]
    return {"interpreter": info, "identity": renorm_deps.signature(Path(info["path"]))}


def config_plan(app, config, prune_unused_private=False):
    """Return the real dry-run plan for display in Review."""
    options = config_install_options(app, config, prune_unused_private, True)
    options.review_observation = True
    base = renorm_config.load(app, renorm_config.Catalog(app.ROOT))
    noop = base == config and not prune_unused_private
    output = "No configuration changes." if noop else capture_install(app, options)
    reviewed = renorm_maintenance._install_signature(options)
    python = None if noop else _config_python(app, base, config)
    return {"kind": "config", "output": output,
            "digest": signature(dict(reviewed, noop=noop, python=python)),
            "python": (python or {}).get("interpreter"),
            "prune_unused_private": bool(prune_unused_private),
            "providers": reviewed["providers"], "paths": reviewed["paths"],
            "blockers": reviewed["blockers"], "clangd": reviewed.get("clangd")}

def build_operation_plan(app, request):
    kind = request.get("kind")
    if kind == "update":
        plan = json.loads(json.dumps(renorm_maintenance.plan_update(app)))
        for blocker in renorm_maintenance.locked_update_blockers(app):
            if blocker not in plan.setdefault("blocked", []):
                plan["blocked"].append(blocker)
        only = sorted(set(request.get("only") or []))
        available = set(plan["refresh_private"]) | set(plan["refresh_shared"])
        unknown = set(only) - available
        if unknown:
            raise RuntimeError("Cannot update: " + ", ".join(sorted(unknown)))
        if not only and not plan.get("plugins_sync"):
            raise RuntimeError("Select at least one update")
        plan["refresh_private"] = [name for name in plan["refresh_private"] if name in only]
        plan["refresh_shared"] = [name for name in plan["refresh_shared"] if name in only]
        plan["selected"] = only
        return plan
    if kind == "migration":
        targets = dict(request.get("targets") or {})
        if not targets:
            raise RuntimeError("Select at least one dependency to migrate")
        return renorm_maintenance.plan_migration(app, targets)
    if kind == "relocation":
        names = sorted(set(request.get("names") or []))
        plan = renorm_maintenance.plan_shared_relocation(app, names)
        return plan
    if kind == "package-uninstall":
        snapshot = renorm_config.snapshot(app)
        if snapshot_digest(snapshot) != request.get("base"):
            raise RuntimeError("Configuration changed in another session; reload before uninstalling")
        if request.get("config") is not None:
            catalog = renorm_config.Catalog(app.ROOT)
            base, _source = renorm_config.load_or_migrate(app, catalog)
            if catalog.normalized(request["config"]) != base:
                raise RuntimeError("Apply or undo staged changes before removing packages")
        if request.get("switch") and not request.get("installation"):
            raise RuntimeError("Select the installation to remove before choosing a replacement")
        return renorm_maintenance.plan_package_uninstall(
            app, request.get("name"), switch=request.get("switch"),
            installation=request.get("installation"))
    if kind == "repair":
        names = sorted(set(request.get("names") or []))
        return renorm_maintenance.plan_package_repair(
            app, names, config=request.get("config"))
    if kind == "clean":
        paths = sorted(set(request.get("paths") or []))
        plan = renorm_maintenance.plan_clean(app)
        return renorm_maintenance.select_clean(plan, paths)
    if kind == "uninstall":
        remove = set(request.get("remove") or ())
        if {"runtime", "config"} & remove:
            raise RuntimeError("Run the full uninstall from an external terminal. "
                               "RenormTerm Manager cannot remove the runtime or configuration "
                               "it is currently using.")
        return renorm_maintenance.plan_uninstall(
            app, remove=remove, keep=set(request.get("keep") or ()),
            remove_shared=request.get("remove_shared") or (), confirm_shared=True)
    raise RuntimeError(f"Unknown Manager operation: {kind}")


def plan_digest(plan):
    if plan.get("kind") == "package-uninstall" and plan.get("installation") and plan.get("install_signature"):
        return signature({key: value for key, value in plan.items()
                          if key != "plan_output"})
    return signature(plan)


def update_options(app):
    hook = getattr(app, "HOOK", b"")
    path = Path(app.HOME) / ".bashrc"
    try:
        pilot = not path.is_file() or hook not in path.read_bytes()
    except OSError:
        pilot = True
    return SimpleNamespace(update=True, local=False, dry_run=False, archives=None,
                           pilot=pilot, prune_unused_private=False)


def _operation_problems(plan):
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


def apply_operation(app, request, plan):
    problems = _operation_problems(plan)
    if problems:
        raise RuntimeError("; ".join(problems))
    kind = request.get("kind")
    if kind == "update":
        blockers = renorm_maintenance.locked_update_blockers(app)
        if blockers:
            raise RuntimeError(blockers[0])
        renorm_maintenance.update(app, update_options(app), plan=plan,
                                  only=request.get("only"))
        return
    if kind == "migration":
        if plan.get("errors"):
            raise RuntimeError("; ".join(plan["errors"]))
        renorm_maintenance.print_migration(plan)
        renorm_maintenance.apply_migration(app, plan)
        return
    if kind == "relocation":
        if plan.get("errors"):
            raise RuntimeError("; ".join(plan["errors"]))
        renorm_maintenance.print_shared_relocation(plan)
        renorm_maintenance.apply_shared_relocation(app, plan)
        return
    if kind == "package-uninstall":
        renorm_maintenance.print_package_uninstall(plan)
        renorm_maintenance.apply_package_uninstall(app, plan)
        return
    if kind == "repair":
        renorm_maintenance.print_package_repair(plan)
        renorm_maintenance.apply_package_repair(app, plan)
        return
    if kind == "clean":
        renorm_maintenance.apply_clean(app, plan)
        return
    if kind == "uninstall":
        if plan.get("blockers"):
            raise RuntimeError("; ".join(plan["blockers"]))
        renorm_maintenance.print_uninstall(plan, dry_run=False)
        renorm_maintenance.apply_uninstall(app, plan, dry_run=False, confirm_shared=True)
        return
    raise RuntimeError(f"Unknown Manager operation: {kind}")


APPLY_CHECKING = "Checking reviewed configuration and dependencies…"
APPLY_INSTALLING = "Installing or preparing dependency changes…"
APPLY_STAGING = "Staging and verifying the runtime…"
APPLY_MILESTONES = frozenset((APPLY_CHECKING, APPLY_INSTALLING, APPLY_STAGING))


def apply_config_plan(app, plan, dry_run=False, *, progress=False):
    """Validate and apply a staged configuration with plan comparison."""
    catalog = renorm_config.Catalog(app.ROOT)
    config = catalog.normalized(plan.get("config"))
    expected_base = plan.get("base")
    if expected_base is not None and not re.fullmatch(r"[0-9a-f]{64}", str(expected_base)):
        raise RuntimeError("Invalid Manager plan snapshot")
    prune = bool(plan.get("prune_unused_private"))
    with renorm_maintenance.locked(app):
        current = renorm_config.snapshot(app)
        if snapshot_digest(current) != expected_base:
            raise ConfigChanged("Configuration changed in another session.")
        reviewed = plan.get("output")
        reviewed_digest = plan.get("digest")
        if not reviewed_digest:
            raise RuntimeError("Missing reviewed install plan")
        options = config_install_options(app, config, prune, True)
        old_config = renorm_config.load(app, catalog)
        noop = old_config == config and not prune
        if noop:
            if dry_run:
                print("No configuration changes.")
            return 0
        if progress and not dry_run:
            print(APPLY_CHECKING, flush=True)
        actual = capture_install(app, options)
        execution = renorm_maintenance._install_signature(options)
        python = _config_python(app, old_config, config)
        if reviewed_digest != signature(dict(execution, noop=False, python=python)):
            raise PlanChanged(changed_output(reviewed or "", actual))
        clangd = execution.get("clangd")
        if plan.get("clangd") != clangd:
            raise PlanChanged("The reviewed clangd executable changed. Review it again before applying.")
        blockers = execution["blockers"]
        if blockers:
            raise RuntimeError("Dependencies need attention: " + "; ".join(blockers))
        if dry_run:
            print(actual)
            return 0
        python_record = python["interpreter"]["path"] if python else None
        options = config_install_options(app, config, prune, False)
        options.expected_config = current
        options.python_record = python_record
        options.reviewed_clangd = clangd
        options.reviewed_signature = execution
        options.manager_progress = progress
        renorm_maintenance.install(app, options)
        return 0


def changed_output(reviewed, actual):
    lines = list(difflib.unified_diff(reviewed.splitlines(), actual.splitlines(),
                                      fromfile="reviewed", tofile="actual", lineterm=""))
    return "The operation plan changed. Review it again before applying.\n" + "\n".join(lines[:80])


def apply_request(app, value):
    """Recompute a reviewed operation under the lock, then apply the same plan."""
    request = value.get("request") if isinstance(value, dict) else None
    if not isinstance(request, dict):
        raise RuntimeError("Invalid Manager operation")
    expected = value.get("expect")
    plan = build_operation_plan(app, request)
    actual = plan_digest(plan)
    if expected != actual:
        raise PlanChanged("The operation plan changed. Review it again before applying.")
    problems = _operation_problems(plan)
    if problems:
        raise RuntimeError("; ".join(problems))
    with renorm_maintenance.locked(app):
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
        if not isinstance(data.get("prune_unused_private"), bool):
            raise RuntimeError("Invalid Manager cleanup plan")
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


def run_plan(app, value):
    path = write_plan(app, value)
    try:
        return sp.run(renorm_argv(app, "_manager-run", str(path)),
                      stdin=sp.DEVNULL, check=False).returncode
    finally:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
