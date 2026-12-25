"""Discover, validate and select the Python interpreter used by RenormTerm.

This module is imported by the thin launcher before any application module is
loaded.  It must remain runnable by an older Python 3 interpreter and use only
the standard library.  It owns the single compatibility definition used for
every candidate.  Runtime probing uses the lightweight minimum-version and
critical-capability checks; full application source syntax is validated at
development/release time instead of on every launch.
"""

import json
import os
from pathlib import Path
import subprocess
import sys

MINIMUM = (3, 11)
REQUIREMENT = "Python 3.11+ with curses, ctypes, fcntl, archive/hash support and tarfile extraction filters"
FALLBACK_ENV = "RENORM_PYTHON_FALLBACK"

# Single runtime capability definition, based on the pre-refactor lightweight
# probe.  Other application standard-library modules are exercised by normal
# application import; their source syntax is checked by development/release
# validation with MINIMUM instead of every launch.
PROBE_MODULES = (
    "curses", "_curses", "ctypes", "fcntl",
    "gzip", "hashlib", "tarfile", "zipfile",
)

# Shared candidate-identity snippet used by both the metadata and capability probes.
_CANDIDATE_INFO = r"""
import json
import sys

info = {
    "version": list(sys.version_info[:3]),
    "version_text": sys.version.split()[0],
    "prefix": sys.prefix,
    "base_prefix": sys.base_prefix,
    "executable": sys.executable,
    "venv": (sys.prefix != sys.base_prefix or
             __import__("os").path.isfile(__import__("os").path.join(
                 sys.prefix, "pyvenv.cfg"))),
    "conda": __import__("os").path.isdir(__import__("os").path.join(
        sys.prefix, "conda-meta")),
}
"""

_METADATA_PROBE = _CANDIDATE_INFO + r"""
print(json.dumps(info))
"""

# Lightweight runtime capability probe.  Keep this snippet parseable by old
# Python versions: it is the only code they execute here.
_PROBE = _CANDIDATE_INFO + r"""
modules = json.loads(sys.argv[1])
minimum = tuple(json.loads(sys.argv[2]))
if tuple(sys.version_info[:3]) < minimum:
    info["imports"] = False
    info["import_error"] = ""
    info["data_filter"] = False
    info["missing"] = []
    info["error"] = ""
    print(json.dumps(info))
    sys.exit(0)
missing = []
try:
    import importlib
    for name in modules:
        try:
            importlib.import_module(name)
        except Exception as error:
            missing.append("standard library " + name + ": " + str(error))
    import tarfile
    data_filter = callable(getattr(tarfile, "data_filter", None))
    if not data_filter:
        missing.append("tarfile extraction filters (tarfile.data_filter)")
    import hashlib
    try:
        hashlib.sha256(b"renorm").hexdigest()
    except Exception as error:
        missing.append("hashlib sha256: " + str(error))
    info["imports"] = not any(item.startswith("standard library ") for item in missing)
    info["import_error"] = "; ".join(item for item in missing if item.startswith("standard library "))
    info["data_filter"] = bool(data_filter)
except Exception as error:
    missing.append("probe capability failure: " + str(error))
    info["imports"] = False
    info["import_error"] = str(error)
    info["data_filter"] = False
info["missing"] = missing
info["error"] = "; ".join(missing)
print(json.dumps(info))
"""


def _path_key(path):
    try:
        return os.path.realpath(str(path))
    except (OSError, TypeError):
        return str(path)


def _application_sources():
    """Return every shipped application Python source path."""
    root = Path(__file__).resolve().parent
    try:
        return [str(path) for path in sorted(root.rglob("*.py"))
                if "__pycache__" not in path.parts]
    except OSError:
        return []


def validate_python_source(name, data):
    """Development/release check: one source parses with the minimum grammar."""
    import ast

    if isinstance(data, str):
        data = data.encode("utf-8")
    try:
        ast.parse(data, filename=str(name), feature_version=MINIMUM)
    except (SyntaxError, ValueError, UnicodeError) as error:
        raise RuntimeError(
            "Application source is not compatible with Python {}.{}+ syntax: {}: {}".format(
                MINIMUM[0], MINIMUM[1], name, error)) from error
    return True


def validate_application_sources(paths=None):
    """Validate shipped source syntax at development/release time, not launch."""
    paths = _application_sources() if paths is None else list(paths)
    for path in paths:
        try:
            data = Path(path).read_bytes()
        except OSError as error:
            raise RuntimeError("Cannot read application source {}: {}".format(path, error)) from error
        validate_python_source(path, data)
    return len(paths)


