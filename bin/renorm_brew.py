"""Homebrew formula discovery and accounting for shared additions on macOS."""

import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from renorm_platform import homebrew


def run(*args, cache=None, timeout=90):
    env = dict(os.environ, HOMEBREW_NO_AUTO_UPDATE="1", HOMEBREW_NO_INSTALL_CLEANUP="1",
               HOMEBREW_NO_INSTALL_UPGRADE="1", HOMEBREW_NO_UPGRADE_DEPENDENTS="1", LC_ALL="C")
    if cache:
        env["HOMEBREW_CACHE"] = str(cache)
        env["HOMEBREW_LOGS"] = str(Path(cache) / "logs")
    return subprocess.run([homebrew(), *args], env=env, text=True, capture_output=True, timeout=timeout)


def available():
    executable = Path(homebrew())
    return executable.is_file() and os.access(executable, os.X_OK)


_formula_versions = {}


def formula_version(formula):
    """Return the candidate formula version, or None when it cannot be verified."""
    if formula in _formula_versions:
        return _formula_versions[formula]
    if not available():
        return None
    try:
        with TemporaryDirectory(prefix="rt-brew-info-") as cache:
            result = run("info", "--json=v2", formula, cache=cache, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    version = None
    if result.returncode == 0:
        try:
            data = json.loads(result.stdout)
            formulae = data.get("formulae") or []
            version = (formulae[0].get("versions") or {}).get("stable") or None
        except (ValueError, IndexError, AttributeError):
            version = None
    _formula_versions[formula] = version
    return version


def state():
    result = run("list", "--formula", "--versions")
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Could not read Homebrew formulae")
    return {fields[0]: fields[1:] for line in result.stdout.splitlines() if (fields := line.split())}


def plan(formula, before, cache):
    result = run("install", "--dry-run", formula, cache=cache)
    output = result.stdout + result.stderr
    print(output.rstrip(), flush=True)
    if result.returncode or re.search(r"\b(upgrade|reinstall|uninstall|replace)\b", output, re.I):
        raise RuntimeError("Homebrew did not produce a safe install-only plan")
    additions = {formula}
    for line in output.splitlines():
        if match := re.match(r"^([a-z][a-z0-9@+_.-]*)\s+\d", line):
            additions.add(match[1])
    if additions & before.keys():
        raise RuntimeError("Homebrew would modify installed formulae; resolve this manually")
    return additions


def install(deps, formula):
    before = state()
    with TemporaryDirectory(prefix="rt-brew-") as cache:
        expected = plan(formula, before, cache)
        transaction = {"provider": "brew", "packages": [formula], "result": "pending",
                       "changes": {name: [None, None] for name in sorted(expected)}}
        deps.records["transactions"].append(transaction)
        deps.store()
        try:
            result = run("install", formula, cache=cache, timeout=600)
            print((result.stdout + result.stderr).rstrip(), flush=True)
        finally:
            after = state()
            changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
            transaction["changes"] = {name: [before.get(name), after.get(name)]
                                      for name in sorted(changed | expected)}
            # An unrelated formula installed concurrently cannot become RenormTerm-owned.
            for name in changed & expected - before.keys():
                if name in after:
                    deps.records.setdefault("brew", {})[name] = after[name]
            deps.store()
        transaction["result"] = result.returncode
        deps.store()
        if result.returncode or changed - expected or formula not in after:
            raise RuntimeError("Homebrew changed an unexpected set of formulae. Inspect the recorded transaction.")
