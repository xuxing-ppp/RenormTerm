#!/usr/bin/env python3
"""Strict configuration v3, explicit Providers and independent writers."""

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import renorm_config
import renorm_deps
import renorm_maintenance
import renorm_manager


class FakeManager:
    @staticmethod
    def read_json(path):
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return None

    @staticmethod
    def write_file(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)



def sample(catalog):
    return {
        "version": 3,
        "features": {name: True for name in catalog.features},
        "languages": {
            name: {role: True for role in info["components"]}
            for name, info in catalog.languages.items()
        },
        "dependencies": {
            "providers": {name: "shared" for name in sorted(catalog.tool_names())}
        },
        "python": {"mode": "auto", "path": None},
    }


class ConfigV3Tests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.app = SimpleNamespace(
            ROOT=ROOT,
            HOME=root / "home",
            CONFIG=root / "config/renormterm",
            STATE=root / "state/renormterm",
            DATA=root / "data/renormterm",
            RUNTIME_DATA=root / "data/renormterm/runtime",
            CACHE=root / "cache/renormterm",
            ENTRY=root / "home/.local/bin/renorm",
            MANIFEST=root / "state/renormterm/deployment.json",
            host=SimpleNamespace(DARWIN=False, LINUX=True),
            Manager=FakeManager,
        )
        for path in (self.app.CONFIG, self.app.STATE):
            path.mkdir(parents=True, exist_ok=True)
        self.catalog = renorm_config.Catalog(ROOT)
        self.base = sample(self.catalog)

    def write(self, value):
        path = renorm_config.config_path(self.app)
        path.write_text(json.dumps(value, indent=2) + "\n")
        return path

    def test_complete_v3_accepted_and_preserved(self):
        self.base["features"][next(iter(self.base["features"]))] = False
        provider = next(iter(self.base["dependencies"]["providers"]))
        self.base["dependencies"]["providers"][provider] = "shared"
        self.base["python"] = {"mode": "explicit", "path": "/opt/python/bin/python3"}
        normalized = self.catalog.normalized(self.base)
        self.assertEqual(normalized, self.base)
        self.assertEqual(normalized["version"], 3)
        self.assertEqual(set(normalized), {
            "version", "features", "languages", "dependencies", "python"})
        self.assertEqual(set(normalized["dependencies"]), {"providers"})

    def test_normalized_never_fills_missing_values(self):
        missing = sample(self.catalog)
        provider = next(iter(missing["dependencies"]["providers"]))
        missing["dependencies"]["providers"].pop(provider)
        with self.assertRaisesRegex(RuntimeError, "Missing explicit Provider"):
            self.catalog.normalized(missing)
        for field in ("features", "languages", "dependencies", "python"):
            broken = sample(self.catalog)
            broken.pop(field)
            with self.assertRaisesRegex(RuntimeError, "Incomplete configuration"):
                self.catalog.normalized(broken)

    def test_unknown_legacy_and_invalid_shapes_rejected_read_only(self):
        mutations = [
            lambda c: c.update({"unknown_field": True}),
            lambda c: c.update({"preset": "full"}),
            lambda c: c["dependencies"].update({"overrides": {}}),
            lambda c: c["dependencies"].update({"default": "private"}),
            lambda c: c["dependencies"]["providers"].update({"not-in-catalog": "shared"}),
            lambda c: c["dependencies"]["providers"].update(
                {next(iter(c["dependencies"]["providers"])): "system"}),
            lambda c: c["features"].update({"not-a-feature": True}),
            lambda c: c["features"].pop(next(iter(c["features"]))),
            lambda c: c["languages"].update({"unknown-language": {}}),
            lambda c: c["languages"][next(iter(c["languages"]))].update({"unknown-role": True}),
            lambda c: c["languages"][next(iter(c["languages"]))].pop(
                next(iter(c["languages"][next(iter(c["languages"]))]))),
            lambda c: c.update({"python": {"mode": "explicit", "path": "relative/python"}}),
            lambda c: c.update({"python": {"mode": "auto", "path": "/tmp/python"}}),
            lambda c: c.update({"python": {"mode": "unknown", "path": None}}),
            lambda c: c.update({"python": {"mode": "auto"}}),
            lambda c: c["dependencies"]["providers"].update({"typst": "private"})
            if not self.catalog.private_supported("typst") else None,
        ]
        path = renorm_config.config_path(self.app)
        for mutate in mutations:
            value = sample(self.catalog)
            mutate(value)
            if value == sample(self.catalog):
                continue
            path.write_text(json.dumps(value, indent=2) + "\n")
            before = path.read_bytes()
            with self.assertRaises(RuntimeError):
                renorm_config.load(self.app, self.catalog)
            with self.assertRaises(RuntimeError):
                renorm_config.save(self.app, value)
            self.assertEqual(path.read_bytes(), before)

    def test_private_provider_requires_supported_backend(self):
        unsupported = next(name for name in sorted(self.catalog.tool_names())
                           if not self.catalog.private_supported(name))
        value = sample(self.catalog)
        value["dependencies"]["providers"][unsupported] = "private"
        with self.assertRaisesRegex(RuntimeError, "private Provider is not supported"):
            self.catalog.normalized(value)

    def test_old_v2_malformed_and_symlink_configuration_rejected_unchanged(self):
        path = renorm_config.config_path(self.app)
        old = {"version": 2, "preset": "minimal", "features": {},
               "languages": {}, "dependencies": {"overrides": {}},
               "python": {"mode": "auto", "path": None}}
        path.write_text(json.dumps(old, indent=2) + "\n")
        before = path.read_bytes()
        with self.assertRaises(RuntimeError):
            renorm_config.load(self.app, self.catalog)
        with self.assertRaises(RuntimeError):
            renorm_config.load_or_default(self.app, self.catalog, "linux")
        with self.assertRaises(RuntimeError):
            renorm_config.save(self.app, sample(self.catalog))
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(renorm_config.legacy_evidence(self.app))
        path.write_bytes(b"{ broken")
        with self.assertRaises(RuntimeError):
            renorm_config.load(self.app, self.catalog)
        self.assertEqual(path.read_bytes(), b"{ broken")
        target = Path(self.temp.name) / "outside.json"
        target.write_text(json.dumps(sample(self.catalog)))
        path.unlink()
        path.symlink_to(target)
        with self.assertRaises(RuntimeError):
            renorm_config.load(self.app, self.catalog)
        self.assertTrue(path.is_symlink())

    def test_save_writes_complete_canonical_v3_without_preset(self):
        renorm_config.save(self.app, self.base)
        data = json.loads(renorm_config.config_path(self.app).read_text())
        self.assertEqual(data, self.catalog.normalized(self.base))
        self.assertNotIn("preset", data)
        self.assertEqual(set(data["dependencies"]["providers"]), set(self.catalog.tool_names()))
        self.assertEqual(os.stat(renorm_config.config_path(self.app)).st_mode & 0o077, 0)

    def test_preset_is_invocation_only_and_does_not_change_features_or_providers(self):
        options = SimpleNamespace(
            preset="full", feature=[], language=[], component=[], dep=[],
            mode=None, dependency_mode=None)
        seen = {}

        def resolve(deps, name, policy="shared", **kwargs):
            seen[name] = policy
            return {"status": "compatible" if name == "rg" else "uninstalled"}

        with patch.object(renorm_deps.Dependencies, "resolve", autospec=True, side_effect=resolve), \
                patch.object(renorm_deps.Dependencies, "unpack",
                             side_effect=AssertionError("initializer installed software")), \
                patch.object(renorm_maintenance, "install",
                             side_effect=AssertionError("initializer installed software")):
            config = renorm_config.from_options(self.app, options)
        self.assertEqual(config["version"], 3)
        self.assertNotIn("preset", config)
        self.assertTrue(all(config["features"].values()))
        self.assertTrue(all(value for roles in config["languages"].values()
                            for value in roles.values()))
        self.assertEqual(config["python"], {"mode": "auto", "path": None})
        self.assertEqual(set(config["dependencies"]["providers"]), set(self.catalog.tool_names()))
        self.assertEqual(config["dependencies"]["providers"]["rg"], "shared")
        self.assertEqual(config["dependencies"]["providers"]["typst"], "private")
        self.assertTrue(all(policy == "shared" for policy in seen.values()))
        self.assertFalse((self.app.STATE / "private-installations.json").exists())
        self.assertFalse((self.app.RUNTIME_DATA / "dependencies.json").exists())
        self.assertFalse((self.app.RUNTIME_DATA / "commands").exists())

    def test_initializer_preserves_explicit_choices_and_handles_unsupported_private(self):
        config = {
            "version": 3,
            "features": {name: True for name in self.catalog.features},
            "languages": {
                name: {role: True for role in info["components"]}
                for name, info in self.catalog.languages.items()
            },
            "dependencies": {"providers": {"typst": "private"}},
            "python": {"mode": "auto", "path": None},
        }

        def resolve(deps, name, policy="shared", **kwargs):
            return {"status": "compatible" if name == "rg" else "uninstalled"}

        with patch.object(renorm_deps.Dependencies, "resolve", autospec=True, side_effect=resolve):
            initialized = renorm_config.initialize_providers(
                self.app, config, explicit={"typst": "shared"})
        providers = initialized["dependencies"]["providers"]
        self.assertEqual(providers["typst"], "private")  # existing value preserved
        self.assertEqual(providers["rg"], "shared")
        self.assertEqual(providers["fd"], "private")  # supported Private fallback
        unsupported = next(name for name in sorted(self.catalog.tool_names())
                           if not self.catalog.private_supported(name) and name != "rg")
        self.assertEqual(providers[unsupported], "shared")
        normalized = self.catalog.normalized(initialized)
        self.assertEqual(normalized["dependencies"]["providers"], providers)
        self.assertEqual(normalized["python"], config["python"])

    def test_from_options_provider_and_feature_edits_are_independent(self):
        initial = sample(self.catalog)
        initial["features"][next(iter(initial["features"]))] = False
        initial["python"] = {"mode": "explicit", "path": sys.executable}
        renorm_config.save(self.app, initial)
        options = SimpleNamespace(
            preset=None,
            feature=[(next(iter(self.catalog.features)), True)],
            language=[], component=[],
            dep=[("typst", "shared")],
            mode=None, dependency_mode=None)
        updated = renorm_config.from_options(self.app, options)
        self.assertEqual(updated["python"], initial["python"])
        self.assertTrue(updated["features"][next(iter(self.catalog.features))])
        self.assertEqual(updated["dependencies"]["providers"]["typst"], "shared")
        for name in self.catalog.tool_names():
            if name != "typst":
                self.assertEqual(updated["dependencies"]["providers"][name],
                                 initial["dependencies"]["providers"][name])
        self.assertFalse(renorm_config.load(self.app, self.catalog)["features"]
                         [next(iter(self.catalog.features))])
        renorm_config.save(self.app, updated)
        saved = renorm_config.load(self.app, self.catalog)
        self.assertEqual(saved, self.catalog.normalized(updated))

    def test_preset_rejected_after_first_install_and_bulk_mode_removed(self):
        renorm_config.save(self.app, self.base)
        for options in (
            SimpleNamespace(preset="minimal", feature=[], language=[], component=[],
                            dep=[], mode=None, dependency_mode=None),
            SimpleNamespace(preset=None, feature=[], language=[], component=[],
                            dep=[], mode=None, dependency_mode="auto"),
        ):
            with self.assertRaises(RuntimeError):
                renorm_config.from_options(self.app, options)

    def test_manager_config_apply_is_idle_config_only_and_rejects_stale_review(self):
        renorm_config.save(self.app, self.base)
        changed = sample(self.catalog)
        changed["dependencies"]["providers"]["typst"] = "private"
        changed["features"][next(iter(changed["features"]))] = False
        inactive = {"status": "inactive", "sessions": [], "terminals": [],
                    "workspaces": [], "unknown": False}
        active = {"status": "active", "sessions": ["rt-active"], "terminals": [],
                  "workspaces": [{"session": "rt-active", "path": "/tmp/rt-active"}],
                  "unknown": False}
        with patch.object(renorm_maintenance, "activity", return_value=inactive):
            plan = renorm_manager.config_plan(self.app, changed)
            plan.update({"config": changed, "base": renorm_manager.snapshot_digest(
                renorm_config.snapshot(self.app))})
            with patch.object(renorm_maintenance, "install",
                              side_effect=AssertionError("config apply installed software")):
                self.assertEqual(renorm_manager.apply_config_plan(self.app, plan), 0)
        self.assertEqual(renorm_config.load(self.app, self.catalog),
                         self.catalog.normalized(changed))
        # Stale review after another snapshot change is rejected.
        next_config = sample(self.catalog)
        next_config["features"][next(iter(next_config["features"]))] = False
        with patch.object(renorm_maintenance, "activity", return_value=inactive):
            stale = renorm_manager.config_plan(self.app, next_config)
            renorm_config.save(self.app, sample(self.catalog))
            stale.update({"config": next_config, "base": renorm_manager.snapshot_digest(
                b"different snapshot")})
            with self.assertRaises(renorm_manager.ConfigChanged):
                renorm_manager.apply_config_plan(self.app, stale)
        # Active runtime blocks before write.
        before = renorm_config.snapshot(self.app)
        with patch.object(renorm_maintenance, "activity", return_value=active):
            blocked = renorm_manager.config_plan(self.app, changed)
            blocked.update({"config": changed, "base": renorm_manager.snapshot_digest(
                renorm_config.snapshot(self.app))})
            with self.assertRaisesRegex(RuntimeError, "Close running"):
                renorm_manager.apply_config_plan(self.app, blocked)
        self.assertEqual(renorm_config.snapshot(self.app), before)

    def test_resolver_never_derives_provider_for_missing_entry(self):
        config = sample(self.catalog)
        provider = next(iter(config["dependencies"]["providers"]))
        config["dependencies"]["providers"].pop(provider)
        deps = renorm_deps.Dependencies(self.app)
        with self.assertRaisesRegex(RuntimeError, "no explicit Provider"):
            deps.configured_policy(config, provider)
        with self.assertRaisesRegex(RuntimeError, "no explicit Provider"):
            deps.scan(names=[provider], policies={}, quiet=True)


if __name__ == "__main__":
    unittest.main()
