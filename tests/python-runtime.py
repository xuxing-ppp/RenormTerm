#!/usr/bin/env python3
"""Python runtime compatibility, discovery and selection contracts."""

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
    loader = SourceFileLoader("renorm_python_fixture", str(ROOT / "bin/renorm"))
    spec = spec_from_loader(loader.name, loader)
    module = module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


def fake_python(base, body):
    path = base / "python3"
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)
    return path


class PythonRuntimeTests(unittest.TestCase):
    def test_minimum_version_and_standard_library_probe(self):
        info = renorm_python.probe_python(sys.executable)
        self.assertTrue(info["compatible"], info["error"])
        self.assertGreaterEqual(tuple(info["version"]), (3, 11))
        self.assertTrue(info["data_filter"])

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

    def test_discovery_deduplicates_and_marks_current(self):
        entries = renorm_python.discover()
        keys = [entry["resolved"] for entry in entries]
        self.assertEqual(len(keys), len(set(keys)))
        current = next(entry for entry in entries if entry["current"])
        self.assertTrue(current["compatible"])
        self.assertIn(current["source"], ("uv", "system", "homebrew", "conda", "path",
                                          "current", "environment"))

    def test_status_reuses_exact_probes_and_keeps_equivalent_aliases_collapsed(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            interpreter = getattr(sys, "_base_executable", sys.executable)
            alias = base / "python3"
            alias.symlink_to(interpreter)
            app = SimpleNamespace(CONFIG=base, manifest=lambda: {"python": interpreter})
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

    def test_status_reports_effective_venv_evidence_from_the_selected_entry(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            first, second = (base / name / "bin/python3" for name in ("first", "second"))
            for path in (first, second):
                venv.EnvBuilder(symlinks=True, with_pip=False).create(path.parent.parent)
            self.assertEqual(first.resolve(), second.resolve())

            app = SimpleNamespace(CONFIG=base, manifest=lambda: {"python": sys.executable})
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

            config.write_text(json.dumps({"python": {
                "mode": "explicit", "path": str(base / "missing-python")}}))
            resolved = renorm_python.resolve_python(config_path=config)
            self.assertIsNotNone(resolved["configured_error"])
            self.assertIn("missing-python", resolved["configured_error"])
            self.assertTrue(resolved["path"])

    def test_auto_prefers_python_312_when_no_recorded_or_current(self):
        def entry(path, version):
            return {"path": path, "version": tuple(version), "version_text": ".".join(map(str, version)),
                    "compatible": True, "stable": True, "recorded": False, "current": False,
                    "environment": False, "source": "uv", "error": ""}
        selected = renorm_python._stable_candidate([
            entry("/uv/3.15/python3", (3, 15, 0)),
            entry("/uv/3.12/python3", (3, 12, 16)),
        ])
        self.assertEqual(selected["path"], "/uv/3.12/python3")

    def test_no_candidates_without_any_installation(self):
        rejected = {"compatible": False, "stable": False, "version": (3, 9, 0),
                    "version_text": "3.9.0", "error": "requires 3.11", "path": "/system/python3",
                    "resolved": "/system/python3", "source": "system"}
        with patch.dict(os.environ, {"RENORM_PYTHON": ""}), \
                patch.object(renorm_python, "_candidate_paths", return_value=[]), \
                patch.object(renorm_python, "probe_python", return_value=rejected):
            with self.assertRaisesRegex(RuntimeError, "3.11"):
                renorm_python.resolve_python()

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

    def test_maintenance_selection_saves_only_validated_values(self):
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
                    host=SimpleNamespace(DARWIN=False, LINUX=True, MANAGED=False)):
                (base / "state/renormterm").mkdir(parents=True)
                result = renorm_maintenance.set_python(app, sys.executable)
                self.assertEqual(result["choice"]["mode"], "explicit")
                saved = renorm_config.load(app, Catalog(ROOT))
                self.assertEqual(saved["python"],
                                 {"mode": "explicit", "path": str(Path(sys.executable).absolute())})
                before = renorm_config.config_path(app).read_bytes()
                with self.assertRaisesRegex(RuntimeError, "not usable"):
                    renorm_maintenance.set_python(app, str(base / "missing-python"))
                self.assertEqual(renorm_config.config_path(app).read_bytes(), before)
                renorm_maintenance.set_python(app, "auto")
                self.assertEqual(renorm_config.load(app, Catalog(ROOT))["python"]["mode"], "auto")

    def test_bootstrap_configuration_does_not_require_loaded_config(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            env = dict(os.environ, HOME=str(base / "home"), RENORM_PYTHON=sys.executable,
                       PATH=f"{Path(sys.executable).parent}:/usr/bin:/bin",
                       **{f"XDG_{key}_HOME": str(base / key.lower())
                          for key in ("CONFIG", "DATA", "STATE", "CACHE")})
            result = subprocess.run([sys.executable, "-B", ROOT / "bin/renorm", "manage", "python", "--json"],
                                    env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["effective"]["source"], "environment")
            self.assertTrue(report["effective"]["compatible"])


if __name__ == "__main__":
    unittest.main()