def _is_within(path, root):
    try:
        Path(path).relative_to(root)
        return True
    except (ValueError, AttributeError):
        return False


def _result_template(candidate):
    return {
        "path": str(candidate),
        "resolved": _path_key(candidate),
        "version": None,
        "version_text": "unavailable",
        "prefix": None,
        "base_prefix": None,
        "executable": None,
        "venv": False,
        "conda": False,
        "imports": False,
        "import_error": "",
        "data_filter": False,
        "missing": [],
        "stable": False,
        "compatible": False,
        "error": "",
    }


def _run_candidate(candidate, script, arguments=()):
    process = None
    try:
        process = subprocess.Popen(
            [str(candidate), "-IB", "-c", script, *arguments],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        stdout, stderr = process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        if process is not None:
            process.kill()
            try:
                process.communicate(timeout=1)
            except Exception:
                pass
        return None, "interpreter probe timed out"
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return None, str(error)
    if process.returncode:
        detail = (stderr or stdout).decode("utf-8", "replace").strip()
        return None, detail or "interpreter probe failed"
    return stdout.decode("utf-8", "replace"), None


def probe_metadata(path):
    """Return lightweight identity/version metadata without capability imports."""
    candidate = Path(path)
    result = _result_template(candidate)
    if (not candidate.is_absolute() or not candidate.is_file()
            or not os.access(str(candidate), os.X_OK)):
        result["error"] = "not an executable absolute path"
        return result
    stdout, failure = _run_candidate(candidate, _METADATA_PROBE)
    if failure:
        result["error"] = failure
        return result
    try:
        info = json.loads(stdout)
        if not isinstance(info, dict):
            raise ValueError("probe result is not an object")
    except ValueError:
        result["error"] = "interpreter probe returned invalid data"
        return result
    version = info.get("version") or ()
    try:
        version = tuple(int(part) for part in version)
    except (TypeError, ValueError):
        result["error"] = "interpreter probe returned an invalid version"
        return result
    result.update({
        "version": version,
        "version_text": info.get("version_text") or "unavailable",
        "prefix": info.get("prefix"),
        "base_prefix": info.get("base_prefix"),
        "executable": info.get("executable"),
        "venv": bool(info.get("venv")),
        "conda": bool(info.get("conda")),
    })
    if version < MINIMUM:
        message = "requires Python {}.{}+ (found {})".format(
            MINIMUM[0], MINIMUM[1], ".".join(map(str, version)) or "unknown")
        result["missing"] = [message]
        result["error"] = message
        return result
    parts = {part.lower() for part in Path(result["resolved"]).parts}
    result["potential_stable"] = not result["venv"] and "envs" not in parts
    return result


def probe_python(path):
    """Return version, stability and capability evidence for one candidate."""
    candidate = Path(path)
    result = _result_template(candidate)
    if (not candidate.is_absolute() or not candidate.is_file()
            or not os.access(str(candidate), os.X_OK)):
        result["error"] = "not an executable absolute path"
        result["missing"] = ["executable absolute path"]
        return result
    stdout, failure = _run_candidate(
        candidate, _PROBE,
        (json.dumps(list(PROBE_MODULES)), json.dumps(list(MINIMUM))))
    if failure:
        result["error"] = failure
        result["missing"] = ["probe execution: " + failure]
        return result
    try:
        info = json.loads(stdout)
        if not isinstance(info, dict):
            raise ValueError("probe result is not an object")
    except ValueError:
        result["error"] = "interpreter probe returned invalid data"
        result["missing"] = ["probe output"]
        return result

    version = info.get("version") or ()
    try:
        version = tuple(int(part) for part in version)
    except (TypeError, ValueError):
        result["error"] = "interpreter probe returned an invalid version"
        result["missing"] = ["Python version"]
        return result
    result.update({
        "version": version,
        "version_text": info.get("version_text") or "unavailable",
        "prefix": info.get("prefix"),
        "base_prefix": info.get("base_prefix"),
        "executable": info.get("executable"),
        "venv": bool(info.get("venv")),
        "conda": bool(info.get("conda")),
        "imports": bool(info.get("imports")),
        "import_error": str(info.get("import_error") or ""),
        "data_filter": bool(info.get("data_filter")),
    })
    missing = info.get("missing")
    if isinstance(missing, list):
        missing = [str(item) for item in missing]
        if version < MINIMUM:
            missing.insert(0, "requires Python {}.{}+ (found {})".format(
                MINIMUM[0], MINIMUM[1], ".".join(map(str, version)) or "unknown"))
    else:
        # Older probe fixtures expose only the legacy capability fields.
        missing = []
        if version < MINIMUM:
            missing.append("requires Python {}.{}+ (found {})".format(
                MINIMUM[0], MINIMUM[1], ".".join(map(str, version)) or "unknown"))
        if not result["imports"]:
            missing.append("required standard library: " + (result["import_error"] or "unavailable"))
        if not result["data_filter"]:
            missing.append("tarfile extraction filters are unavailable")
    result["missing"] = missing
    result["error"] = "; ".join(missing)
    result["compatible"] = not missing and result["imports"] and result["data_filter"]
    if result["compatible"]:
        parts = {part.lower() for part in Path(result["resolved"]).parts}
        result["stable"] = not result["venv"] and "envs" not in parts
    return result


def compatible_python(path):
    return probe_python(path)["compatible"]


def _python_roots(environ, home):
    home = Path(home or environ.get("HOME") or str(Path.home()))
    uv = Path(environ.get("UV_PYTHON_INSTALL_DIR") or (home / ".local/share/uv/python"))
    explicit_brew = environ.get("HOMEBREW_PREFIX")
    if Path("/opt/homebrew").is_dir():
        brew_default = "/opt/homebrew"
    elif Path("/home/linuxbrew/.linuxbrew").is_dir():
        brew_default = "/home/linuxbrew/.linuxbrew"
    else:
        brew_default = "/usr/local"
    brew_candidate = Path(explicit_brew or brew_default)
    brew = (brew_candidate if explicit_brew or (brew_candidate / "bin/brew").is_file()
            else Path("/__renorm_no_homebrew__"))
    conda = [
        environ.get("CONDA_PREFIX"),
        str(home / "miniforge3/bin/python3"),
        str(home / "mambaforge/bin/python3"),
        str(home / "miniconda3/bin/python3"),
        str(home / "anaconda3/bin/python3"),
        "/opt/homebrew/Caskroom/miniforge/base/bin/python3",
        "/opt/miniconda3/bin/python3",
        "/opt/miniforge3/bin/python3",
    ]
    return uv, brew, [path for path in conda if path]


def _glob_pythons(root):
    patterns = ("python3", "python3.1[0-9]", "python3.[0-9]")
    result = []
    for pattern in patterns:
        try:
            result.extend(root.glob(pattern))
        except OSError:
            pass
    return sorted({str(path) for path in result if path.is_file()}, reverse=True)


def _infer_source(path, fallback, uv, brew):
    resolved = Path(_path_key(path))
    if _is_within(resolved, uv):
        return "uv"
    if any(part in ("miniforge3", "miniconda3", "anaconda3", "miniforge", "conda") or
           part == "envs" for part in resolved.parts):
        return "conda"
    if _is_within(resolved, brew) or "/Cellar/" in str(resolved):
        return "homebrew"
    if resolved.parent == Path("/usr/bin") or str(resolved).startswith("/usr/lib/"):
        return "system"
    return fallback


def path_source(path, environ=None, home=None):
    """Classify a path by likely installation origin (system/Homebrew/uv/conda)."""
    environ = dict(os.environ if environ is None else environ)
    uv, brew, _ = _python_roots(environ, home)
    return _infer_source(path, "path", uv, brew)


def _path_candidates(environ):
    """Return every executable python3 candidate along PATH, in PATH order."""
    names = ("python3.15", "python3.14", "python3.13", "python3.12",
             "python3.11", "python3")
    result = []
    seen = set()
    for directory in environ.get("PATH", "").split(os.pathsep):
        if not directory or not os.path.isabs(directory):
            continue
        for name in names:
            candidate = os.path.join(directory, name)
            if candidate in seen:
                continue
            try:
                if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                    seen.add(candidate)
                    result.append((candidate, "path"))
            except OSError:
                pass
    return result


def _candidate_paths(environ, home):
    uv, brew, conda = _python_roots(environ, home)
    path_entries = _path_candidates(environ)
    homebrew = [
        str(brew / "bin/python3"),
        *(_glob_pythons(brew / "bin")),
        *sorted((str(path) for path in brew.glob("opt/python@*/bin/python3*")
                 if path.is_file() and not path.name.endswith("-config")), reverse=True),
    ]
    try:
        uv_entries = sorted((str(path) for path in uv.glob("cpython-*/bin/python3")
                             if path.is_file()), reverse=True)
    except OSError:
        uv_entries = []
    candidates = []
    seen = set()
    for path, source in (
        (sys.executable, "current"),
        *path_entries,
        *((path, "homebrew") for path in homebrew),
        *((path, "uv") for path in uv_entries),
        *((path, "conda") for path in conda),
        ("/usr/bin/python3", "system"),
        ("/usr/local/bin/python3", "system"),
    ):
        if not path:
            continue
        path = str(path)
        resolved = _path_key(path)
        if resolved in seen:
            continue
        seen.add(resolved)
        source = _infer_source(path, source, uv, brew)
        candidates.append((path, source))
    return candidates


def _discovery_key(info, distinct_venvs):
    if distinct_venvs and info.get("venv"):
        return (info.get("resolved"), info.get("prefix"), info.get("base_prefix"))
    return info.get("resolved") or info.get("path")


def discover(environ=None, home=None, *, probe=None, distinct_venvs=False):
    """Return every discovered interpreter with source, version and compatibility."""
    environ = dict(os.environ if environ is None else environ)
    probe = probe if probe is not None else probe_python
    entries, seen = [], {}
    probe_cache = {}

    def probe_once(path):
        key = str(path)
        if key not in probe_cache:
            probe_cache[key] = probe(path)
        value = probe_cache[key]
        return dict(value) if isinstance(value, dict) else value

    current_key = _discovery_key(probe_once(sys.executable), distinct_venvs)

    def add(path, source, environment=False):
        if not path:
            return
        info = probe_once(path)
        if not isinstance(info, dict):
            return
        key = _discovery_key(info, distinct_venvs)
        if key in seen:
            existing = seen[key]
            existing["environment"] = existing.get("environment") or environment
            existing["current"] = existing.get("current") or (key == current_key)
            return
        info.update({
            "source": source,
            "environment": bool(environment),
            "current": key == current_key,
        })
        seen[key] = info
        entries.append(info)

    explicit = environ.get("RENORM_PYTHON")
    if explicit:
        add(explicit, "environment", True)
    for path, source in _candidate_paths(environ, home):
        add(path, source)
    return entries


def _auto_priority(entries):
    """Order eligible stable entries by Auto priority without probing."""
    current = [entry for entry in entries if entry.get("current")]
    preferred = [entry for entry in entries
                 if not entry.get("current")
                 and tuple(entry.get("version") or ())[:2] == (3, 12)]
    rest = [entry for entry in entries
            if not entry.get("current")
            and tuple(entry.get("version") or ())[:2] != (3, 12)]
    return current + preferred + sorted(
        rest, key=lambda entry: tuple(entry.get("version") or ()), reverse=True)


def _no_stable_candidate_message(candidates):
    details = []
    for entry in candidates:
        reason = entry.get("error") or (
            "unstable interpreter" if not entry.get("stable") else "incompatible")
        details.append("{} ({}): {}".format(
            entry.get("path", "unknown"),
            entry.get("version_text") or entry.get("version") or "unavailable",
            reason))
    return (
        "{} is required. No compatible stable interpreter is available. "
        "Probed candidates: {}. Install a compatible Python with the required "
        "standard library and curses, set RENORM_PYTHON to a compatible interpreter "
        "for one run, or run `renorm manage python --set PATH` with a compatible "
        "maintenance interpreter.".format(REQUIREMENT, "; ".join(details) or "none"))


def _stable_candidate(candidates):
    stable = [entry for entry in candidates
              if entry.get("compatible") and entry.get("stable")
              and not entry.get("environment")]
    if not stable:
        raise RuntimeError(_no_stable_candidate_message(candidates))
    return _auto_priority(stable)[0]


def _auto_selection(environ, home, verify):
    """Select Auto candidate lazily: metadata decides order, full probes stop early."""
    current = dict(verify(sys.executable))
    current["current"] = True
    current["path"] = str(sys.executable)
    current["resolved"] = current.get("resolved") or _path_key(sys.executable)
    if (current.get("compatible") and current.get("stable")
            and not current.get("environment")):
        uv, brew, _ = _python_roots(environ, home)
        current["source"] = _infer_source(sys.executable, "current", uv, brew)
        return current
    current_resolved = _path_key(sys.executable)
    metadata = []
    for path, source in _candidate_paths(environ, home):
        if _path_key(path) == current_resolved:
            continue
        entry = probe_metadata(path)
        entry["source"] = source
        entry["current"] = False
        metadata.append(entry)
    potential = [entry for entry in metadata if entry.get("potential_stable")]
    for candidate in _auto_priority(potential):
        full = dict(verify(candidate["path"]))
        full["source"] = candidate["source"]
        full["current"] = False
        full["path"] = candidate["path"]
        full["resolved"] = full.get("resolved") or candidate.get("resolved")
        for index, entry in enumerate(metadata):
            if entry is candidate:
                metadata[index] = full
                break
        if (full.get("compatible") and full.get("stable")
                and not full.get("environment")):
            return full
    raise RuntimeError(_no_stable_candidate_message([current] + metadata))


def auto_python(environ=None, home=None):
    """Select a stable automatic candidate, ignoring any one-run override."""
    environ = dict(os.environ if environ is None else environ)
    environ.pop("RENORM_PYTHON", None)
    return _auto_selection(environ, home, probe_python)


def config_file(environ=None):
    """Locate the user configuration file without importing application code."""
    environ = dict(os.environ if environ is None else environ)
    home_value = environ.get("HOME")
    if sys.platform == "darwin" and environ.get("RENORM_OUTER_HOME"):
        home_value = environ["RENORM_OUTER_HOME"]
    home = Path(home_value) if home_value else Path.home()
    value = environ.get("RENORM_ORIGINAL_XDG_CONFIG_HOME",
                        environ.get("XDG_CONFIG_HOME"))
    base = Path(value) if value and os.path.isabs(value) else home / ".config"
    return base / "renormterm" / "config.json"


def _config_selection(path):
    if not path:
        return "auto", None
    try:
        config_path = Path(path)
        if config_path.is_symlink():
            return "auto", None
        data = json.loads(config_path.read_text())
    except (OSError, ValueError):
        return "auto", None
    value = data.get("python") if isinstance(data, dict) else None
    if not isinstance(value, dict):
        return "auto", None
    mode = value.get("mode", "auto")
    selected = value.get("path")
    if mode == "explicit" and isinstance(selected, str) and selected and Path(selected).is_absolute():
        return "explicit", selected
    return "auto", None


def resolve_python(config_path=None, environ=None, home=None, *, probe=None):
    """Resolve the single effective interpreter and any Explicit fallback state."""
    environ = dict(os.environ if environ is None else environ)
    verify = probe if probe is not None else probe_python
    cache = {}

    def cached(path):
        key = str(path)
        if key not in cache:
            cache[key] = verify(path)
        return dict(cache[key])

    mode, configured_path = _config_selection(config_path)
    result = {
        "path": None,
        "source": None,
        "config_mode": mode,
        "config_path": configured_path,
        "configured_error": None,
        "fallback": False,
        "override": bool(environ.get("RENORM_PYTHON")),
        "candidates": [],
    }
    explicit = environ.get("RENORM_PYTHON")
    if explicit:
        info = cached(explicit)
        if not info.get("compatible"):
            detail = info.get("error") or "not compatible"
            raise RuntimeError("RENORM_PYTHON must point to {}: {}".format(REQUIREMENT, detail))
        result.update(path=str(Path(explicit).absolute()), source="environment")
        return result

    if mode == "explicit" and configured_path:
        info = cached(configured_path)
        if info.get("compatible"):
            result.update(path=str(Path(configured_path).absolute()), source="config")
            return result
        detail = info.get("error") or "not compatible"
        result["configured_error"] = (
            "configured Python is unavailable or incompatible ({}): {}".format(
                configured_path, detail))

    try:
        preferred = _auto_selection(environ, home, cached)
    except RuntimeError as error:
        if result["configured_error"]:
            raise RuntimeError(result["configured_error"] + "; additionally " + str(error))
        raise
    result.update(path=preferred["path"], source=preferred["source"])
    if result["configured_error"]:
        result["fallback"] = True
    return result


def select_python(config_path=None, environ=None, home=None, *, probe=None):
    """Return the selected absolute path; warn when Explicit uses maintenance fallback."""
    resolved = resolve_python(config_path, environ, home, probe=probe)
    if resolved["configured_error"]:
        print("renorm: " + resolved["configured_error"]
              + "; using {} as a maintenance interpreter only".format(resolved["path"]),
              file=sys.stderr)
    return resolved["path"]


def maintenance_invocation(arguments):
    """Return True when argv may run with a maintenance substitute interpreter."""
    if not arguments:
        return False
    action = arguments[0]
    if action in ("-h", "--help", "help", "--version"):
        return True
    if action in ("manage", "install", "deploy", "uninstall", "clean",
                  "deps", "python", "doctor", "settings"):
        return True
    # Internal entry points used by Manager, Settings and reviewed operations.
    if action in ("_manager", "_manager-open", "_manager-run",
                  "_settings", "_settings-open", "_apply-upgrade",
                  "_manage", "_commit", "_terminal_list", "_terminal_cwd",
                  "_terminal_history", "_terminal_rename", "_terminal_close"):
        return True
    return False


def set_python(path):
    """Validate an explicit interpreter path without changing configuration."""
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        raise RuntimeError("The Python path must be absolute")
    info = probe_python(candidate)
    if not info["compatible"]:
        raise RuntimeError("{} is not usable: {}".format(candidate, info["error"]))
    return info
