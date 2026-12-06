"""Native Ubuntu reclamation checks and post-activation receipt management."""

from contextlib import suppress
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
import selectors
import shlex
import shutil
import signal
import subprocess
import sys
import time


PROGRESS = "\x1e"


def eventually(description, probe, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := probe():
            return result
        time.sleep(.06)
    raise AssertionError(description)


def terminal_status(manager, identifier):
    live = manager.live()
    return manager.working(identifier, live.get(identifier)) if live is not None else None


def send(manager, identifier, text):
    result = manager.tmux("send-keys", "-t", "=" + identifier + ":", "-l", text)
    assert result.returncode == 0, result.stderr
    result = manager.tmux("send-keys", "-t", "=" + identifier + ":", "Enter")
    assert result.returncode == 0, result.stderr


def send_text(manager, identifier, text):
    result = manager.tmux("send-keys", "-t", "=" + identifier + ":", "-l", text)
    assert result.returncode == 0, result.stderr


def send_key(manager, identifier, key):
    result = manager.tmux("send-keys", "-t", "=" + identifier + ":", key)
    assert result.returncode == 0, result.stderr


def input_safety(manager, project):
    """Readline editing must block reclamation even when FIONREAD is empty."""
    with manager.locked(True) as data:
        data["workspaces"][project]["closed"] = False
    bare = manager.new_terminal(project)
    typed = manager.new_terminal(project)
    multiline = manager.new_terminal(project)
    edited = manager.new_terminal(project)
    cleared = manager.new_terminal(project)
    raced = manager.new_terminal(project)
    terminals = (bare, typed, multiline, edited, cleared, raced)
    for identifier in terminals:
        eventually("input test terminal reached a shell prompt",
                   lambda: terminal_status(manager, identifier) == "IDLE")
        eventually("Readline state is observable",
                   lambda: reclaim.readline_state(manager, identifier) is not None)

    marker = manager.terminal_marker(bare)
    def empty_prompt_interrupt():
        prompt_time = marker.stat().st_mtime
        send_key(manager, bare, "C-c")
        eventually("empty-prompt SIGINT created a new prompt checkpoint",
                   lambda: marker.stat().st_mtime > prompt_time)
        fresh = marker.stat().st_mtime
        eventually("empty-prompt SIGINT republished a fresh clean Readline state",
                   lambda: (state := reclaim.readline_state(manager, bare)) is not None
                   and state.length == 0 and not state.dirty
                   and state.stamp + 0.05 >= fresh
                   and reclaim.input_retention(manager, bare) is None)
    empty_prompt_interrupt()
    empty_prompt_interrupt()
    send(manager, bare, "true")
    eventually("ordinary command after empty-prompt SIGINT returns to a clean prompt",
               lambda: terminal_status(manager, bare) == "IDLE"
               and reclaim.input_retention(manager, bare) is None)

    send_text(manager, typed, "echo TYPED-NOT-SUBMITTED")
    send_text(manager, multiline, "printf 'alpha")
    send_key(manager, multiline, "Enter")
    send_text(manager, multiline, "beta")
    send_text(manager, edited, "abcdef")
    send_key(manager, edited, "Left")
    send_key(manager, edited, "Left")
    send_key(manager, edited, "BSpace")
    send_key(manager, edited, "Home")
    send_text(manager, edited, "X")
    send_text(manager, cleared, "discard")
    send_key(manager, cleared, "C-c")
    send_text(manager, raced, "echo RACE-NOT-SUBMITTED")
    eventually("typed input is non-empty in Readline",
               lambda: reclaim.readline_state(manager, typed).length > 0)
    assert not reclaim.pending_input(manager.live()[typed][3])
    eventually("multiline input is non-empty in Readline",
               lambda: reclaim.readline_state(manager, multiline).length > 0)
    eventually("edited input is non-empty in Readline",
               lambda: reclaim.readline_state(manager, edited).length > 0)
    eventually("cleared input returns to an empty Readline buffer",
               lambda: reclaim.readline_state(manager, cleared).length == 0
               and not reclaim.readline_state(manager, cleared).dirty)
    eventually("race input is non-empty in Readline",
               lambda: reclaim.readline_state(manager, raced).length > 0)
    with manager.locked(True) as data:
        data["workspaces"][project]["closed"] = True
    manager.write_file(manager.store / "reclaim-verified", reclaim.fingerprint(manager) + "\n")
    manager.reap_service(periodic=True)

    def released(identifier):
        live = manager.live()
        return live is not None and identifier not in live and manager.scope("terminal", identifier) == set()

    eventually("bare prompt was safely collected", lambda: released(bare), timeout=40)
    eventually("cleared input was safely collected", lambda: released(cleared), timeout=40)
    for identifier in (typed, multiline, edited, raced):
        assert not released(identifier), "Readline editing input was released"
        assert reclaim.input_retention(manager, identifier), identifier
    print("Readline input retention checks passed.", flush=True)
    for identifier in (typed, multiline, edited, raced):
        send_key(manager, identifier, "C-c")
        eventually("cleared Readline input becomes empty",
                   lambda: reclaim.readline_state(manager, identifier).length == 0
                   and not reclaim.readline_state(manager, identifier).dirty)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        manager.reap_service(periodic=True)
        time.sleep(1)
        if all(released(identifier) for identifier in (typed, multiline, edited, raced)):
            break
    for identifier in (typed, multiline, edited, raced):
        eventually("cleared Readline terminal was safely collected",
                   lambda: released(identifier), timeout=30)
    (manager.store / "reclaim-verified").unlink(missing_ok=True)
    manager.systemctl("stop", manager.reaper + ".timer", manager.reaper + ".service")


def history_safety(manager, project):
    """A dead, unsettled pane must not add tmux notices or duplicate history."""
    with manager.locked(True) as data:
        data["workspaces"][project]["closed"] = False
    terminal = manager.new_terminal(project)
    eventually("history terminal IDLE", lambda: terminal_status(manager, terminal) == "IDLE")
    send(manager, terminal, "printf 'DEAD-PANE-MARKER\\n'")
    eventually("history marker captured",
               lambda: "DEAD-PANE-MARKER" in manager.capture(terminal))
    manager.save_history(terminal)
    saved = manager.history_path(terminal).read_text()
    with manager.locked(True) as data:
        data["workspaces"][project]["closed"] = True
    assert manager.tmux("set-hook", "-gu", "pane-died").returncode == 0
    send(manager, terminal, "exit")
    eventually("history pane is dead before settlement",
               lambda: (manager.live() or {}).get(terminal, (False, False))[1])
    result = subprocess.run([manager.entry, "_terminal_history", terminal],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert "Pane is dead" not in result.stdout, result.stdout[-300:]
    assert result.stdout.count("DEAD-PANE-MARKER") == saved.count("DEAD-PANE-MARKER"), (
        saved.count("DEAD-PANE-MARKER"), result.stdout.count("DEAD-PANE-MARKER"),
        saved[-400:], result.stdout[-500:])
    manager.reap()
    manager.reap()
    after = manager.history_path(terminal).read_text()
    assert "Pane is dead" not in after
    assert after.count("DEAD-PANE-MARKER") == saved.count("DEAD-PANE-MARKER")
    print("Dead-pane history checks passed.", flush=True)


def pinned_exit_safety(manager, project, source):
    """Explicit exit deletes a Pinned logical terminal without resurrection."""
    with manager.locked() as data:
        data["workspaces"][project]["closed"] = False
        manager.write_index(data)

    def new_idle():
        identifier = manager.new_terminal(project)
        eventually("pinned-exit test terminal reached a prompt",
                   lambda: terminal_status(manager, identifier) == "IDLE"
                   and reclaim.input_retention(manager, identifier) is None)
        return identifier

    def gone(identifier):
        return (identifier not in {row["id"] for row in manager.terminals()}
                and not manager.terminal_marker(identifier).exists()
                and not manager.history_path(identifier).exists())

    terminal = new_idle()
    replacement = new_idle()
    with manager.locked() as data:
        data["terminals"][terminal]["pinned"] = True
        manager.write_index(data)
    send(manager, terminal, "exit")
    eventually("pinned explicit exit settled",
               lambda: (row := (manager.live() or {}).get(terminal)) is None or row[1])
    manager.reap()
    eventually("pinned explicit exit removed its logical terminal", lambda: gone(terminal))
    created_after_exit = new_idle()
    manager.project_for(source, opening=True)
    assert terminal not in {row["id"] for row in manager.terminals()}
    for identifier in (replacement, created_after_exit):
        send(manager, identifier, "exit")
        eventually("replacement explicit exit settled",
                   lambda: (row := (manager.live() or {}).get(identifier)) is None or row[1])
        manager.reap()
        eventually("replacement explicit exit removed its logical terminal", lambda: gone(identifier))
    print("Pinned explicit exit checks passed.", flush=True)


def process_safety(manager, project):
    with manager.locked() as data:
        data["workspaces"][project]["closed"] = False
        manager.write_index(data)
    idle = manager.new_terminal(project)
    short = manager.new_terminal(project)
    foreground = manager.new_terminal(project)
    stopped = manager.new_terminal(project)
    pinned, repl, ssh, unknown, disowned, orphan = [manager.new_terminal(project) for _ in range(6)]
    environment = manager.new_terminal(project)
    terminals = (idle, short, foreground, stopped, pinned, repl, ssh, unknown, disowned, orphan, environment)
    for identifier in terminals:
        eventually(f"terminal {identifier} reached a certified shell prompt",
                   lambda: terminal_status(manager, identifier) == "IDLE")
    send(manager, idle, "printf 'retained-reclaim-output\\n'")
    send(manager, short, "(sleep 4; printf 'final-background-output\\n') &")
    send(manager, stopped, "sleep 120 & kill -STOP $!")
    send(manager, foreground, "sleep 120")
    send(manager, repl, shlex.join([sys.executable, "-q"]))
    # The isolated handshake never connects to a remote host.
    ssh_command = ("ssh -F /dev/null -o 'ProxyCommand=sleep 120' example.invalid"
                   if shutil.which("ssh") else "bash -c 'exec -a ssh sleep 120'")
    send(manager, ssh, ssh_command)
    send(manager, disowned, "sleep 120 & disown")
    send(manager, orphan, "sleep 120 & disown; exit")
    environment_cwd = manager.store / f"cwd-{environment}"
    environment_cwd.mkdir(mode=0o700)
    send(manager, environment,
         f"export RENORM_TEST_SENTINEL=retained; export PATH=/renorm-test-path:$PATH; "
         f"cd {shlex.quote(str(environment_cwd))}; printf 'ENVIRONMENT-HISTORY\\n'")
    eventually("the shell can exit while its task is still active",
               lambda: manager.live()[orphan][1] and bool(manager.scope("terminal", orphan)))
    unknown_marker = manager.terminal_marker(unknown)
    unknown_mtime = unknown_marker.stat().st_mtime_ns
    send(manager, unknown, "set +m")
    eventually("prompt safety failure was classified UNKNOWN",
               lambda: terminal_status(manager, unknown) == "UNKNOWN")
    assert reclaim.checkpoint(unknown_marker).phase == "unknown"
    assert unknown_marker.stat().st_mtime_ns > unknown_mtime
    eventually("environment terminal returned to a verified prompt",
               lambda: terminal_status(manager, environment) == "IDLE")
    environment_identity = (reclaim.checkpoint(manager.terminal_marker(environment)).pid,)
    environment_identity += (reclaim.process(environment_identity[0]).start,)
    for identifier in (foreground, stopped, short, repl, ssh, disowned):
        eventually("the live or stopped child was classified BUSY",
                   lambda: terminal_status(manager, identifier) == "BUSY")
    with manager.locked() as data:
        data["terminals"][pinned]["pinned"] = True
        data["workspaces"][project]["closed"] = True
        manager.write_index(data)
    # This receipt is isolated to the test deployment. The real one is written
    # only after every check succeeds.
    manager.write_file(manager.store / "reclaim-verified", reclaim.fingerprint(manager) + "\n")
    manager.reap_service(periodic=True)
    def released(identifier):
        live = manager.live()
        return live is not None and identifier not in live and manager.scope("terminal", identifier) == set()
    eventually("the idle terminal was safely collected", lambda: released(idle), timeout=40)
    try:
        eventually("the completed task was collected", lambda: released(short), timeout=65)
    except AssertionError:
        identifiers = {"idle": idle, "short": short, "orphan": orphan}
        for label, identifier in identifiers.items():
            panes = manager.live() or {}
            print(f"{label} {identifier}: pane={panes.get(identifier)}, state={terminal_status(manager, identifier)}",
                  file=sys.stderr)
        subprocess.run(["journalctl", "--user", "-u", manager.reaper + ".service",
                        "--no-pager", "-n", "20"], check=False)
        raise
    assert "retained-reclaim-output" in manager.history(idle, live=False)
    assert "final-background-output" in manager.history(short, live=False)
    for identifier in (foreground, stopped, pinned, repl, ssh, unknown, disowned, orphan):
        assert not released(identifier), "an active or pinned terminal was released"
    eventually("the environment terminal was safely collected", lambda: released(environment), timeout=40)
    record = manager.read_json(manager.index)["terminals"][environment]
    assert Path(record["cwd"]) == environment_cwd, record
    assert "ENVIRONMENT-HISTORY" in manager.history(environment, live=False)
    (manager.store / "reclaim-verified").unlink()
    manager.systemctl("stop", manager.reaper + ".timer", manager.reaper + ".service")
    thaw_guard(manager, pinned)
    stop_thaws(manager)
    with manager.locked() as data:
        data["workspaces"][project]["closed"] = False
        manager.write_index(data)
    assert manager.new_terminal(project, identifier=environment) == environment
    eventually("restored environment terminal reached a prompt",
               lambda: terminal_status(manager, environment) == "IDLE")
    mark = reclaim.checkpoint(manager.terminal_marker(environment))
    assert (mark.pid, reclaim.process(mark.pid).start) != environment_identity
    send(manager, environment,
         "printf 'CHECK sentinel=%s conda=%s venv=%s cwd=%s\\n' \"${RENORM_TEST_SENTINEL-}\" "
         "\"${CONDA_PREFIX-}\" \"${VIRTUAL_ENV-}\" \"$PWD\"")
    eventually("restored shell started a fresh environment",
               lambda: f"CHECK sentinel= conda= venv= cwd={environment_cwd}"
               in manager.capture(environment).replace("\n", ""))
    return terminals


def thaw_guard(manager, identifier):
    group, instance = manager.scope_info("terminal", identifier)
    service = manager.reaper + "-probe"
    intent = manager.store / "frozen-terminal.json"
    try:
        for mode in ("SIGKILL", "timeout"):
            post = "--property=ExecStopPost=:" + shlex.join([manager.entry.replace("%", "%%"), "_thaw_terminal"])
            options = ("--unit", service, "--property=Type=exec",
                       "--property=RuntimeMaxSec=3s", "--property=TimeoutStopSec=2s", post)
            subprocess.run(manager.worker_args(*options) + ["--", "sleep", "30"], check=True)
            supervisor = manager.systemctl("show", "-P", "InvocationID", service + ".service").stdout.strip()
            assert supervisor
            with manager.locked():
                manager.write_json(intent, {"id": identifier, "instance": instance, "worker": supervisor})
                result = manager.systemctl("freeze", manager.unit("terminal", identifier))
                assert result.returncode == 0 and reclaim.frozen(group)
            signo = "SIGKILL" if mode == "SIGKILL" else "SIGSTOP"
            result = manager.systemctl("kill", "--kill-whom=main", "-s", signo, service + ".service")
            assert result.returncode == 0
            eventually(f"the independent guard thawed the terminal after {mode}",
                       lambda: not reclaim.frozen(group) and not intent.exists(), timeout=12)
            assert manager.scope("terminal", identifier)
    finally:
        manager.systemctl("stop", service + ".service")
        manager.systemctl("thaw", manager.unit("terminal", identifier))
        intent.unlink(missing_ok=True)


def stop_thaws(manager):
    ready = manager.store / "stop-probe-ready"
    terminated = manager.store / "stop-probe-terminated"
    program = (
        "import signal, sys; from pathlib import Path; "
        "signal.signal(signal.SIGTERM, lambda *_: (Path(sys.argv[2]).touch(), sys.exit(0))); "
        "Path(sys.argv[1]).touch(); signal.pause()"
    )
    fixture = subprocess.Popen(manager.scoped("stop-probe") +
                               [sys.executable, "-c", program, ready, terminated])
    try:
        eventually("stop probe installed a signal handler", ready.exists)
        scope, _ = manager.scope_info("stop-probe")
        unit = manager.unit("stop-probe")
        assert manager.systemctl("freeze", unit).returncode == 0 and reclaim.frozen(scope)
        result = manager.systemctl("stop", unit)
        if result.returncode:
            assert "frozen" in result.stderr and reclaim.frozen(scope)
            print("This systemd rejects stopping a frozen scope. Verified explicit thaw before stop.", flush=True)
            manager.stop_scope("stop-probe")
        else:
            print("This systemd automatically thaws a frozen scope before stop.", flush=True)
        assert terminated.exists(), "TERM handler should run after thaw"
    finally:
        manager.stop_scope("stop-probe")
        fixture.wait(timeout=5)



def deployment_safety(manager, project):
    from renorm_maintenance import deployment_reclaim, reaper_quiescence

    with manager.locked(True) as state:
        state["workspaces"][project]["closed"] = False
    identifier = manager.new_terminal(project)
    eventually("deployment fixture reached a verified prompt",
               lambda: terminal_status(manager, identifier) == "IDLE"
               and reclaim.input_retention(manager, identifier) is None)
    send(manager, identifier, "printf 'VERIFIED-%s\\n' DEPLOYMENT")
    eventually("deployment fixture returned to a verified prompt",
               lambda: "VERIFIED-DEPLOYMENT" in manager.capture(identifier)
               and terminal_status(manager, identifier) == "IDLE"
               and reclaim.input_retention(manager, identifier) is None)
    with manager.locked(True) as state:
        state["workspaces"][project]["closed"] = True
    manager.write_file(manager.store / "reclaim-verified", reclaim.fingerprint(manager) + "\n")
    post = shlex.join([manager.entry.replace("%", "%%"), "_thaw_terminal"])
    options = ("--unit", manager.reaper, "--on-active=60s", "--on-unit-inactive=30s",
               "--property=Type=exec", "--property=RuntimeMaxSec=8s",
               "--property=TimeoutStopSec=2s", f"--property=ExecStopPost=:{post}")
    subprocess.run(manager.worker_args(*options) +
                   ["--", manager.entry, "_reap_terminals", "automatic"], check=True, timeout=10)
    timer = manager.reaper + ".timer"
    assert manager.systemctl("is-active", timer).stdout.strip() == "active", "fixture timer unavailable"
    deployment_reclaim(manager.app)
    with reaper_quiescence(manager.app):
        assert manager.systemctl("is-active", timer).stdout.strip() != "active", "fixture timer still active"
        assert manager.scope("terminal", identifier) == set(), "deployment left terminal processes"
        assert manager.live() == {}, "deployment left a pane"
        assert "VERIFIED-DEPLOYMENT" in manager.history(identifier, live=False), "deployment lost history"
        assert not (manager.store / "frozen-terminal.json").exists(), "deployment left a freeze intent"


STAGES = ((input_safety, "Input safety"), (history_safety, "History safety"),
          (process_safety, "Process safety"), (deployment_safety, "Deployment safety"))


def load_app(entry):
    loader = SourceFileLoader("renorm_verified_app", str(entry))
    spec = spec_from_loader(loader.name, loader)
    app = module_from_spec(spec)
    sys.modules[loader.name] = app
    loader.exec_module(app)
    return app


def verify_in_slice(entry, tools):
    import renorm_test_linux as isolation
    from renorm_managed import LIFECYCLE

    base = isolation.worker()
    home = base / "home"
    home.mkdir(mode=0o700)
    commands = base / "commands"
    commands.mkdir(mode=0o700)
    for name, target in {**tools, "python3": sys.executable}.items():
        launcher = commands / name
        if name == "systemd-run":
            # Older versions do not forward the private HOME to service units.
            inherited = (
                "RENORM_ORIGINAL_XDG_CONFIG_HOME", "RENORM_ORIGINAL_XDG_DATA_HOME",
                "RENORM_ORIGINAL_XDG_STATE_HOME", "RENORM_ORIGINAL_XDG_CACHE_HOME",
                "RENORM_SYSTEMD_RUNTIME_DIR", "RENORM_SHELL_BASELINE",
                "PYTHONPATH", "PYTHONHOME", "PYTHONOPTIMIZE", "BASH_ENV", "ENV", "LD_PRELOAD",
            )
            settings = shlex.join([f"--setenv=HOME={home}", "--setenv=INPUTRC=/dev/null",
                                   "--setenv=HISTFILE=/dev/null",
                                   f"--setenv=RENORM_PYTHON={sys.executable}",
                                   "--property=UnsetEnvironment=" + " ".join(inherited)])
            body = (f'for arg do [ "$arg" != --scope ] || exec {shlex.quote(target)} "$@"; '
                    f'[ "$arg" != -- ] || break; done\n'
                    f'exec {shlex.quote(target)} {settings} "$@"')
        else:
            body = f'exec {shlex.quote(target)} "$@"'
        launcher.write_text("#!/bin/sh\n" + body + "\n")
        launcher.chmod(0o700)
    runtime = base / "runtime"
    runtime.mkdir(mode=0o700)
    env = isolation.environment(base, runtime)
    env.update(HOME=str(home), PATH=f"{commands}:/usr/bin:/bin",
               INPUTRC="/dev/null", HISTFILE="/dev/null", RENORM_PYTHON=sys.executable)
    os.environ.clear()
    os.environ.update(env)
    app = load_app(entry)
    manager = app.manager()
    if not all(path.is_relative_to(base) for path in (app.STATE, app.CACHE, app.CONFIG,
                                                       app.DATA, manager.socket)):
        raise RuntimeError("verification paths escaped the isolated run")
    expected = reclaim.fingerprint(manager)
    app.STATE.mkdir(mode=0o700)
    manager.write_json(app.MANIFEST, {"root": str(app.ROOT), "lifecycle": LIFECYCLE,
                                      "python": sys.executable})
    project_path = base / "project"
    project_path.mkdir()
    project = manager.workspace_name(project_path)
    with manager.locked(True) as state:
        state["workspaces"][project] = {"path": str(project_path)}
    for index, (check, label) in enumerate(STAGES, 1):
        print(f"{PROGRESS}stage {index}/{len(STAGES)} {label}", flush=True)
        try:
            terminals = check(manager, project)
            for identifier in terminals or ():
                manager.stop_scope("terminal", identifier)
                assert manager.scope("terminal", identifier) == set(), "fixture scope still populated"
            if terminals:
                manager.reap()
                # The last pane can disappear before systemd collects the tmux backend.
                # Finish disposing of that fixture before opening the next one.
                manager.stop_scope("backend")
                assert manager.live() == {}, "fixture backend did not settle"
        except Exception as error:
            raise RuntimeError(f"{check.__name__}: {error or type(error).__name__}") from error
        print(f"{PROGRESS}done {index}/{len(STAGES)}", flush=True)
    assert reclaim.fingerprint(manager) == expected, "verification runtime changed"
    print(f"verified {expected}", flush=True)


# Includes time reserved for the isolated supervisor's cleanup on timeout.
VERIFY_TIMEOUT = 180
CLEANUP_TIMEOUT = 20


def _progress(line, active):
    """Render a progress marker on one line; other worker output stays captured."""
    if not line.startswith(PROGRESS):
        return
    kind, *fields = line[len(PROGRESS):].split(" ", 2)
    if kind == "stage" and len(fields) == 2:
        print(f"  [{fields[0]}] {fields[1]} ... ", end="", flush=True)
        active.append(fields[0])
    elif kind == "done" and len(fields) == 1 and active and fields[0] == active[-1]:
        print("OK", flush=True)
        active.pop()


def _stream(child, deadline, active):
    """Forward worker output while enforcing the verification deadline."""
    output = []
    pending = ""
    selector = selectors.DefaultSelector()
    selector.register(child.stdout, selectors.EVENT_READ)
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise subprocess.TimeoutExpired(child.args, VERIFY_TIMEOUT)
            chunk = os.read(child.stdout.fileno(), 4096)
            if not chunk:
                break
            text = chunk.decode("utf-8", "replace")
            output.append(text)
            pending += text
            while "\n" in pending:
                line, pending = pending.split("\n", 1)
                _progress(line, active)
        if pending:
            _progress(pending, active)
    finally:
        selector.close()
    return "".join(output)


def _failed(active):
    if active:
        print("FAILED", flush=True)
        active.clear()


def _query(entry, *, python=sys.executable, timeout=10):
    result = subprocess.run([python, "-IB", __file__, "status", entry],
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "could not query the active reclamation runtime")
    return json.loads(result.stdout)


def ensure(app, *, force=False):
    """Run after activation, while the caller holds the deployment lock."""
    if not app.host.MANAGED:
        return True
    deadline = time.monotonic() + VERIFY_TIMEOUT
    manager = None
    digest = None
    try:
        app.restore_systemd_runtime()
        manager = app.manager()
        manifest = app.manifest()
        root = manifest.get("root")
        if not isinstance(root, str) or not Path(root).is_absolute():
            raise RuntimeError("active deployment is unavailable")
        entry = Path(root) / "bin/renorm"
        receipt = manager.store / "reclaim-verified"
        failure = manager.store / "reclaim-verification-error.json"
        if force:
            with manager.locked():
                receipt.unlink(missing_ok=True)
                failure.unlink(missing_ok=True)
        from renorm_python import select_python
        python = select_python(manifest.get("python"), app.CONFIG / "config.json")
        valid, reason, digest, tools = _query(entry, python=python)
        if valid:
            return True
        with manager.locked():
            receipt.unlink(missing_ok=True)
            failure.unlink(missing_ok=True)
        if not digest or not tools:
            raise RuntimeError(reason)
        print("Verifying Ubuntu terminal reclamation in an isolated session.", flush=True)
        runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "XDG_RUNTIME_DIR": runtime,
               "DBUS_SESSION_BUS_ADDRESS": os.environ.get("DBUS_SESSION_BUS_ADDRESS") or f"unix:path={runtime}/bus"}
        args = [python, "-IB", __file__, "supervise", entry, json.dumps(tools)]
        active = []
        with subprocess.Popen(args, env=env, cwd="/tmp", stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, start_new_session=True) as child:
            def interrupt(number, _frame):
                raise RuntimeError(f"verification interrupted by {signal.Signals(number).name}")

            handlers = {number: signal.signal(number, interrupt)
                        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
            try:
                stream_deadline = deadline - CLEANUP_TIMEOUT
                output = _stream(child, stream_deadline, active)
                child.wait(timeout=max(0, stream_deadline - time.monotonic()))
            except BaseException as error:
                _failed(active)
                with suppress(ProcessLookupError):
                    child.terminate()
                try:
                    child.communicate(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    with suppress(ProcessLookupError):
                        os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
                if isinstance(error, subprocess.TimeoutExpired):
                    raise RuntimeError(f"verification exceeded its {VERIFY_TIMEOUT}-second limit") from error
                raise
            finally:
                for number, handler in handlers.items():
                    signal.signal(number, handler)
        if child.returncode:
            _failed(active)
            detail = "\n".join(line for line in output.split("\n")
                               if not line.startswith(PROGRESS)).strip()
            raise RuntimeError((detail or "isolated verification failed")[-1800:])
        current = app.manifest()
        if (current != manifest or f"verified {digest}" not in output.split("\n")
                or _query(entry, python=python, timeout=min(10, max(0, deadline - time.monotonic())))[2] != digest):
            raise RuntimeError("active fingerprint differs from the verified runtime")
        with manager.locked():
            if time.monotonic() >= deadline:
                raise RuntimeError(f"verification exceeded its {VERIFY_TIMEOUT}-second limit")
            manager.write_file(receipt, digest + "\n")
        print("Ubuntu terminal reclamation verified.", flush=True)
        return True
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        reason = str(error)
        if manager is not None:
            try:
                with manager.locked():
                    (manager.store / "reclaim-verified").unlink(missing_ok=True)
                    manager.write_json(manager.store / "reclaim-verification-error.json",
                                       {"fingerprint": digest, "reason": reason})
            except (OSError, RuntimeError):
                pass
        print(f"Automatic terminal reclamation disabled: {reason}", file=sys.stderr)
        return False


def main():
    global reclaim
    mode, entry, *rest = sys.argv[1:]
    entry = Path(entry)
    sys.path.insert(0, str(entry.parent))
    import renorm_reclaim as reclaim
    import renorm_test_linux as isolation

    if mode == "status":
        app = load_app(entry)
        manager = app.manager()
        valid, reason = reclaim.status(manager)
        digest = None
        tools = {}
        if not Path("/sys/fs/cgroup/cgroup.controllers").is_file() or reason == "user systemd unavailable":
            print(json.dumps([False, reason, None, {}]))
            return 0
        if all(hasattr(manager, name) for name in ("terminal_input_path", "scope_snapshot", "readline_state_helper")):
            digest = reclaim.fingerprint(manager)
            for name in ("tmux", "systemctl", "systemd-run", "bash", "cc"):
                command = shutil.which(name if name in ("bash", "cc") else app.tool_command(name))
                if not command:
                    reason = f"{name} is unavailable"
                    tools.clear()
                    break
                tools[name] = os.path.abspath(command)
        else:
            valid = False
            reason = "active application lacks the Readline or process ownership checks"
        print(json.dumps([valid, reason, digest, tools]))
        return 0
    if mode == "supervise":
        return isolation.supervise(sys.executable, "-IB", __file__, "worker", str(entry), *rest)
    if mode == "worker":
        verify_in_slice(entry, json.loads(rest[0]))
        return 0
    raise RuntimeError("unknown verification command")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
else:
    import renorm_reclaim as reclaim
