#!/usr/bin/env python3
"""Run the existing macOS/Ubuntu unit baseline in a disposable environment.

This runner does not install, deploy, or contact a network service. Each suite
runs in its own process group with an isolated HOME/XDG/TMPDIR and PID-owned
logs; timeouts kill and reap the whole group. A passing run is evidence about
the checkout at HEAD, not a release or migration checkpoint.
"""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import refactor_isolation as isolation

ROOT = isolation.ROOT
SUITES = (
    "activity",
    "clean",
    "configuration",
    "configuration-v3",
    "dependencies",
    "distribution",
    "execution-plan",
    "first-install",
    "maintenance",
    "manager",
    "private-maintenance",
    "private-records",
    "python-runtime",
    "project-unit",
    "platform-contract",
    "settings",
    "startup-lock",
    "unicode-display",
    "upgrade",
    "validation",
)
MANIFESTS = (
    "deps/catalog.json",
    "deps/compatibility.json",
    "deps/tools.json",
    "deps/apt.txt",
    "deps/mason.txt",
    "deps/mason-optional.txt",
    "scripts/release-files.txt",
    "scripts/package_release.py",
)


def git(*args, text=True):
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        capture_output=True,
        text=text,
        timeout=30,
        check=False,
    )


def tool_versions():
    result = {}
    arguments = {
        "git": ["--version"],
        "bash": ["--version"],
        "tmux": ["-V"],
        "zellij": ["--version"],
        "nvim": ["--version"],
        "node": ["--version"],
        "npm": ["--version"],
        "pdftotext": ["-v"],
    }
    for name, version_arguments in arguments.items():
        executable = shutil.which(name)
        if not executable:
            result[name] = None
            continue
        try:
            run = subprocess.run(
                [executable, *version_arguments],
                capture_output=True,
                text=True,
                timeout=5,
                stdin=subprocess.DEVNULL,
                check=False,
            )
            first = (run.stdout or run.stderr).splitlines()
            result[name] = first[0][:160] if first else f"exit {run.returncode}"
        except (OSError, subprocess.SubprocessError) as error:
            result[name] = type(error).__name__
    return result


def format_versions():
    patterns = {
        "configuration": ("bin/renorm_config.py", "CONFIG_VERSION"),
        "dependency_metadata": ("bin/renorm_deps.py", "DEPENDENCY_SCHEMA_VERSION"),
        "project_index": ("bin/renorm_managed.py", "INDEX_VERSION"),
        "validation_status": ("bin/renorm_validation.py", "STATUS_VERSION"),
    }
    result = {}
    for label, (relative, name) in patterns.items():
        match = re.search(
            rf"^{name} = (\d+)$", (ROOT / relative).read_text(), re.MULTILINE
        )
        result[label] = int(match.group(1)) if match else None
    return result


def metadata():
    head = git("rev-parse", "HEAD").stdout.strip()
    status = git("status", "--porcelain=v1").stdout.splitlines()
    manifests = {
        name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
        for name in MANIFESTS
    }
    return {
        "schema": 1,
        "revision": head,
        "worktree_status": status,
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "macos": platform.mac_ver()[0] or None,
            "linux": platform.freedesktop_os_release().get("PRETTY_NAME")
            if hasattr(platform, "freedesktop_os_release")
            and sys.platform.startswith("linux")
            else None,
        },
        "python": {
            "executable": sys.executable,
            "version": sys.version.split()[0],
            "version_info": list(sys.version_info[:3]),
            "data_filter": hasattr(tarfile, "data_filter"),
        },
        "tools": tool_versions(),
        "format_versions_before_refactor": format_versions(),
        "manifest_sha256": manifests,
    }


def parse_counts(output):
    counts = {}
    ran = re.search(r"^Ran (\d+) tests? in ", output, re.MULTILINE)
    if ran:
        counts["ran"] = int(ran.group(1))
    for key in (
        "skipped",
        "failures",
        "errors",
        "expected failures",
        "unexpected successes",
    ):
        match = re.search(rf"{key}=(\d+)", output)
        if match:
            counts[key.replace(" ", "_")] = int(match.group(1))
    return counts


def run_suite(name, *, timeout, log_dir):
    script = ROOT / "tests" / f"{name}.py"
    with isolation.isolated_environment(prefix=f"rt-baseline-{name}-") as layout:
        command = [sys.executable, "-B", str(script)]
        started = time.monotonic()
        timed_out = False
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=layout.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(process.pid, signal.SIGKILL)
            output, _ = process.communicate()
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
        elapsed = round(time.monotonic() - started, 3)
        text = output.decode("utf-8", "replace")
        if log_dir is not None:
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / f"{name}.log").write_text(text)
        return {
            "suite": name,
            "command": [sys.executable, "-B", f"tests/{name}.py"],
            "status": "timeout"
            if timed_out
            else ("passed" if process.returncode == 0 else "failed"),
            "exit_code": process.returncode,
            "seconds": elapsed,
            "counts": parse_counts(text),
            "log": str(log_dir / f"{name}.log") if log_dir is not None else None,
            "tail": text.splitlines()[-8:] if process.returncode or timed_out else [],
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--suite",
        action="append",
        choices=SUITES,
        help="run only the named suite; repeatable",
    )
    parser.add_argument("--list", action="store_true", help="list suites and exit")
    parser.add_argument("--json", type=Path, help="write the full result record")
    parser.add_argument("--log-dir", type=Path, help="retain full suite output here")
    parser.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="per-suite timeout in seconds (default: 300)",
    )
    args = parser.parse_args()
    if args.list:
        print("\n".join(SUITES))
        return 0
    try:
        isolation.require_supported_python()
    except RuntimeError as error:
        print(f"environment: {error}", file=sys.stderr)
        return 2
    suites = args.suite or list(SUITES)
    log_dir = args.log_dir.resolve() if args.log_dir else None
    report = {"metadata": metadata(), "suites": []}
    failed = False
    for name in suites:
        print(f"RUN  {name} (timeout {args.timeout}s)", flush=True)
        result = run_suite(name, timeout=args.timeout, log_dir=log_dir)
        report["suites"].append(result)
        counts = ", ".join(f"{key}={value}" for key, value in result["counts"].items())
        print(
            f"{result['status'].upper():8} {name} {result['seconds']}s"
            + (f" ({counts})" if counts else ""),
            flush=True,
        )
        if result["status"] != "passed":
            failed = True
            for line in result["tail"]:
                print(f"  | {line}")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
