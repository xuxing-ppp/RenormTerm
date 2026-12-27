"""Feature configuration shared by the CLI, installer and Manager."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import tempfile

POLICIES = ("shared", "private")
CONFIG_VERSION = 3
ROLES = ("lsp", "formatter", "linter", "debugger", "compiler")


def _read_json(path):
    try:
        if path.is_symlink():
            raise RuntimeError(f"Unsafe configuration file: {path}")
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


class Catalog:
    """Feature, language and preset metadata that references the existing manifests."""

    def __init__(self, root):
        self.root = Path(root)
        path = self.root / "deps/catalog.json"
        data = json.loads(path.read_text())
        if data.get("version") != 1:
            raise RuntimeError(f"Unsupported feature catalog: {path}")
        self.data = data
        self.groups = {item["id"]: item for item in data.get("groups", [])}
        self.core = list(data.get("core", []))
        self.install = list(data.get("install", []))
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
        return (set(self.core) | set(self.install)
                | {tool for feature in self.features.values()
                   for tool in feature.get("tools", [])}
                | components | set(self.mason) | runtime)

    def automatic_components(self, identifier):
        """Built-in services started on file open or save by the starter editor."""
        return {role: tools for role, tools in self.languages[identifier]["components"].items()
                if role in ("lsp", "linter")}

    def component_meta(self, identifier, role):
        language = self.languages.get(identifier) or {}
        return dict((language.get("component_meta") or {}).get(role) or {})

    def component_backend(self, identifier, role):
        return self.component_meta(identifier, role).get("backend", "cli")

    def component_requires(self, identifier, role):
        return list(self.component_meta(identifier, role).get("requires", []))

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

    def preset_tools(self, preset, platform):
        """Return the initial package set for an explicit provisioning preset."""
        if preset not in self.presets:
            raise RuntimeError(f"Unknown installation preset: {preset}")
        spec = self.presets[preset]
        features = set(spec.get("features", []))
        wanted = spec.get("languages")
        if wanted == "all":
            components = {identifier: set(language.get("components", {}))
                          for identifier, language in self.languages.items()}
        else:
            components = {
                identifier: set((wanted or {}).get(identifier, []))
                for identifier in self.languages
            }
        tools = set(self.core) | set(self.install)
        for identifier in features:
            feature = self.features.get(identifier)
            if (feature and self.feature_applies(feature, platform)
                    and platform not in feature.get("builtin", [])):
                tools.update(feature.get("tools", []))
        for identifier, roles in components.items():
            language = self.languages.get(identifier, {})
            for role in roles:
                for tool in language.get("components", {}).get(role, []):
                    tools.add(tool)
                    tools.update(self.mason.get(tool, {}).get("runtime", []))
        return tools

    def runtime_tools(self, config, platform):
        return (set(self.core) | self.feature_tools(config, platform)
                | self.component_tools(config) | self.language_runtime(config))

    def feature_links(self, platform, config=None):
        """Map tools to features, optionally limited to configured-On features."""
        result = {}
        for identifier, feature in self.features.items():
            if not self.feature_applies(feature, platform):
                continue
            if config is not None and (config.get("features") or {}).get(identifier) is not True:
                continue
            for tool in feature.get("tools", []):
                result.setdefault(tool, []).append(
                    {"id": identifier, "name": feature["name"]})
        return result

    def component_links(self, platform, config=None):
        """Map tools to language components, optionally limited to configured-On roles."""
        result = {}
        for identifier, language in self.languages.items():
            for role, tools in language.get("components", {}).items():
                if (config is not None
                        and ((config.get("languages") or {}).get(identifier) or {}).get(role) is not True):
                    continue
                for tool in tools:
                    result.setdefault(tool, []).append({
                        "language": identifier, "language_name": language["name"],
                        "role": role, "label": f"{language['name']} {role.upper()}",
                    })
        return result

    def links(self, platform, config=None):
        """Return the single feature/component/usage relationship view."""
        return {"features": self.feature_links(platform, config),
                "components": self.component_links(platform, config),
                "usage": self.tool_usage(config, platform)}

    def runtime_closure(self, names):
        """Return the transitive Mason runtime closure for the given tools."""
        result = set(names)
        pending = [name for name in result if name in self.mason]
        while pending:
            package = pending.pop()
            for name in (self.mason.get(package) or {}).get("runtime", ()):
                if name in result:
                    continue
                result.add(name)
                if name in self.mason:
                    pending.append(name)
        return result

    def runtime_dependents(self, names):
        """Return Mason packages that transitively declare one of ``names``."""
        result, pending = set(), list(names)
        while pending:
            current = pending.pop()
            for package, info in self.mason.items():
                if current in info.get("runtime", []) and package not in result:
                    result.add(package)
                    pending.append(package)
        return result

    def private_supported(self, name):
        """Whether the Catalog and current host release manifests offer Private."""
        if name in self.mason:
            return True
        if not hasattr(self, "_release_names"):
            try:
                import renorm_platform
                items = json.loads(
                    (self.root / "deps/tools.json").read_text()
                ).get(renorm_platform.release_target(), [])
                self._release_names = {
                    item["name"] for item in items
                    if isinstance(item, dict) and isinstance(item.get("name"), str)
                }
            except (OSError, ValueError, KeyError, RuntimeError):
                self._release_names = set()
        return name in self._release_names

    def provider_supported(self, name, provider):
        if provider == "shared":
            return name in self.tool_names()
        if provider == "private":
            return name in self.tool_names() and self.private_supported(name)
        return False

    def preset_config(self, name):
        """Return a complete v3 configuration object; preset is not persisted."""
        if name not in self.presets:
            raise RuntimeError(f"Unknown installation preset: {name}")
        return self.default_config()

    def default_config(self):
        """Complete in-memory v3 baseline with explicit Providers.

        Provisioning uses :func:`initialize_providers` to choose Auto values
        from observed compatibility; this baseline never supplies a Provider
        to ordinary resolution.
        """
        tools = sorted(self.tool_names())
        providers = {
            name: ("private" if self.private_supported(name) else "shared")
            for name in tools
        }
        features = {identifier: True for identifier in self.features}
        languages = {
            identifier: {role: True for role in language.get("components", {})}
            for identifier, language in self.languages.items()
        }
        return {
            "version": CONFIG_VERSION,
            "features": features,
            "languages": languages,
            "dependencies": {"providers": providers},
            "python": {"mode": "auto", "path": None},
        }

    def normalized(self, data, preset=None):
        """Strictly validate complete v3 configuration without filling gaps."""
        if not isinstance(data, dict):
            raise RuntimeError("Configuration must be a JSON object")
        if data.get("version") != CONFIG_VERSION:
            raise RuntimeError(
                f"Unsupported configuration version: {data.get('version')!r}; "
                "clean reinstall RenormTerm to use the current configuration format")
        required_fields = {"version", "features", "languages", "dependencies", "python"}
        unknown_top = set(data) - required_fields
        if unknown_top:
            raise RuntimeError("Unsupported configuration fields: "
                               + ", ".join(sorted(unknown_top)))
        missing_top = required_fields - set(data)
        if missing_top:
            raise RuntimeError("Incomplete configuration; missing: "
                               + ", ".join(sorted(missing_top)))
        features_data = data["features"]
        if not isinstance(features_data, dict):
            raise RuntimeError("Feature configuration must be a JSON object")
        unknown_features = set(features_data) - set(self.features)
        if unknown_features:
            raise RuntimeError("Unknown features: " + ", ".join(sorted(unknown_features)))
        missing_features = set(self.features) - set(features_data)
        if missing_features:
            raise RuntimeError("Incomplete feature configuration; missing: "
                               + ", ".join(sorted(missing_features)))
        features = {}
        for identifier in self.features:
            value = features_data[identifier]
            if not isinstance(value, bool):
                raise RuntimeError(f"Feature {identifier} must be enabled or disabled")
            features[identifier] = value
        languages_data = data["languages"]
        if not isinstance(languages_data, dict):
            raise RuntimeError("Language configuration must be a JSON object")
        unknown_languages = set(languages_data) - set(self.languages)
        if unknown_languages:
            raise RuntimeError("Unknown languages: " + ", ".join(sorted(unknown_languages)))
        missing_languages = set(self.languages) - set(languages_data)
        if missing_languages:
            raise RuntimeError("Incomplete language configuration; missing: "
                               + ", ".join(sorted(missing_languages)))
        languages = {}
        for identifier, language in self.languages.items():
            values = languages_data[identifier]
            if not isinstance(values, dict):
                raise RuntimeError(f"Language {identifier} configuration is invalid")
            roles = set(language.get("components", {}))
            unknown_roles = set(values) - roles
            if unknown_roles:
                raise RuntimeError(f"Unknown components for {identifier}: "
                                   + ", ".join(sorted(unknown_roles)))
            missing_roles = roles - set(values)
            if missing_roles:
                raise RuntimeError(f"Incomplete components for {identifier}; missing: "
                                   + ", ".join(sorted(missing_roles)))
            languages[identifier] = {}
            for role in language.get("components", {}):
                value = values[role]
                if not isinstance(value, bool):
                    raise RuntimeError(f"Language component {identifier}.{role} is invalid")
                languages[identifier][role] = value
        dependencies = data["dependencies"]
        if not isinstance(dependencies, dict):
            raise RuntimeError("Dependency configuration must be a JSON object")
        if set(dependencies) != {"providers"}:
            raise RuntimeError("Dependency configuration must contain only explicit providers")
        providers = dependencies["providers"]
        if not isinstance(providers, dict):
            raise RuntimeError("Dependency providers must be a JSON object")
        known = self.tool_names()
        unknown_dependencies = set(providers) - known
        if unknown_dependencies:
            raise RuntimeError("Unknown dependencies: "
                               + ", ".join(sorted(unknown_dependencies)))
        missing_providers = known - set(providers)
        if missing_providers:
            raise RuntimeError("Missing explicit Provider for: "
                               + ", ".join(sorted(missing_providers)))
        normalized_providers = {}
        for name, policy in providers.items():
            if policy not in POLICIES:
                raise RuntimeError(f"Unknown Provider for {name}: {policy!r}")
            if policy == "private" and not self.private_supported(name):
                raise RuntimeError(f"{name}: the private Provider is not supported")
            normalized_providers[name] = policy
        selected_python = data["python"]
        if not isinstance(selected_python, dict):
            raise RuntimeError("Python runtime selection must be a JSON object")
        if set(selected_python) != {"mode", "path"}:
            raise RuntimeError("Python runtime selection must contain mode and path only")
        python_mode = selected_python.get("mode")
        if python_mode not in ("auto", "explicit"):
            raise RuntimeError(f"Unknown Python runtime mode: {python_mode!r}")
        python_path = selected_python.get("path")
        if python_mode == "explicit":
            if not isinstance(python_path, str) or not Path(python_path).is_absolute():
                raise RuntimeError("An explicit Python runtime requires an absolute path")
        elif python_path is not None:
            raise RuntimeError("Automatic Python runtime must have a null path")
        return {"version": CONFIG_VERSION, "features": features,
                "languages": languages,
                "dependencies": {"providers": normalized_providers},
                "python": {"mode": python_mode, "path": python_path}}

    CORE_USAGE = {
        "nvim": "Core editor", "zellij": "Workspace",
        "rg": "Search", "fd": "File finder",
        "git": "Version control",
        "tree-sitter": "Syntax highlighting", "cc": "Native builds",
        "c++": "Native builds", "make": "Native builds", "curl": "Downloads",
        "gio": "Linux integration", "systemctl": "Linux integration",
        "systemd-run": "Linux integration",
    }

    def tool_usage(self, config=None, platform=None):
        usage = {}

        def add(tool, label):
            values = usage.setdefault(tool, [])
            if label not in values:
                values.append(label)

        for tool in self.core:
            if tool in self.CORE_USAGE:
                add(tool, self.CORE_USAGE[tool])
        for tool in self.install:
            add(tool, "Installation toolchain")
        if config is None:
            features = self.features.values()
            components = {
                identifier: set(language.get("components", {}))
                for identifier, language in self.languages.items()
            }
        else:
            features = [self.features[identifier] for identifier in self.enabled_features(config)]
            components = self.enabled_components(config)
        for feature in features:
            if platform is not None and not self.feature_applies(feature, platform):
                continue
            for tool in feature.get("tools", []):
                add(tool, feature["name"])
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
    return Catalog(app.ROOT).normalized(config)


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
        return normalized_dependencies(app, data)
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
    config = normalized_dependencies(app, config)
    data = json.dumps(config, indent=2) + "\n"
    with locked(app, create=True, write=True):
        path = config_path(app)
        if os.path.lexists(path):
            if path.is_symlink() or not path.is_file():
                raise RuntimeError(f"Unsafe configuration file: {path}")
            try:
                existing = json.loads(path.read_text())
            except (OSError, UnicodeError, ValueError) as error:
                raise RuntimeError(
                    f"Invalid RenormTerm configuration: {path}: {error}. Preserve the file "
                    "and repair or restore it before continuing.") from error
            if not isinstance(existing, dict) or existing.get("version") != CONFIG_VERSION:
                raise RuntimeError(legacy_error())
            if path.read_text() == data:
                return
        _replace(path, data.encode())


def legacy_evidence(app):
    """Return True when the installation predates the current formats."""
    path = config_path(app)
    try:
        data = _read_json(path)
    except (OSError, RuntimeError, ValueError):
        return True
    return _legacy_evidence(app, data)


def _legacy_evidence(app, data):
    state = getattr(app, "STATE", None)
    if state is not None:
        index = state / "managed" / "index.json"
        if os.path.lexists(index):
            import renorm_managed
            try:
                renorm_managed.read_project_index(index)
            except renorm_managed.LegacyProjectIndex:
                return True
            except (OSError, ValueError, TypeError) as error:
                raise RuntimeError(
                    f"Invalid RenormTerm recovery index: {index}: {error}") from error
    if data is not None:
        if not isinstance(data, dict) or data.get("version") != CONFIG_VERSION:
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
    if state is not None and (state / "dependencies.json").exists():
        return True
    return False


def legacy_error():
    return ("Existing RenormTerm data uses an incompatible format and cannot be "
            "upgraded directly. Uninstall RenormTerm, then back up and move aside "
            "incompatible retained data or remove it before installing the current "
            "release. See the release notes.")


def load_snapshot(app, catalog):
    """Return the configuration and the exact bytes used for editing it."""
    raw = snapshot(app)
    try:
        data = json.loads(raw) if raw is not None else None
    except ValueError as error:
        raise RuntimeError(legacy_error()) from error
    if _legacy_evidence(app, data):
        raise RuntimeError(legacy_error())
    if raw is None:
        return catalog.default_config(), "default", None
    return catalog.normalized(data), "existing", raw


def load_or_default(app, catalog=None, platform=None):
    config, source, _ = load_snapshot(app, catalog or Catalog(app.ROOT))
    return config, source


def initialize_providers(app, data, explicit=None, *, deps=None, catalog=None):
    """Fill only missing Providers for first install or upgrade-added tools.

    Existing values are preserved. ``explicit`` holds user choices for this
    invocation. Remaining entries use Auto: a compatible Shared installation
    wins; otherwise a supported Private backend is chosen; otherwise Shared
    is recorded explicitly and remains unavailable. No software is installed.
    """
    catalog = catalog or Catalog(app.ROOT)
    if not isinstance(data, dict):
        raise RuntimeError("Configuration must be a JSON object")
    dependencies = data.get("dependencies")
    if not isinstance(dependencies, dict):
        raise RuntimeError("Dependency configuration must be a JSON object")
    if set(dependencies) - {"providers"}:
        raise RuntimeError("Dependency configuration must contain only explicit providers")
    providers = dependencies.get("providers")
    if providers is None:
        providers = {}
    if not isinstance(providers, dict):
        raise RuntimeError("Dependency providers must be a JSON object")
    known = catalog.tool_names()
    explicit = dict(explicit or {})
    for name, policy in explicit.items():
        if name not in known:
            raise RuntimeError(f"Unknown dependency: {name}")
        if policy not in POLICIES:
            raise RuntimeError(f"Unknown Provider for {name}: {policy!r}")
        if policy == "private" and not catalog.private_supported(name):
            raise RuntimeError(f"{name}: the private Provider is not supported")
    unknown = set(providers) - known
    if unknown:
        raise RuntimeError("Unknown dependencies: " + ", ".join(sorted(unknown)))
    missing = sorted(known - set(providers))
    if missing:
        if deps is None:
            import renorm_deps
            deps = renorm_deps.Dependencies(app)
        for name in missing:
            if name in explicit:
                providers[name] = explicit[name]
                continue
            decision = deps.resolve(name, policy="shared", probe=True)
            if decision["status"] == "compatible":
                providers[name] = "shared"
            elif deps.policy_supported(name, "private"):
                providers[name] = "private"
            else:
                providers[name] = "shared"
    updated = dict(data)
    updated["dependencies"] = {"providers": dict(providers)}
    return updated


def from_options(app, options):
    """Build the in-memory v3 configuration for an install/config invocation.

    Feature/component toggles, Provider edits and Python selection are
    independent. Preset is an invocation-only first-install range and is
    never stored or allowed to change Features or Providers.
    """
    catalog = Catalog(app.ROOT)
    existing = load(app, catalog)
    preset = getattr(options, "preset", None)
    if existing is None:
        if legacy_evidence(app):
            raise RuntimeError(legacy_error())
        if preset is not None and preset not in catalog.presets:
            raise RuntimeError(f"Unknown installation preset: {preset}")
        config = {
            "version": CONFIG_VERSION,
            "features": {identifier: True for identifier in catalog.features},
            "languages": {
                identifier: {role: True for role in language.get("components", {})}
                for identifier, language in catalog.languages.items()
            },
            "dependencies": {"providers": {}},
            "python": {"mode": "auto", "path": None},
        }
    else:
        if preset is not None:
            raise RuntimeError("Installation presets apply only to the first installation")
        config = json.loads(json.dumps(existing))

    for identifier, enabled in getattr(options, "feature", []) or []:
        if identifier not in catalog.features:
            raise RuntimeError(f"Unknown feature: {identifier}")
        config["features"][identifier] = enabled
    for identifier, enabled in getattr(options, "language", []) or []:
        if identifier not in catalog.languages:
            raise RuntimeError(f"Unknown language: {identifier}")
        for role in catalog.languages[identifier].get("components", {}):
            config["languages"][identifier][role] = enabled
    for identifier, role, enabled in getattr(options, "component", []) or []:
        if identifier not in catalog.languages:
            raise RuntimeError(f"Unknown language: {identifier}")
        if role not in catalog.languages[identifier].get("components", {}):
            raise RuntimeError(f"{identifier} has no {role} component")
        config["languages"][identifier][role] = enabled

    if getattr(options, "mode", None) or getattr(options, "dependency_mode", None):
        raise RuntimeError("Bulk dependency mode selection was removed; configure explicit Providers instead")
    explicit = {}
    for name, policy in getattr(options, "dep", []) or []:
        if name not in catalog.tool_names():
            raise RuntimeError(f"Unknown dependency: {name}")
        if policy not in POLICIES:
            raise RuntimeError(f"Unknown dependency policy: {policy}")
        explicit[name] = policy
    providers = config["dependencies"].setdefault("providers", {})
    if existing is None:
        config = initialize_providers(app, config, explicit=explicit, catalog=catalog)
    else:
        for name, policy in explicit.items():
            if policy == "private" and not catalog.private_supported(name):
                raise RuntimeError(f"{name}: the private Provider is not supported")
            providers[name] = policy
    return catalog.normalized(config)
