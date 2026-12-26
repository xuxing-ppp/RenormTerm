#!/usr/bin/env python3
"""Python runtime compatibility, discovery, selection and thin-entry contracts."""

import ast
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import venv

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

import renorm_config
import renorm_maintenance
import renorm_python
from renorm_config import Catalog


def load_app():
    loader = SourceFileLoader("renorm_python_fixture", str(ROOT / "bin/renorm_app.py"))
    spec = spec_from_loader(loader.name, loader)
    module = module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


def fake_python(base, body, name="python3"):
    path = base / name
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)
    return path


def isolated_environment(base):
    for name in ("home", "config", "data", "state", "cache", "run", "tmp", "bin"):
        (base / name).mkdir(mode=0o700, parents=True)
    python = base / "bin/python3"
    python.symlink_to(Path(sys.executable).resolve())
    env = {
        "HOME": str(base / "home"),
        "USER": os.environ.get("USER", "renormtest"),
        "LOGNAME": os.environ.get("LOGNAME", os.environ.get("USER", "renormtest")),
        "XDG_CONFIG_HOME": str(base / "config"),
        "XDG_DATA_HOME": str(base / "data"),
        "XDG_STATE_HOME": str(base / "state"),
        "XDG_CACHE_HOME": str(base / "cache"),
        "XDG_RUNTIME_DIR": str(base / "run"),
        "TMPDIR": str(base / "tmp"),
        "PATH": str(base / "bin") + os.pathsep + os.defpath,
        # Keep discovery away from a developer's real uv cache in entry tests.
        "UV_PYTHON_INSTALL_DIR": str(base / "no-uv-python"),
        "TERM": "xterm-256color",
        "LC_ALL": "C",
        "LANG": "C",
        "TZ": "UTC",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }
    return env


def write_config(env, python):
    config = Catalog(ROOT).default_config()
    config["python"] = python
    path = Path(env["XDG_CONFIG_HOME"]) / "renormterm/config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2) + "\n")
    return path


def run_entry(env, *arguments, executable=sys.executable):
    return subprocess.run(
        [str(executable), "-B", str(ROOT / "bin/renorm"), *map(str, arguments)],
        env=env, cwd=env.get("HOME", str(ROOT)), text=True,
        capture_output=True, timeout=60,
    )


