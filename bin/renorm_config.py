"""Feature configuration and migration shared by the CLI, installer and Manager."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import tempfile

POLICIES = ("shared", "private")
CONFIG_VERSION = 2
LEGACY_CONFIG_VERSION = 1
PRESETS = ("minimal", "recommended", "full", "custom")
ROLES = ("lsp", "formatter", "linter", "debugger", "compiler")


def _read_json(path):
    try:
        if path.is_symlink():
            raise RuntimeError(f"Unsafe configuration file: {path}")
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def _evidence(selection, receipts, tool, detector=None):
    if tool in selection:
        return True
    if receipts and tool in receipts:
        return True
    if detector is None:
        return False
    try:
        if tool in detector.mason:
            state = detector.mason_state(tool)
            return bool(state["private"] or state["shared"])
    except (OSError, RuntimeError):
        return False
    # A tool that merely happens to exist on PATH is not evidence that this
    # deployment owned or used it.  Migration may only infer non-Mason
    # features from the recorded selection and receipts above.
    return False


class Catalog:
    """Feature, language and preset metadata that references the existing manifests."""

    def __init__(self, root):
        path = Path(root) / "deps/catalog.json"
        data = json.loads(path.read_text())
        if data.get("version") != 1:
            raise RuntimeError(f"Unsupported feature catalog: {path}")
        self.data = data
        self.groups = {item["id"]: item for item in data.get("groups", [])}
        self.core = list(data.get("core", []))
        self.install = list(data.get("install", []))
        self.optional = list(data.get("optional", []))
        self.features = {item["id"]: item for item in data.get("features", [])}
        self.languages = {item["id"]: item for item in data.get("languages", [])}
        self.mason = dict(data.get("mason", {}))
        self.presets = dict(data.get("presets", {}))
        for feature in self.features.values():
            unknown = set(feature.get("tools", [])) - set(self.tool_names())
            if unknown:
                raise RuntimeError(f"Feature {feature['id']} references unknown tools: "
                                   + ", ".join(sorted(unknown)))
        for language in self.languages.values():
            for role, tools in language.get("components", {}).items():
                if role not in ROLES:
                    raise RuntimeError(f"Language {language['id']} has an unknown component: {role}")
                unknown = set(tools) - set(self.tool_names()) - set(self.mason)
                if unknown:
                    raise RuntimeError(f"Language {language['id']} references unknown tools: "
                                       + ", ".join(sorted(unknown)))

    def tool_names(self):
        runtime = {tool for info in self.mason.values()
                   for tool in info.get("runtime", [])}
        components = {tool for language in self.languages.values()
                      for tools in language.get("components", {}).values()
                      for tool in tools}
        return (set(self.core) | set(self.install) | set(self.optional)
                | {tool for feature in self.features.values()
                   for tool in feature.get("tools", [])}
                | components | set(self.mason) | runtime)

    def component_meta(self, identifier, role):
        language = self.languages.get(identifier) or {}
        return dict((language.get("component_meta") or {}).get(role) or {})

    def component_backend(self, identifier, role):
        return self.component_meta(identifier, role).get("backend", "cli")

    def component_requires(self, identifier, role):
        return list(self.component_meta(identifier, role).get("requires", []))

    def component_available(self, config, identifier, role):
        values = (config.get("languages") or {}).get(identifier) or {}
        if values.get(role) is not True:
            return False
        return all(values.get(required) is True for required in self.component_requires(identifier, role))

    def feature_applies(self, feature, platform):
        return platform in feature.get("platforms", ["linux", "darwin"])

    def enabled_features(self, config):
        return {identifier for identifier in self.features
                if config.get("features", {}).get(identifier) is True}

    def enabled_components(self, config):
        result = {}
        for identifier, language in self.languages.items():
            values = config.get("languages", {}).get(identifier, {})
            result[identifier] = {role for role in language.get("components", {})
                                  if values.get(role) is True}
        return result

    def component_tools(self, config):
        tools = set()
        components = self.enabled_components(config)
        for identifier, roles in components.items():
            for role in roles:
                tools.update(self.languages[identifier].get("components", {}).get(role, []))
        return tools

    def feature_tools(self, config, platform):
        tools = set()
        for identifier in self.enabled_features(config):
            feature = self.features[identifier]
            if self.feature_applies(feature, platform) and platform not in feature.get("builtin", []):
                tools.update(feature.get("tools", []))
        return tools

    def language_runtime(self, config):
        tools = set()
        for identifier in self.component_tools(config):
            tools.update(self.mason.get(identifier, {}).get("runtime", []))
        return tools

    def required_tools(self, config, platform):
        return (set(self.core) | set(self.install) | set(self.optional)
                | self.feature_tools(config, platform)
                | self.component_tools(config) | self.language_runtime(config))

    def runtime_tools(self, config, platform):
        return (set(self.core) | self.feature_tools(config, platform)
                | self.component_tools(config) | self.language_runtime(config))

    def preset_config(self, name):
        if name not in self.presets:
            raise RuntimeError(f"Unknown installation preset: {name}")
        preset = self.presets[name]
        features = {identifier: identifier in preset.get("features", [])
                    for identifier in self.features}
        languages = {}
        for identifier, language in self.languages.items():
            wanted = preset.get("languages")
            if wanted == "all":
                roles = set(language.get("components", {}))
            else:
                roles = set((wanted or {}).get(identifier, []))
            languages[identifier] = {role: role in roles for role in language.get("components", {})}
        return {"version": CONFIG_VERSION, "preset": name, "features": features,
                "languages": languages, "dependencies": {"overrides": {}},
                "python": {"mode": "auto", "path": None}}

    def default_config(self):
        return self.preset_config("minimal")

    def normalized(self, data, preset="custom"):
        if not isinstance(data, dict):
            raise RuntimeError("Configuration must be a JSON object")
        if data.get("version") != CONFIG_VERSION:
            raise RuntimeError(
                f"Unsupported configuration version: {data.get('version')!r}; "
                "run the explicit --migrate-legacy workflow")
        if "retain" in data:
            raise RuntimeError("Retained packages were removed from the configuration format")
        chosen = data.get("preset", preset)
        if chosen not in PRESETS:
            raise RuntimeError(f"Unknown preset: {chosen}")
        defaults = self.preset_config(chosen)["features"] if chosen in self.presets else {}
        features = {}
        for identifier in self.features:
            value = data.get("features", {}).get(identifier, defaults.get(identifier, False))
            if not isinstance(value, bool):
                raise RuntimeError(f"Feature {identifier} must be enabled or disabled")
            features[identifier] = value
        languages = {}
        for identifier, language in self.languages.items():
            values = data.get("languages", {}).get(identifier, {})
            if not isinstance(values, dict):
                raise RuntimeError(f"Language {identifier} configuration is invalid")
            languages[identifier] = {}
            for role in language.get("components", {}):
                if role in values:
                    value = values[role]
                else:
                    # Legacy defaults apply only to omitted settings.
                    inherited = self.component_meta(identifier, role).get("legacy_inherit")
                    value = bool(values.get(inherited, False)) if inherited else False
                if not isinstance(value, bool):
                    raise RuntimeError(f"Language component {identifier}.{role} is invalid")
                languages[identifier][role] = value
        dependencies = data.get("dependencies", {})
        unknown_fields = set(dependencies) - {"overrides"}
        if unknown_fields:
            raise RuntimeError("Unsupported dependency configuration: "
                               + ", ".join(sorted(unknown_fields)))
        overrides = dependencies.get("overrides", {})
        if not isinstance(overrides, dict):
            raise RuntimeError("Dependency overrides must be a JSON object")
        known = self.tool_names() | set(self.mason)
        for name, policy in overrides.items():
            if name not in known:
                raise RuntimeError(f"Unknown dependency override: {name}")
            if policy not in POLICIES:
                raise RuntimeError(f"Unknown policy for {name}: {policy}")
        selected_python = data.get("python", {})
        if not isinstance(selected_python, dict):
            raise RuntimeError("Python runtime selection must be a JSON object")
        python_mode = selected_python.get("mode", "auto")
        if python_mode not in ("auto", "explicit"):
            raise RuntimeError(f"Unknown Python runtime mode: {python_mode}")
        python_path = selected_python.get("path")
        if python_mode == "explicit":
            if not isinstance(python_path, str) or not Path(python_path).is_absolute():
                raise RuntimeError("An explicit Python runtime requires an absolute path")
        else:
            python_path = None
        return {"version": CONFIG_VERSION, "preset": chosen, "features": features,
                "languages": languages, "dependencies": {"overrides": dict(overrides)},
                "python": {"mode": python_mode, "path": python_path}}

    CORE_USAGE = {
        "nvim": "Core editor", "zellij": "Workspace",
        "fzf": "File finder", "rg": "Search", "fd": "File finder",
        "zoxide": "Directory navigation", "git": "Version control",
        "tree-sitter": "Syntax highlighting", "cc": "Native builds",
        "c++": "Native builds", "make": "Native builds", "curl": "Downloads",
        "gio": "Linux integration", "systemctl": "Linux integration",
        "systemd-run": "Linux integration",
    }

    def tool_usage(self, config):
        usage = {}

        def add(tool, label):
            values = usage.setdefault(tool, [])
            if label not in values:
                values.append(label)

        for tool in self.core:
            if tool in self.CORE_USAGE:
                add(tool, self.CORE_USAGE[tool])
        for identifier in self.enabled_features(config):
            for tool in self.features[identifier].get("tools", []):
                add(tool, self.features[identifier]["name"])
        components = self.enabled_components(config)
        for identifier, roles in components.items():
            for role in sorted(roles):
                tools = self.languages[identifier].get("components", {}).get(role, [])
                for tool in tools:
                    add(tool, f"{self.languages[identifier]['name']} {role.upper()}")
                    for runtime in self.mason.get(tool, {}).get("runtime", []):
                        add(runtime, f"{self.languages[identifier]['name']} {role.upper()} runtime")
        return usage


def config_path(app):
    return app.CONFIG / "config.json"


@contextmanager
def locked(app, *, create=False, write=False):
    directory = app.CONFIG
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not directory.is_dir():
        yield
        return
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def normalized_dependencies(app, config):
    try:
        import renorm_deps
        return renorm_deps.Dependencies(app).normalized_config(config)
    except ImportError:
        return config


def load(app, catalog):
    path = config_path(app)
    try:
        data = _read_json(path)
    except (OSError, RuntimeError, ValueError) as error:
        raise RuntimeError(
            f"Invalid RenormTerm configuration: {path}: {error}. Preserve the file and "
            "repair or restore it before continuing.") from error
    if data is None:
        return None
    try:
        return normalized_dependencies(app, catalog.normalized(data))
    except RuntimeError as error:
        raise RuntimeError(f"Invalid RenormTerm configuration: {path}: {error}") from error


def snapshot(app):
    path = config_path(app)
    try:
        if path.is_symlink():
            raise RuntimeError(f"Unsafe configuration file: {path}")
        return path.read_bytes()
    except FileNotFoundError:
        return None


def restore(app, previous):
    path = config_path(app)
    if previous is None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    with locked(app, create=True, write=True):
        _replace(path, previous)


def _replace(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".renorm-config-", delete=False) as staged:
        temporary = Path(staged.name)
        try:
            staged.write(data)
            os.fchmod(staged.fileno(), 0o600)
            staged.flush()
            os.fsync(staged.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def save(app, config):
    catalog = Catalog(app.ROOT)
    config = normalized_dependencies(app, catalog.normalized(config))
    data = json.dumps(config, indent=2) + "\n"
    with locked(app, create=True, write=True):
        path = config_path(app)
        try:
            if path.is_symlink():
                raise RuntimeError(f"Unsafe configuration file: {path}")
            if path.is_file() and path.read_text() == data:
                return
        except OSError:
            pass
        _replace(path, data.encode())


def legacy_evidence(app):
    """Return True when the installation predates configuration v2."""
    path = config_path(app)
    try:
        data = _read_json(path)
    except (OSError, RuntimeError, ValueError):
        return True
    if data is not None:
        if data.get("version") != CONFIG_VERSION:
            return True
        if "retain" in data:
            return True
        dependencies = data.get("dependencies") or {}
        if isinstance(dependencies, dict) and "default" in dependencies:
            return True
        return False
    if getattr(app, "MANIFEST", None) is not None and app.MANIFEST.is_file():
        return True
    if getattr(app, "RUNTIME_DATA", None) is not None and app.RUNTIME_DATA.exists():
        return True
    if getattr(app, "STATE", None) is not None and (app.STATE / "dependencies.json").exists():
        return True
    return False


def legacy_error():
    return ("This installation uses the legacy v0.1.0 configuration. Public v0.1.0 "
            "installations cannot be upgraded directly; uninstall RenormTerm and install "
            "the current release. Authorized development legacy migration requires the "
            "explicit --migrate-legacy workflow after a --dry-run review. Back up the "
            "RenormTerm configuration and state directories first; ordinary install and "
            "upgrade never modify legacy installations.")


def legacy_activity_evidence(app):
    """True only for a missing or intact v1 configuration, never damaged data."""
    path = config_path(app)
    if not os.path.lexists(path):
        return True
    try:
        data = _read_json(path)
    except (OSError, RuntimeError, ValueError):
        return False
    return data is not None and data.get("version") == LEGACY_CONFIG_VERSION


def _legacy_features(catalog, platform, selected, receipts, detector):
    features = {}
    for identifier, feature in catalog.features.items():
        applies = catalog.feature_applies(feature, platform)
        tools = feature.get("tools", [])
        builtin = platform in feature.get("builtin", [])
        inferred = bool(applies and (
            builtin or (tools and all(_evidence(selected, receipts, tool, detector)
                                      for tool in tools))))
        if identifier == "typst_static_preview":
            inferred = False
        features[identifier] = inferred
    languages = {}
    for identifier, language in catalog.languages.items():
        languages[identifier] = {}
        for role, tools in language.get("components", {}).items():
            inferred = bool(tools and all(
                _evidence(selected, receipts, tool, detector) for tool in tools))
            if (identifier, role) == ("typst", "compiler"):
                inferred = False
            languages[identifier][role] = inferred
    return features, languages


def _legacy_source(value, detector):
    path = Path(value)
    if not path.is_absolute():
        return "private"
    if detector is not None and detector.managed_resolved(path):
        return "private"
    return "shared"


def _legacy_supported(name, policy, detector, platform):
    if policy == "private":
        return bool(detector is not None and (name in detector.releases or name in detector.mason))
    if policy == "shared":
        return True
    return False


def _new_default_policy(name, detector, platform):
    if detector is not None and (name in detector.releases or name in detector.mason):
        return "private"
    return "shared"


def _legacy_json(path, label):
    """Read migration evidence, refusing to replace damaged user data."""
    if not os.path.lexists(path):
        return None
    try:
        value = _read_json(path)
    except (OSError, RuntimeError, ValueError) as error:
        raise RuntimeError(
            f"{label} could not be read: {path}. Preserve this evidence and repair or "
            f"restore the file before running --migrate-legacy ({error})") from error
    if value is None:
        raise RuntimeError(
            f"{label} could not be read: {path}. Preserve this evidence and repair or "
            "restore the file before running --migrate-legacy")
    return value


def migrate_legacy(app, catalog, platform):
    """Build a v2 configuration from legacy evidence without writing anything."""
    if not legacy_evidence(app):
        raise RuntimeError("No legacy RenormTerm dependency configuration was found")
    path = config_path(app)
    raw = _legacy_json(path, "Legacy configuration")
    if raw is not None and raw.get("version") != LEGACY_CONFIG_VERSION:
        raise RuntimeError("Unsupported legacy configuration format")
    state = app.STATE / "dependencies.json"
    runtime = app.RUNTIME_DATA / "dependencies.json"
    _legacy_json(state, "Legacy dependency transaction records")
    saved = _legacy_json(runtime, "Legacy runtime selection") or {}
    selected = saved.get("selected", {}) if isinstance(saved, dict) else {}
    if not isinstance(selected, dict):
        selected = {}
    selection = app.RUNTIME_DATA / "mason-selected.txt"
    if os.path.lexists(selection):
        try:
            if selection.is_symlink() or not selection.is_file():
                raise OSError("not a regular file")
            selection.read_text()
        except (OSError, UnicodeError) as error:
            raise RuntimeError(
                f"Legacy Mason selection could not be read: {selection}. Preserve this "
                f"evidence and repair or restore it before running --migrate-legacy ({error})"
            ) from error
    receipts = {item.parent.name for item in
                (app.RUNTIME_DATA / "mason/packages").glob("*/mason-receipt.json")}
    detector = None
    try:
        import renorm_deps
        detector = renorm_deps.Dependencies(app)
    except (ImportError, OSError, RuntimeError):
        detector = None
    warnings = []
    if detector is None:
        warnings.append("Legacy runtime records could not be read; conservative defaults used")
    if raw is None or not isinstance(raw.get("features"), dict):
        features, languages = _legacy_features(
            catalog, platform, selected, receipts, detector)
    else:
        features = raw.get("features") or {}
        languages = raw.get("languages") or {}
    old_dependencies = (raw or {}).get("dependencies") or {}
    if not isinstance(old_dependencies, dict):
        old_dependencies = {}
    old_default = old_dependencies.get("default", "auto")
    old_overrides = old_dependencies.get("overrides") or {}
    if not isinstance(old_overrides, dict):
        old_overrides = {}
    overrides = {}
    report = []
    names = (set(old_overrides) | set(catalog.tool_names()) | set(catalog.mason))
    names &= set(catalog.tool_names()) | set(catalog.mason)
    for name in sorted(names):
        target_default = _new_default_policy(name, detector, platform)
        before = old_overrides.get(name, old_default)
        after = target_default
        reason = ""
        if before == "shared" and target_default == "private":
            if _legacy_supported(name, "shared", detector, platform):
                after = "shared"
                reason = "legacy Shared policy preserved as an override"
            else:
                after = target_default
                reason = "legacy Shared policy is not supported; new default used"
        elif before == "private" and target_default == "shared":
            after = target_default
            reason = "legacy Private policy is not supported; new default used"
        elif before in ("auto", "manual"):
            selected_path = selected.get(name)
            if selected_path:
                source = _legacy_source(selected_path, detector)
                if source == "shared":
                    if (target_default == "private"
                            and _legacy_supported(name, "shared", detector, platform)):
                        after = "shared"
                        reason = "legacy Auto/Manual selection was Shared; override preserved"
                    else:
                        after = target_default
                        reason = "legacy Shared selection is not supported; new default used"
                else:
                    after = target_default
                    reason = "legacy Auto/Manual selection was Private"
            else:
                after = target_default
                reason = "no recoverable legacy installation; new default used"
        if after != target_default:
            overrides[name] = after
        if before != after or reason:
            report.append({"name": name, "before": before, "after": after,
                           "reason": reason or "matches the new default"})
    retained = (raw or {}).get("retain") or []
    if not isinstance(retained, list):
        retained = []
    try:
        records = renorm_deps_records(app)
    except (OSError, RuntimeError, ValueError) as error:
        raise RuntimeError(
            "Legacy ownership or dependency transaction evidence could not be read. "
            "Preserve this evidence and repair or restore it before running "
            f"--migrate-legacy ({error})") from error
    if records is None:
        records = {}
        warnings.append("Legacy ownership records could not be read; conservative defaults used")
    external = sorted(set((records.get("files") or {}))
                      | set((records.get("apt") or {}))
                      | set((records.get("brew") or {})))
    config = {
        "version": CONFIG_VERSION,
        "preset": (raw or {}).get("preset", "custom"),
        "features": features,
        "languages": languages,
        "dependencies": {"overrides": overrides},
        "python": (raw or {}).get("python") or {"mode": "auto", "path": None},
    }
    normalized = catalog.normalized(config)
    if detector is not None:
        normalized = detector.normalized_config(normalized)
    return normalized, {
        "policy": report,
        "retained": sorted(name for name in retained if isinstance(name, str)),
        "external": external,
        "warnings": warnings,
        "config_was_missing": raw is None,
    }


def renorm_deps_records(app):
    try:
        import renorm_deps
    except ImportError:
        return None
    return renorm_deps.Dependencies(app).records


def migration_evidence(app):
    """Hash the legacy inputs a migration plan was derived from."""
    import hashlib
    paths = (
        config_path(app),
        getattr(app, "MANIFEST", None),
        getattr(app, "RUNTIME_DATA", None) and app.RUNTIME_DATA / "dependencies.json",
        getattr(app, "RUNTIME_DATA", None) and app.RUNTIME_DATA / "mason-selected.txt",
        getattr(app, "STATE", None) and app.STATE / "dependencies.json",
    )
    digest = hashlib.sha256()
    for path in paths:
        if path is None:
            continue
        try:
            if path.is_symlink():
                digest.update(b"symlink:" + os.fsencode(path))
            elif path.is_file():
                digest.update(b"file:" + os.fsencode(path) + b"\0" + path.read_bytes())
            else:
                digest.update(b"missing:" + os.fsencode(path))
        except OSError:
            digest.update(b"unreadable:" + os.fsencode(path))
        digest.update(b"\0")
    return digest.hexdigest()


def load_or_default(app, catalog=None, platform=None):
    catalog = catalog or Catalog(app.ROOT)
    if legacy_evidence(app):
        raise RuntimeError(legacy_error())
    current = load(app, catalog)
    if current is not None:
        return current, "existing"
    return catalog.default_config(), "default"


def load_or_migrate(app, catalog=None, platform=None):
    """Compatibility alias for callers; legacy migration is explicit only."""
    return load_or_default(app, catalog, platform)


def _set_preset(config, catalog, preset):
    fresh = catalog.preset_config(preset)
    config["preset"] = preset
    config["features"] = fresh["features"]
    config["languages"] = fresh["languages"]
    return config


def from_options(app, options):
    """Build the in-memory configuration for an install/update invocation."""
    catalog = Catalog(app.ROOT)
    config, source = load_or_default(app, catalog)
    config = catalog.normalized(config)
    preset = getattr(options, "preset", None)
    customized = False
    if preset:
        config = _set_preset(config, catalog, preset)
    elif source == "default":
        config = _set_preset(config, catalog, "minimal")

    for identifier, enabled in getattr(options, "feature", []) or []:
        if identifier not in catalog.features:
            raise RuntimeError(f"Unknown feature: {identifier}")
        config["features"][identifier] = enabled
        customized = True
    for identifier, enabled in getattr(options, "language", []) or []:
        if identifier not in catalog.languages:
            raise RuntimeError(f"Unknown language: {identifier}")
        for role in catalog.languages[identifier].get("components", {}):
            config["languages"][identifier][role] = enabled
        customized = True
    for identifier, role, enabled in getattr(options, "component", []) or []:
        if identifier not in catalog.languages:
            raise RuntimeError(f"Unknown language: {identifier}")
        if role not in catalog.languages[identifier].get("components", {}):
            raise RuntimeError(f"{identifier} has no {role} component")
        config["languages"][identifier][role] = enabled
        customized = True
    if customized:
        config["preset"] = "custom"

    if getattr(options, "mode", None):
        raise RuntimeError("Global dependency policy selection was removed; use --dep NAME=shared|private")
    for name, policy in getattr(options, "dep", []) or []:
        if name not in set(catalog.tool_names()) | set(catalog.mason):
            raise RuntimeError(f"Unknown dependency: {name}")
        if policy not in POLICIES:
            raise RuntimeError(f"Unknown dependency policy: {policy}")
        config["dependencies"]["overrides"][name] = policy
    return normalized_dependencies(app, catalog.normalized(config))
