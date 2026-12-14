"""Feature configuration shared by the CLI, installer and Manager."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import tempfile

POLICIES = ("shared", "private")
CONFIG_VERSION = 2
PRESETS = ("minimal", "recommended", "full", "custom")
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
        path = Path(root) / "deps/catalog.json"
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

    def preset_config(self, name):
        if name not in self.presets:
            raise RuntimeError(f"Unknown installation preset: {name}")
        features = {identifier: True for identifier in self.features}
        languages = {
            identifier: {role: True for role in language.get("components", {})}
            for identifier, language in self.languages.items()
        }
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
                "clean reinstall RenormTerm to use the current configuration format")
        if "retain" in data:
            raise RuntimeError("Retained packages were removed from the configuration format")
        chosen = data.get("preset", preset)
        if chosen not in PRESETS:
            raise RuntimeError(f"Unknown preset: {chosen}")
        features = {}
        for identifier in self.features:
            value = data.get("features", {}).get(identifier, True)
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
                value = values.get(role, True)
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


def activation_only(base, config):
    """Return True when only feature or component activation changed."""
    if not isinstance(base, dict) or not isinstance(config, dict):
        return False
    if base.get("version") != config.get("version"):
        return False
    if (base.get("features") == config.get("features")
            and base.get("languages") == config.get("languages")):
        return False
    return all(base.get(key) == config.get(key)
               for key in ("preset", "dependencies", "python"))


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
    """Return True when the installation predates the current formats."""
    path = config_path(app)
    try:
        data = _read_json(path)
    except (OSError, RuntimeError, ValueError):
        return True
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
    if state is not None and (state / "dependencies.json").exists():
        return True
    return False


def legacy_error():
    return ("Existing RenormTerm data uses an incompatible format and cannot be "
            "upgraded directly. Uninstall RenormTerm, then back up and move aside "
            "incompatible retained data or remove it before installing the current "
            "release. See the release notes.")


def load_or_default(app, catalog=None, platform=None):
    catalog = catalog or Catalog(app.ROOT)
    if legacy_evidence(app):
        raise RuntimeError(legacy_error())
    current = load(app, catalog)
    if current is not None:
        return current, "existing"
    return catalog.default_config(), "default"


def _set_preset(config, catalog, preset):
    if preset not in catalog.presets:
        raise RuntimeError(f"Unknown installation preset: {preset}")
    config["preset"] = preset
    return config


def from_options(app, options):
    """Build the in-memory configuration for an install/update invocation."""
    catalog = Catalog(app.ROOT)
    config, _source = load_or_default(app, catalog)
    config = catalog.normalized(config)
    preset = getattr(options, "preset", None)
    if preset:
        config = _set_preset(config, catalog, preset)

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

    if getattr(options, "mode", None):
        raise RuntimeError("Global dependency policy selection was removed; use --dep NAME=shared|private")
    for name, policy in getattr(options, "dep", []) or []:
        if name not in set(catalog.tool_names()) | set(catalog.mason):
            raise RuntimeError(f"Unknown dependency: {name}")
        if policy not in POLICIES:
            raise RuntimeError(f"Unknown dependency policy: {policy}")
        config["dependencies"]["overrides"][name] = policy
    return normalized_dependencies(app, catalog.normalized(config))