class PythonRuntimeTests(unittest.TestCase):
    def test_minimum_version_and_standard_library_probe(self):
        info = renorm_python.probe_python(sys.executable)
        self.assertTrue(info["compatible"], info["error"])
        self.assertEqual(info["missing"], [])
        self.assertGreaterEqual(tuple(info["version"]), (3, 11))
        self.assertTrue(info["data_filter"])
        self.assertEqual(renorm_python.PROBE_MODULES,
                         ("curses", "_curses", "ctypes", "fcntl",
                          "gzip", "hashlib", "tarfile", "zipfile"))
        self.assertNotIn("compile(", renorm_python._PROBE)
        metadata = renorm_python.probe_metadata(sys.executable)
        self.assertTrue(metadata["potential_stable"])
        self.assertFalse(metadata["compatible"])
        self.assertFalse(metadata["imports"])
        self.assertEqual(metadata["version"], tuple(sys.version_info[:3]))

    def test_old_or_incomplete_interpreter_is_rejected(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            old = fake_python(base, """cat <<'JSON'
{"version": [3, 10, 0], "version_text": "3.10.0", "prefix": "/x", "base_prefix": "/x", "venv": false, "imports": true, "data_filter": true}
JSON""")
            info = renorm_python.probe_python(old)
            self.assertFalse(info["compatible"])
            self.assertIn("3.11", info["error"])
            missing = fake_python(base, """cat <<'JSON'
{"version": [3, 12, 0], "version_text": "3.12.0", "prefix": "/x", "base_prefix": "/x", "venv": false, "imports": true, "data_filter": false}
JSON""")
            info = renorm_python.probe_python(missing)
            self.assertFalse(info["compatible"])
            self.assertIn("tarfile", info["error"])
            no_curses = fake_python(base, """cat <<'JSON'
{"version": [3, 12, 0], "version_text": "3.12.0", "prefix": "/x", "base_prefix": "/x", "venv": false, "imports": false, "import_error": "No module named '_curses'", "data_filter": true}
JSON""", name="python3-nocurses")
            info = renorm_python.probe_python(no_curses)
            self.assertFalse(info["compatible"])
            self.assertIn("_curses", info["error"])

    def test_runtime_probe_is_lightweight_and_source_syntax_is_release_checked(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            broken = base / "broken_application.py"
            broken.write_text("def broken(:\n    pass\n")
            with patch.object(renorm_python, "_application_sources", return_value=[str(broken)]):
                info = renorm_python.probe_python(sys.executable)
            self.assertTrue(info["compatible"], info["error"])
            with self.assertRaises(RuntimeError):
                renorm_python.validate_application_sources([str(broken)])
            with self.assertRaisesRegex(RuntimeError, "not compatible"):
                renorm_python.validate_python_source("future.py", b"type Alias = int\n")
        self.assertGreaterEqual(renorm_python.validate_application_sources(), 28)
        self.assertIn("bin/renorm_app.py", "\n".join(renorm_python._application_sources()))

    def _fake_candidate(self, path, version, compatible=True, stable=True, error=""):
        return {
            "path": path, "resolved": path, "version": tuple(version),
            "version_text": ".".join(map(str, version)), "compatible": compatible,
            "stable": stable, "venv": False, "missing": [] if compatible else [error],
            "error": error, "data_filter": compatible, "imports": compatible,
        }

    def _fake_metadata(self, path, version):
        return {
            "path": path, "resolved": path, "version": tuple(version),
            "version_text": ".".join(map(str, version)), "venv": False,
            "conda": False, "error": "", "missing": [], "stable": False,
            "compatible": False, "potential_stable": True,
        }

    def test_auto_selection_full_probes_only_priority_candidates(self):
        first, second, third = "/fake/3.15/python3", "/fake/3.12/python3", "/fake/3.13/python3"
        metadata = {first: self._fake_metadata(first, (3, 15, 0)),
                    second: self._fake_metadata(second, (3, 12, 0)),
                    third: self._fake_metadata(third, (3, 13, 0))}
        old_current = self._fake_candidate(sys.executable, (3, 9, 0), False, False,
                                           "requires Python 3.11+")
        calls = []

        def probe(path):
            calls.append(path)
            if path == sys.executable:
                return dict(old_current)
            if path == first:
                return self._fake_candidate(path, (3, 15, 0))
            if path == second:
                return self._fake_candidate(path, (3, 12, 0))
            if path == third:
                return self._fake_candidate(path, (3, 13, 0))
            raise AssertionError(path)

        with TemporaryDirectory() as folder, \
                patch.object(renorm_python, "_candidate_paths",
                             return_value=[(sys.executable, "current"),
                                           (first, "uv"), (second, "uv"), (third, "uv")]), \
                patch.object(renorm_python, "probe_metadata",
                             side_effect=lambda path: dict(metadata[path])), \
                patch.dict(os.environ, {"RENORM_PYTHON": ""}):
            resolved = renorm_python.resolve_python(
                config_path=Path(folder) / "none.json", probe=probe)
        self.assertEqual(resolved["path"], second)
        self.assertEqual(resolved["source"], "uv")
        self.assertEqual(calls, [sys.executable, second])

    def test_auto_selection_skips_incompatible_preferred_candidate(self):
        first, second, third = "/fake/3.12/python3", "/fake/3.15/python3", "/fake/3.13/python3"
        metadata = {first: self._fake_metadata(first, (3, 12, 0)),
                    second: self._fake_metadata(second, (3, 15, 0)),
                    third: self._fake_metadata(third, (3, 13, 0))}
        old_current = self._fake_candidate(sys.executable, (3, 9, 0), False, False,
                                           "requires Python 3.11+")
        calls = []

        def probe(path):
            calls.append(path)
            if path == sys.executable:
                return dict(old_current)
            if path == first:
                return self._fake_candidate(path, (3, 12, 0), False, False,
                                            "standard library _curses: missing")
            if path == second:
                return self._fake_candidate(path, (3, 15, 0))
            raise AssertionError("full probe reached unused lower-priority candidate: " + path)

        with TemporaryDirectory() as folder, \
                patch.object(renorm_python, "_candidate_paths",
                             return_value=[(sys.executable, "current"),
                                           (first, "uv"), (second, "uv"), (third, "uv")]), \
                patch.object(renorm_python, "probe_metadata",
                             side_effect=lambda path: dict(metadata[path])), \
                patch.dict(os.environ, {"RENORM_PYTHON": ""}):
            resolved = renorm_python.resolve_python(
                config_path=Path(folder) / "none.json", probe=probe)
        self.assertEqual(resolved["path"], second)
        self.assertEqual(calls, [sys.executable, first, second])

    def test_manager_discovery_enumerates_all_candidates(self):
        paths = [("/probe/one/python3", "path"), ("/probe/two/python3", "path")]
        seen = []

        def probe(path):
            seen.append(path)
            return self._fake_candidate(path, (3, 12, 0),
                                        path != "/probe/two/python3", True,
                                        "" if path != "/probe/two/python3" else "missing _curses")

        with patch.object(renorm_python, "_candidate_paths",
                          return_value=[(sys.executable, "current"), *paths]):
            entries = renorm_python.discover(
                environ={"PATH": ""}, probe=probe)
        self.assertIn(sys.executable, seen)
        self.assertEqual([path for path, _source in paths],
                         [path for path in seen if path in dict(paths)])
        self.assertEqual({entry["path"] for entry in entries},
                         {sys.executable, "/probe/one/python3", "/probe/two/python3"})

    def test_path_candidates_enumerate_all_entries_in_order(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            first, second = base / "first", base / "second"
            first.mkdir()
            second.mkdir()
            for directory in (first, second):
                (directory / "python3").write_text("#!/bin/sh\nexit 1\n")
                (directory / "python3").chmod(0o755)
            entries = renorm_python._path_candidates({"PATH": f"{first}:{second}"})
            self.assertEqual([path for path, _source in entries],
                             [str(first / "python3"), str(second / "python3")])

    def test_discovery_deduplicates_and_marks_current(self):
        entries = renorm_python.discover(environ={"PATH": os.defpath})
        keys = [entry["resolved"] for entry in entries]
        self.assertEqual(len(keys), len(set(keys)))
        current = next(entry for entry in entries if entry["current"])
        self.assertTrue(current["compatible"])
        self.assertIn(current["source"], ("uv", "system", "homebrew", "conda", "path",
                                          "current", "environment"))
        self.assertNotIn("recorded", current)

    def test_status_reuses_exact_probes_and_keeps_equivalent_aliases_collapsed(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            interpreter = getattr(sys, "_base_executable", sys.executable)
            alias = base / "python3"
            alias.symlink_to(interpreter)
            app = SimpleNamespace(CONFIG=base)
            config = Catalog(ROOT).default_config()
            paths = [(interpreter, "uv"), (interpreter, "current"), (str(alias), "path")]
            with patch.object(sys, "executable", interpreter), \
                    patch.dict(os.environ, {"RENORM_PYTHON": ""}), \
                    patch.object(renorm_python, "_candidate_paths", return_value=paths), \
                    patch.object(renorm_python, "probe_python", wraps=renorm_python.probe_python) as probe:
                report = renorm_maintenance.python_status(app, config)
            self.assertEqual([str(call.args[0]) for call in probe.call_args_list],
                             [interpreter, str(alias)])
            self.assertEqual([entry["path"] for entry in report["candidates"]], [interpreter])
            self.assertEqual(report["effective"]["path"], interpreter)
            self.assertFalse(report["fallback"])

    def test_status_reports_effective_venv_evidence_from_the_selected_entry(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            first, second = (base / name / "bin/python3" for name in ("first", "second"))
            for path in (first, second):
                venv.EnvBuilder(symlinks=True, with_pip=False).create(path.parent.parent)
            self.assertEqual(first.resolve(), second.resolve())

            app = SimpleNamespace(CONFIG=base)
            config = Catalog(ROOT).default_config()
            config["python"] = {"mode": "explicit", "path": str(second)}
            renorm_config.config_path(app).write_text(json.dumps(config))
            paths = [(sys.executable, "current"), (str(first), "path"), (str(second), "path")]
            staged = Catalog(ROOT).default_config()
            with patch.dict(os.environ, {"RENORM_PYTHON": ""}), \
                    patch.object(renorm_python, "_candidate_paths", return_value=paths):
                report = renorm_maintenance.python_status(app, staged)
            entries = {entry["path"]: entry for entry in report["candidates"]}
            self.assertTrue(entries[sys.executable]["current"])
            for path in (first, second):
                self.assertTrue(entries[str(path)]["venv"])
                self.assertFalse(entries[str(path)]["current"])
            self.assertEqual(report["configuration"]["mode"], "auto")
            self.assertEqual(report["effective"]["path"], str(second))
            self.assertEqual(report["effective"]["source"], "config")
            self.assertTrue(report["effective"]["compatible"])
            self.assertFalse(report["effective"]["stable"])

    def test_environment_override_and_auto_ignore(self):
        env = dict(os.environ, RENORM_PYTHON=sys.executable)
        resolved = renorm_python.resolve_python(environ=env)
        self.assertEqual(Path(resolved["path"]).resolve(), Path(sys.executable).resolve())
        self.assertEqual(resolved["source"], "environment")
        self.assertFalse(resolved["fallback"])
        with self.assertRaisesRegex(RuntimeError, "RENORM_PYTHON"):
            renorm_python.resolve_python(environ=dict(env, RENORM_PYTHON="/nonexistent/python"))
        selected = renorm_python.auto_python(environ=dict(env, RENORM_PYTHON="/nonexistent/python"))
        self.assertTrue(selected["compatible"])

    def test_explicit_config_and_invalid_selection_fallback(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            config = base / "config.json"
            config.write_text(json.dumps({"python": {
                "mode": "explicit", "path": sys.executable}}))
            resolved = renorm_python.resolve_python(config_path=config)
            self.assertEqual(resolved["source"], "config")
            self.assertEqual(Path(resolved["path"]).resolve(), Path(sys.executable).resolve())
            self.assertFalse(resolved["fallback"])

            config.write_text(json.dumps({"python": {
                "mode": "explicit", "path": str(base / "missing-python")}}))
            before = config.read_bytes()
            resolved = renorm_python.resolve_python(config_path=config)
            self.assertTrue(resolved["fallback"])
            self.assertIsNotNone(resolved["configured_error"])
            self.assertIn("missing-python", resolved["configured_error"])
            self.assertTrue(resolved["path"])
            self.assertEqual(config.read_bytes(), before)

    def test_auto_prefers_python_312_when_no_current(self):
        def entry(path, version):
            return {"path": path, "version": tuple(version), "version_text": ".".join(map(str, version)),
                    "compatible": True, "stable": True, "recorded": False, "current": False,
                    "environment": False, "source": "uv", "error": ""}
        selected = renorm_python._stable_candidate([
            entry("/uv/3.15/python3", (3, 15, 0)),
            entry("/uv/3.12/python3", (3, 12, 16)),
        ])
        self.assertEqual(selected["path"], "/uv/3.12/python3")

    def test_no_candidates_gives_capability_candidate_and_recovery_details(self):
        rejected = {"compatible": False, "stable": False, "version": (3, 9, 0),
                    "version_text": "3.9.0",
                    "error": "requires Python 3.11+; standard library _curses: missing",
                    "missing": ["requires Python 3.11+"], "path": "/probe/python3",
                    "resolved": "/probe/python3", "source": "system"}
        metadata = {
            "path": "/system/python3", "resolved": "/system/python3",
            "version": (3, 10, 0), "version_text": "3.10.0", "venv": False,
            "conda": False, "stable": False, "compatible": False,
            "potential_stable": False, "missing": [],
            "error": "requires Python 3.11+; standard library _curses: missing",
        }
        with patch.dict(os.environ, {"RENORM_PYTHON": ""}), \
                patch.object(renorm_python, "_candidate_paths",
                             return_value=[(sys.executable, "current"),
                                           ("/system/python3", "path")]), \
                patch.object(renorm_python, "probe_metadata", return_value=metadata), \
                patch.object(renorm_python, "probe_python", return_value=rejected):
            with self.assertRaises(RuntimeError) as caught:
                renorm_python.resolve_python()
        message = str(caught.exception)
        for expected in ("3.11", "/system/python3", "requires Python 3.11+",
                         "Probed candidates", "RENORM_PYTHON", "renorm manage python --set"):
            self.assertIn(expected, message)

    def test_configuration_normalizes_python_selection(self):
        catalog = Catalog(ROOT)
        config = catalog.default_config()
        self.assertEqual(config["python"], {"mode": "auto", "path": None})
        explicit = dict(config, python={"mode": "explicit", "path": sys.executable})
        self.assertEqual(catalog.normalized(explicit)["python"],
                         {"mode": "explicit", "path": sys.executable})
        with self.assertRaisesRegex(RuntimeError, "absolute"):
            catalog.normalized(dict(config, python={"mode": "explicit", "path": "python3"}))
        with self.assertRaisesRegex(RuntimeError, "mode"):
            catalog.normalized(dict(config, python={"mode": "unknown"}))

    def test_maintenance_selection_saves_only_config_and_rejects_active(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            app = load_app()
            self.addCleanup(lambda: sys.modules.pop("renorm_python_fixture", None))
            with patch.multiple(
                    app,
                    HOME=base / "home",
                    CONFIG=base / "config/renormterm",
                    DATA=base / "data/renormterm",
                    STATE=base / "state/renormterm",
                    CACHE=base / "cache/renormterm",
                    RUNTIME_DATA=base / "data/renormterm/runtime",
                    MANIFEST=base / "state/renormterm/deployment.json",
                    ENTRY=base / "home/.local/bin/renorm",
                    host=SimpleNamespace(DARWIN=False, LINUX=True, MANAGED=False)), \
                    patch.object(renorm_maintenance, "activity", return_value={
                        "status": "inactive", "sessions": [], "terminals": [],
                        "workspaces": [], "unknown": False}):
                config_path = base / "config/renormterm/config.json"
                config_path.parent.mkdir(parents=True)
                config_path.write_text(json.dumps(Catalog(ROOT).default_config(), indent=2) + "\n")
                manifest = base / "state/renormterm/deployment.json"
                manifest.parent.mkdir(parents=True)
                original_manifest = json.dumps({"root": str(base), "links": {}, "python": "/old/python"}) + "\n"
                manifest.write_text(original_manifest)
                result = renorm_maintenance.set_python(app, sys.executable)
                self.assertEqual(result["choice"]["mode"], "explicit")
                saved = renorm_config.load(app, Catalog(ROOT))
                self.assertEqual(saved["python"],
                                 {"mode": "explicit", "path": str(Path(sys.executable).absolute())})
                self.assertEqual(manifest.read_text(), original_manifest)
                before = renorm_config.config_path(app).read_bytes()
                with self.assertRaisesRegex(RuntimeError, "not usable"):
                    renorm_maintenance.set_python(app, str(base / "missing-python"))
                self.assertEqual(renorm_config.config_path(app).read_bytes(), before)
                renorm_maintenance.set_python(app, "auto")
                self.assertEqual(renorm_config.load(app, Catalog(ROOT))["python"]["mode"], "auto")
                self.assertEqual(manifest.read_text(), original_manifest)
                before = renorm_config.config_path(app).read_bytes()
                with patch.object(renorm_maintenance, "activity", return_value={
                        "status": "active", "sessions": ["live-workspace"],
                        "terminals": [], "workspaces": [], "unknown": False}):
                    with self.assertRaisesRegex(RuntimeError, "Close running"):
                        renorm_maintenance.set_python(app, sys.executable)
                self.assertEqual(renorm_config.config_path(app).read_bytes(), before)

    def test_bootstrap_configuration_does_not_require_loaded_config(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            env = isolated_environment(base)
            env["RENORM_PYTHON"] = sys.executable
            result = run_entry(env, "manage", "python", "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["effective"]["source"], "environment")
            self.assertTrue(report["effective"]["compatible"])
            self.assertNotIn("recorded", report)
            self.assertFalse(renorm_config.config_path(
                SimpleNamespace(CONFIG=base / "config/renormterm")).exists())

    def test_thin_entry_is_old_python_syntax_and_reexecs_selected(self):
        for name in ("renorm", "renorm_python.py"):
            source = (ROOT / "bin" / name).read_text()
            ast.parse(source, filename=name, feature_version=(3, 8))
        with TemporaryDirectory() as folder:
            base = Path(folder)
            env = isolated_environment(base)
            env["RENORM_PYTHON"] = sys.executable
            system_python = Path("/usr/bin/python3")
            executable = system_python if system_python.is_file() else Path(sys.executable)
            result = run_entry(env, "--help", executable=executable)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("RenormTerm", result.stdout)
            self.assertFalse((base / "config/renormterm/config.json").exists())
            self.assertFalse((base / "state/renormterm/deployment.json").exists())

    def test_thin_entry_preserves_selected_venv_even_with_same_binary(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            env = isolated_environment(base)
            venv.EnvBuilder(symlinks=True, with_pip=False).create(base / "selected")
            selected = base / "selected/bin/python3"
            self.assertTrue(selected.samefile(sys.executable))
            write_config(env, {"mode": "explicit", "path": str(selected)})
            result = run_entry(env, "manage", "python", "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            candidates = json.loads(result.stdout)["candidates"]
            self.assertIn(str(selected), [row["path"] for row in candidates if row["current"]])

    def test_thin_entry_selects_before_loading_application(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            env = isolated_environment(base)
            env["RENORM_PYTHON"] = "/nonexistent/python"
            result = run_entry(env, "--help")
            self.assertEqual(result.returncode, 1)
            self.assertIn("RENORM_PYTHON", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertNotIn("Usage: renorm", result.stdout)
            self.assertFalse((base / "state/renormterm").exists())

    def test_manifest_python_is_not_a_selection_source(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            env = isolated_environment(base)
            manifest = base / "state/renormterm/deployment.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({
                "root": str(ROOT), "links": {},
                "python": "/nonexistent/legacy-python",
            }) + "\n")
            result = run_entry(env, "--help")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("RenormTerm", result.stdout)

            app = SimpleNamespace(CONFIG=base / "config/renormterm")
            config = Catalog(ROOT).default_config()
            report = renorm_maintenance.python_status(app, config)
            self.assertTrue(report["effective"]["compatible"])
            self.assertNotIn("legacy-python", json.dumps(report))

    def test_explicit_invalid_uses_maintenance_fallback_only(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            env = isolated_environment(base)
            project = base / "project"
            project.mkdir()
            missing = str(base / "missing-python")
            config = write_config(env, {"mode": "explicit", "path": missing})
            before = config.read_bytes()

            allowed = run_entry(env, "manage", "python", "--json")
            self.assertEqual(allowed.returncode, 0, allowed.stderr)
            self.assertIn("maintenance interpreter only", allowed.stderr)
            self.assertIn(missing, allowed.stderr)
            report = json.loads(allowed.stdout)
            self.assertTrue(report["fallback"])
            self.assertEqual(report["configuration"]["mode"], "explicit")
            self.assertEqual(report["configuration"]["selected"], missing)
            self.assertEqual(config.read_bytes(), before)

            blocked = run_entry(env, project)
            self.assertEqual(blocked.returncode, 1)
            self.assertIn("configured Python", blocked.stderr)
            self.assertIn("workspace", blocked.stderr)
            self.assertEqual(config.read_bytes(), before)
            self.assertFalse((base / "state/renormterm/deployment.json").exists())

            fixed = run_entry(env, "manage", "python", "--set", sys.executable)
            self.assertEqual(fixed.returncode, 0, fixed.stderr)
            saved = json.loads(config.read_text())
            self.assertEqual(saved["python"]["mode"], "explicit")
            self.assertEqual(saved["python"]["path"], str(Path(sys.executable).absolute()))
            self.assertEqual(saved["dependencies"], Catalog(ROOT).default_config()["dependencies"])
            checked = run_entry(env, "manage", "python", "--json")
            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertNotIn("maintenance interpreter only", checked.stderr)
            self.assertFalse(json.loads(checked.stdout)["fallback"])
            self.assertEqual(json.loads(checked.stdout)["effective"]["source"], "config")

    def test_environment_override_is_validated_and_not_persisted(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            env = isolated_environment(base)
            env["RENORM_PYTHON"] = sys.executable
            result = run_entry(env, "--help")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((base / "config/renormterm/config.json").exists())
            env["RENORM_PYTHON"] = "/nonexistent/python"
            result = run_entry(env, "--help")
            self.assertEqual(result.returncode, 1)
            self.assertIn("RENORM_PYTHON", result.stderr)
            self.assertIn("Python 3.11+", result.stderr)
            self.assertFalse((base / "config/renormterm/config.json").exists())

    def test_workspace_children_inherit_the_selected_interpreter(self):
        app = load_app()
        self.addCleanup(lambda: sys.modules.pop("renorm_python_fixture", None))
        with patch.dict(os.environ, {"RENORM_PYTHON": "/stale/override"}):
            editor = app.editor_env()
            terminal = app.terminal_env()
        self.assertEqual(editor["RENORM_PYTHON"], sys.executable)
        self.assertEqual(terminal["RENORM_PYTHON"], sys.executable)


if __name__ == "__main__":
    unittest.main()
