"""Discover, verify and record the tools used by a RenormTerm deployment."""

from contextlib import contextmanager
import ctypes
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess as sp
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile

import renorm_platform as host
from renorm_config import Catalog
from renorm_test import Frontend

DEPENDENCY_SCHEMA_VERSION = 4


def platform_tools(names):
    """Exclude Linux integrations and the viewer provided by AppKit on Darwin."""
    return set(names) - ({"gio", "systemctl", "systemd-run", "timg"} if host.DARWIN else set())


def read_runtime_selection(app):
    """Read the execution-only runtime selection, rejecting old formats."""
    path = Path(app.RUNTIME_DATA) / "dependencies.json"
    try:
        if path.is_symlink() or not path.is_file():
            if os.path.lexists(path):
                raise RuntimeError(
                    "Execution metadata is unsafe; preserve it and perform a clean reinstall")
            return {}
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise RuntimeError(
            "Execution metadata is unreadable; preserve it and perform a clean "
            "reinstall of RenormTerm") from error
    if (not isinstance(data, dict)
            or data.get("schema") != DEPENDENCY_SCHEMA_VERSION
            or set(data) != {"schema", "selected"}
            or not isinstance(data.get("selected"), dict)):
        raise RuntimeError(
            "This installation uses incompatible dependency metadata. Clean reinstall "
            "RenormTerm; historical metadata conversion is no longer supported.")
    return data


def require_current_schema(app):
    import renorm_config
    import renorm_private
    try:
        config = json.loads(renorm_config.config_path(app).read_text())
    except (OSError, ValueError):
        config = None
    if isinstance(config, dict):
        dependencies = config.get("dependencies") or {}
        if (config.get("version") != renorm_config.CONFIG_VERSION
                or "retain" in config
                or (isinstance(dependencies, dict) and "default" in dependencies)):
            raise RuntimeError(renorm_config.legacy_error())
    read_runtime_selection(app)
    try:
        renorm_private.load(app)
    except renorm_private.FormatError as error:
        raise RuntimeError(str(error)) from error
    state = Path(app.STATE) / "dependencies.json"
    try:
        legacy = json.loads(state.read_text()) if state.is_file() else None
    except (OSError, ValueError) as error:
        raise RuntimeError(
            f"Ownership metadata at {state} is unreadable; preserve it and perform a "
            "clean reinstall") from error
    if isinstance(legacy, dict) and ({"mason", "private_files", "mason_packages"}
                                     & set(legacy)):
        raise RuntimeError(
            "This installation uses historical Private ownership metadata. Clean reinstall "
            "RenormTerm; historical metadata conversion is no longer supported.")


def _executable(path):
    try:
        return Path(path).is_file() and os.access(Path(path), os.X_OK)
    except OSError:
        return False


def probe(argv, env=None, timeout=8, cwd=None):
    return sp.run(argv, env=env, cwd=cwd, stdin=sp.DEVNULL, stdout=sp.PIPE,
                  stderr=sp.STDOUT, text=True, errors="replace", timeout=timeout)


def tool_capability(requirements, name, capability, path, env=None):
    """Probe an optional capability without making it a compatibility requirement."""
    spec = ((requirements.get(name) or {}).get("capabilities") or {}).get(capability)
    if not spec:
        return False
    try:
        for args, required in spec:
            result = probe([path, *args], env)
            if result.returncode or any(value not in result.stdout for value in required):
                return False
    except (OSError, sp.TimeoutExpired):
        return False
    return True


def file_metadata(path):
    info = path.lstat()
    return [info.st_dev, info.st_ino, info.st_mode, info.st_ctime_ns]


def clangd_identity(path):
    """Identify the reviewed invocation and its target without hashing the binary."""
    target = path.resolve(strict=True)
    return [str(path), str(target), file_metadata(path), file_metadata(target)]


def file_digest(source):
    """Hash a path or readable binary stream with a Python 3.11-compatible helper."""
    digest = hashlib.sha256()
    if hasattr(source, "read"):
        chunks = iter(lambda: source.read(1024 * 1024), b"")
        for chunk in chunks:
            digest.update(chunk)
    else:
        with Path(source).open("rb") as file:
            chunks = iter(lambda: file.read(1024 * 1024), b"")
            for chunk in chunks:
                digest.update(chunk)
    return digest.hexdigest()


def identity(path):
    result = file_metadata(path)
    if path.is_symlink():
        result.append(os.readlink(path))
    elif path.is_file():
        result.append(file_digest(path))
    return result


def path_list(path):
    return sorted(path.rglob("*"), key=str)


def path_size(path):
    """Return allocated bytes without following links or counting hard links twice."""
    total, seen = 0, set()
    try:
        path = Path(path)
        if not path.exists():
            return 0
        if path.is_file() and not path.is_symlink():
            info = path.lstat()
            return info.st_blocks * 512
        for directory, _, names in os.walk(path, followlinks=False):
            for name in names:
                entry = Path(directory) / name
                try:
                    info = entry.lstat()
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                identity = (info.st_dev, info.st_ino)
                if identity in seen:
                    continue
                seen.add(identity)
                total += info.st_blocks * 512
    except OSError:
        return total
    return total


def package_state():
    status = probe(["dpkg-query", "-W", "-f=${binary:Package}\t${db:Status-Status}\t${Version}\n"])
    automatic = probe(["apt-mark", "showauto"])
    if status.returncode or automatic.returncode:
        raise RuntimeError("Could not read the APT package state")
    auto = set(automatic.stdout.splitlines())
    return {name: [state, version, name in auto or name.split(":")[0] in auto]
            for name, state, version in (line.split("\t") for line in status.stdout.splitlines())}


def package_identity(name):
    try:
        return file_metadata(Path("/var/lib/dpkg/info") / (name + ".list"))
    except OSError:
        return None


class Dependencies:
    def __init__(self, app):
        self.app = app
        directory = app.ROOT / "deps"
        self.requirements = json.loads((directory / "compatibility.json").read_text())
        self.releases = {item["name"]: item for item in
                         json.loads((directory / "tools.json").read_text()).get(host.release_target(), [])}
        self.catalog = Catalog(app.ROOT)
        self.mason = self.catalog.mason
        self.packages = {}
        self.libraries = {}
        for line in (directory / "apt.txt").read_text().splitlines():
            if not line or line.startswith("#"):
                continue
            package, *names = line.split()
            if len(names) == 1 and names[0].startswith("soname="):
                self.libraries[package] = names[0].split("=", 1)[1]
            else:
                self.packages.update(dict.fromkeys(names, package))
        self.brew = {}
        if host.DARWIN:
            self.packages = dict.fromkeys(platform_tools(self.packages))
            self.brew = {
                "tmux": "tmux", "node": "node", "npm": "node",
                "rg": "ripgrep", "fd": "fd",
                "gh": "gh", "lazygit": "lazygit", "nvim": "neovim",
                "pandoc": "pandoc", "typst": "typst", "tree-sitter": "tree-sitter",
                "zellij": "zellij",
            }
        self.names = sorted(platform_tools(self.packages.keys() | self.requirements.keys()))
        self.receipt = app.STATE / "dependencies.json"
        self.records = app.Manager.read_json(self.receipt) or {"apt": {}, "files": {}, "transactions": []}
        self.base_path = self.public_path()
        self.env = dict(os.environ, PATH=os.pathsep.join(map(str, self.base_path)), LC_ALL="C")
        self.owned_packages = None
        self._observation = None

    @contextmanager
    def observation(self):
        """Reuse evidence on a fresh instance until the outer display query exits."""
        if self._observation is not None:
            yield
            return
        self._observation = {}
        try:
            yield
        finally:
            self._observation = None

    def _observe(self, key, read, *args):
        if self._observation is None:
            return read(*args)
        if key not in self._observation:
            self._observation[key] = read(*args)
        return self._observation[key]

    def _observe_probe(self, mode, name, path, env, read, *args):
        if self._observation is None:
            return read(*args)
        key = (mode, name, os.fspath(path), tuple(sorted(env.items())), os.getcwd())
        return self._observe(key, read, *args)

    def observed_size(self, path):
        return self._observe(("size", path), path_size, path)

    def public_path(self):
        paths = dict.fromkeys([*map(Path, os.environ.get("PATH", "").split(os.pathsep)),
                               self.app.ENTRY.parent, Path("/usr/local/bin"), Path("/usr/bin")])
        texbin = Path("/Library/TeX/texbin")
        try:
            tex_available = host.DARWIN and texbin.is_dir()
        except OSError:
            tex_available = False
        if tex_available:
            # MacTeX's shared tools are commonly outside the login PATH.
            paths[texbin] = None
        inherited = os.environ.get("RENORM_DATA")
        private = [self.app.RUNTIME_DATA.resolve()]
        if inherited:
            private.append(Path(inherited).resolve())
        return [p for p in paths if p.is_absolute() and not any(
            p.resolve().is_relative_to(root) for root in private)]

    def saved(self):
        return self._observe(("selection", self.app.RUNTIME_DATA / "dependencies.json"),
                             read_runtime_selection, self.app)

    def store(self):
        self.app.Manager.write_file(self.receipt, json.dumps(self.records, indent=2) + "\n")

    def snapshot_records(self):
        return json.loads(json.dumps(self.records))

    def restore_records(self, records):
        self.records = json.loads(json.dumps(records))
        self.owned_packages = None
        self.store()

    def mason_selection(self):
        """Return recorded Private Mason installations (intent, not health)."""
        import renorm_private
        try:
            records = renorm_private.load(self.app)
        except renorm_private.FormatError as error:
            raise RuntimeError(str(error)) from error
        return sorted(name for name, record in records["installations"].items()
                      if record["backend"] == renorm_private.BACKEND_MASON)

    def mason_receipts(self, with_size=False):
        """Return installed Mason packages with receipt content and ownership evidence."""
        packages = self._observe("mason receipts", self._mason_receipts)
        if with_size:
            return {name: dict(item, size=self.observed_size(Path(item["path"])))
                    for name, item in packages.items()}
        return packages

    def _mason_package_dirs(self):
        try:
            return sorted((self.app.RUNTIME_DATA / "mason/packages").iterdir())
        except OSError:
            return []

    def _mason_receipts(self):
        result = {}
        entries = self._observe("mason package directories", self._mason_package_dirs)
        for package in entries:
            receipt = package / "mason-receipt.json"
            if package.is_symlink() or not package.is_dir() or receipt.is_symlink() or not receipt.is_file():
                continue
            data = self.mason_receipt(package.name)
            if not isinstance(data, dict):
                continue
            try:
                digest = file_digest(receipt)
            except (OSError, ValueError):
                continue
            source = data.get("source")
            identifier = source.get("id") if isinstance(source, dict) else None
            version = identifier.rsplit("@", 1)[1] if isinstance(identifier, str) and "@" in identifier else None
            item = {
                "name": package.name,
                "path": str(package),
                "source": identifier,
                "version": version,
                "receipt_sha256": digest,
            }
            result[package.name] = item
        return result

    def mason_unknown(self):
        """Present Mason packages without a current Private record are unowned."""
        import renorm_private
        records = renorm_private.load(self.app)["installations"]
        result = []
        entries = self._observe("mason package directories", self._mason_package_dirs)
        for package in entries:
            record = records.get(package.name)
            if not record or record.get("backend") != renorm_private.BACKEND_MASON:
                result.append(package.name)
        return result

    def mason_record(self, name):
        return (self.records.get("mason") or {}).get(name)

    def mason_owned(self, name, packages=None):
        """Ownership is proven only by a Private Mason record, never a receipt."""
        import renorm_private
        return renorm_private.has_record(
            self.app, name, renorm_private.BACKEND_MASON)

    def _mason_bin_links(self, bin_root, package, previous):
        if not bin_root.is_dir() or bin_root.is_symlink():
            return []
        result = []
        for entry in bin_root.iterdir():
            if not entry.is_symlink():
                continue
            try:
                target = entry.resolve()
            except OSError:
                target = entry.parent / os.readlink(entry)
            if target.is_relative_to(package.resolve()) or target.is_relative_to(previous.resolve()):
                result.append(entry)
        return result

    def remove_mason_from_stage(self, stage, names):
        """Remove managed packages and their bin links from a candidate runtime."""
        packages = self.mason_receipts()
        for name in names:
            if not self.mason_owned(name, packages):
                raise RuntimeError(f"Mason package ownership changed: {name}")
            previous = self.app.RUNTIME_DATA / "mason/packages" / name
            package = stage / "mason/packages" / name
            for link in self._mason_bin_links(stage / "mason/bin", package, previous):
                link.unlink()
            for path in (package, stage / "mason/staging" / name):
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                elif path.exists() or path.is_symlink():
                    path.unlink()

    def managed_resolved(self, path):
        """True when a path really resolves inside the private runtime.

        A lexical path inside the runtime that resolves outside is not Private.
        """
        try:
            return Path(path).resolve().is_relative_to(self.app.RUNTIME_DATA.resolve())
        except (OSError, RuntimeError):
            return False


    def shared_candidates(self, name):
        """Yield public installations in PATH order, excluding managed copies."""
        aliases = (name, *self.requirements.get(name, {}).get("aliases", []))
        seen = set()
        for directory in (*self.base_path, self.app.RUNTIME_DATA / "bin"):
            for alias in aliases:
                path = directory / alias
                try:
                    if not path.is_file() or not os.access(path, os.X_OK):
                        continue
                    resolved = path.resolve()
                except OSError:
                    continue
                if resolved in seen or self.managed_resolved(path):
                    continue
                seen.add(resolved)
                yield path

    def _private_runtime_path(self, runtime=None):
        return Path(self.app.RUNTIME_DATA if runtime is None else runtime)

    def _private_runtime_raw(self, runtime=None):
        return Path(os.path.abspath(self._private_runtime_path(runtime)))

    def _private_runtime_anchor(self, runtime=None):
        raw = self._private_runtime_raw(runtime)
        try:
            if raw.is_symlink():
                return None, "Private runtime root is a symlink"
            return raw.resolve(), ""
        except (OSError, RuntimeError) as error:
            return None, f"Private runtime root is unverifiable: {error}"

    def private_release_root(self, name, runtime=None):
        if name not in self.releases:
            return None
        return self._private_runtime_path(runtime) / "tools" / name

    def private_release_candidate(self, name, path, *, runtime=None):
        root = self.private_release_root(name, runtime)
        if root is None:
            return False
        try:
            return Path(os.path.abspath(path)).is_relative_to(
                Path(os.path.abspath(root)))
        except (OSError, RuntimeError, ValueError):
            return False

    def private_release_target_error(self, name, path, *, runtime=None):
        """Require a Private release executable to belong to its installation."""
        if name not in self.releases:
            return ""
        if not self.private_release_candidate(name, path, runtime=runtime):
            return "Private release target is outside its installation"
        anchor, error = self._private_runtime_anchor(runtime)
        if error:
            return error
        try:
            target = Path(path).resolve()
            expected = anchor / "tools" / name
            if not target.is_relative_to(expected):
                return "Private release target is outside its installation"
        except (OSError, RuntimeError):
            return "Private release target is unverifiable"
        return ""

    def _private_mason_runtime(self, path, runtime=None):
        if runtime is not None:
            return Path(runtime)
        raw_runtime = self._private_runtime_raw()
        try:
            if Path(os.path.abspath(path)).is_relative_to(raw_runtime / "mason"):
                return raw_runtime
        except (OSError, ValueError):
            pass
        return None

    def mason_target_error(self, name, path, *, runtime=None):
        """Require a Private Mason executable to belong to its package."""
        if name not in self.mason:
            return ""
        root = self._private_mason_runtime(path, runtime)
        if root is None:
            return ""
        anchor, error = self._private_runtime_anchor(root)
        if error:
            return error
        raw_root = Path(os.path.abspath(root))
        raw_path = Path(os.path.abspath(path))
        try:
            allowed = (raw_path.is_relative_to(raw_root / "mason/bin")
                       or raw_path.is_relative_to(raw_root / "mason/packages" / name))
        except (OSError, ValueError):
            return "Mason package target is unverifiable"
        if not allowed:
            return "Mason package target is outside its installation"
        try:
            target = Path(path).resolve()
            package = anchor / "mason/packages" / name
            if not target.is_relative_to(package):
                return "Mason package target is outside its installation"
        except (OSError, RuntimeError):
            return "Mason package target is unverifiable"
        return ""

    def _mason_companion(self, name, path):
        info = self.mason.get(name, {})
        executable = info.get("version_executable")
        if not executable:
            return None, ""
        companion = Path(path).parent / executable
        if not os.path.lexists(companion):
            return None, ""
        if not companion.is_file() or not os.access(companion, os.X_OK):
            return companion, "Mason version companion is unavailable or not executable"
        return companion, ""

    def mason_probe_target_error(self, name, path, *, runtime=None):
        """Require the primary and selected companion to belong to the package."""
        if name not in self.mason:
            return ""
        root = self._private_mason_runtime(path, runtime)
        if root is None:
            return ""
        error = self.mason_target_error(name, path, runtime=root)
        if error:
            return error
        companion, error = self._mason_companion(name, path)
        if error:
            return error
        if companion is not None:
            return self.mason_target_error(name, companion, runtime=root)
        return ""

    def candidate_evidence(self, name, path, *, recheck=False, probe=True):
        """Validate an installation independently of the configured provider."""
        import renorm_validation

        path = Path(path)
        if probe:
            result = renorm_validation.probe_candidate(self, name, path, recheck=recheck)
        else:
            result = renorm_validation.cached_candidate(self, name, path)
            if result is None:
                result = {"ok": False, "version": "unavailable",
                          "error": "compatibility has not been checked; recheck in Manager",
                          "cached": False, "unverified": True}
        return result

    def provider_paths(self, name, provider):
        """Yield installed candidates for one provider in deterministic order."""
        try:
            paths = []
            if provider == "private":
                import renorm_private
                record = renorm_private.record(self.app, name)
                if record and record.get("backend") == renorm_private.BACKEND_RELEASE                         and name in self.releases:
                    directory = Path(record["location"])
                    entry = directory / self.release_entry(name)
                    paths.append(entry if entry.exists() or entry.is_symlink() else directory)
                elif record and record.get("backend") == renorm_private.BACKEND_MASON \
                        and name in self.mason:
                    private = self.app.RUNTIME_DATA / "mason/bin" / self.mason[name]["executable"]
                    package = Path(record["location"])
                    if private.exists() or private.is_symlink():
                        paths.append(private)
                    else:
                        entry = package / self.mason[name]["executable"]
                        paths.append(entry if entry.is_file() or entry.is_symlink() else package)
            elif name in self.mason:
                paths = self.mason_external_paths(name)
            else:
                paths = list(self.shared_candidates(name))
            return paths
        except (OSError, RuntimeError):
            return []

    def resolve(self, name, config=None, *, policy=None, recheck=False,
                probe=True, exclude=None):
        """Return the authoritative provider decision for one installation.

        Only the configured provider is eligible. Shared candidates keep PATH
        precedence, including Mason ordering, so an incompatible leading
        installation is never bypassed. Later candidates remain available to
        inventory and diagnostics.
        """
        provider = policy or self.configured_policy(config, name)
        if provider not in ("private", "shared"):
            raise RuntimeError(f"Unknown dependency policy for {name}: {provider}")
        paths = self.provider_paths(name, provider)
        if exclude is not None:
            paths = [path for path in paths if not exclude(name, path)]

        target = result = None
        candidates = []
        if paths:
            path = Path(paths[0])
            result = self.candidate_evidence(name, path, recheck=recheck, probe=probe)
            if (result is not None and result.get("missing")
                    and name in self.mason and Path(paths[0]).is_dir()):
                result = dict(result, error="declared Mason executable is missing")
            if result is not None and provider == "private":
                if name in self.mason:
                    error = self.mason_probe_target_error(name, paths[0])
                elif name in self.releases:
                    error = self.private_release_target_error(name, paths[0])
                else:
                    error = ""
                if error:
                    result = dict(result, ok=False, error=error,
                                  invalid_private=True, unverified=False)
            candidates.append({"source": provider, "path": path, **result})
            if result.get("ok") and not result.get("unverified"):
                target = path
        if target is not None:
            status = "compatible"
        elif result is None:
            status = "uninstalled"
        elif result.get("missing") and not Path(paths[0]).exists():
            status = "uninstalled"
        elif result.get("missing"):
            status = "incompatible"
        elif result.get("unverified"):
            status = "not-checked"
        else:
            status = "incompatible"

        alternative = None
        if target is None:
            alternative = self._leading_alternative(name, provider, probe=probe,
                                                     recheck=recheck, exclude=exclude)

        return {
            "name": name,
            "provider": provider,
            "target": target,
            "result": result,
            "status": status,
            "error": self.provider_error(name, provider, paths, result, alternative),
            "installable": bool(provider == "private"
                                and self.policy_supported(name, "private")),
            "candidates": candidates,
            "alternative": alternative,
        }

    def _leading_alternative(self, name, provider, *, probe, recheck, exclude):
        other = "private" if provider == "shared" else "shared"
        paths = self.provider_paths(name, other)
        if exclude is not None:
            paths = [path for path in paths if not exclude(name, path)]
        if not paths:
            return None
        path = Path(paths[0])
        result = self.candidate_evidence(name, path, probe=False)
        if result.get("unverified") and probe:
            result = self.candidate_evidence(name, path, recheck=recheck, probe=True)
        return {"source": other, "path": path, **result}

    def provider_error(self, name, provider, paths, result, alternative):
        if result and result.get("ok") and not result.get("unverified"):
            return ""
        if provider == "private":
            if not paths:
                if self.policy_supported(name, "private"):
                    return f"Private {name} is not installed; install it in Manager"
                return f"Private {name} has no supported backend"
            if result and result.get("unverified"):
                detail = result.get("error") or "compatibility has not been checked"
                return f"Private {name} at {paths[0]} is not checked: {detail}"
            detail = (result or {}).get("error") or "compatibility check failed"
            return (f"Private {name} at {paths[0]} is incompatible: {detail}; "
                    "reinstall or repair it in Manager")
        if not paths:
            return (f"Shared {name} is not installed; install a compatible "
                    f"Shared {name} and place it first in PATH")
        if result and result.get("unverified"):
            detail = result.get("error") or "compatibility has not been checked"
            return f"Shared {name} at {paths[0]} is not checked: {detail}"
        detail = (result or {}).get("error") or "compatibility check failed"
        return (f"Shared {name} takes precedence at {paths[0]} but is incompatible: "
                f"{detail}; fix, update, or remove that installation")

    def configured_policy(self, config, name):
        """Return the configured policy without probing installation state."""
        overrides = ((config or {}).get("dependencies", {}) or {}).get("overrides", {}) or {}
        return overrides.get(name) or self.default_policy(name)

    def previous_target(self, name):
        """Return evidence for the wrapper's current execution target, if any."""
        parsed = command_target(self.app.RUNTIME_DATA, name)
        if parsed is not None:
            return parsed
        saved = (self.saved().get("selected") or {}).get(name)
        if not saved:
            return None
        path = Path(saved)
        if not path.is_absolute():
            path = self.app.RUNTIME_DATA / path
        try:
            return path if path.is_file() and os.access(path, os.X_OK) else None
        except OSError:
            return None

    def ensure_command(self, name, target):
        """Write one explicit wrapper target during a reviewed operation."""
        commands = self.app.RUNTIME_DATA / "commands"
        if commands.is_symlink():
            raise RuntimeError(f"Unsafe commands directory: {commands}")
        commands.mkdir(parents=True, exist_ok=True)
        path = commands / name
        if path.is_symlink():
            raise RuntimeError(f"Unsafe command wrapper: {path}")
        target = Path(target)
        if not target.is_file() or not os.access(target, os.X_OK):
            raise RuntimeError(f"{name} is unavailable; run renorm manage install to repair")
        if command_matches(self.app.RUNTIME_DATA, name, str(target)):
            return path
        content = command_script(name, str(target))
        with tempfile.NamedTemporaryFile(mode="w", dir=commands, prefix=".renorm-command-",
                                         delete=False) as staged:
            temporary = Path(staged.name)
            try:
                staged.write(content)
                os.fchmod(staged.fileno(), 0o755)
                staged.flush()
                os.fsync(staged.fileno())
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        return path

    def policy_capabilities(self, name):
        """Return the ownership choices that are actually possible.

        Private means a RenormTerm-owned release or Mason package. Shared means
        an existing user installation. No Shared installation or provisioning
        backend exists.
        """
        mason = name in self.mason
        release = name in self.releases
        private = self.policy_supported(name, "private")
        shared = self.policy_supported(name, "shared")
        return {
            "shared": shared,
            "private": private,
            "release": release,
            "mason": mason,
        }

    def default_policy(self, name):
        if name in self.releases or name in self.mason:
            return "private"
        return "shared"

    def policy_supported(self, name, policy):
        """Return whether the platform/backend allows a policy, installed or not."""
        if policy == "private":
            return name in self.releases or name in self.mason
        if policy == "shared":
            return True
        return False

    def normalized_config(self, config):
        """Validate overrides, including explicit policies equal to the default."""
        overrides = (config.get("dependencies") or {}).get("overrides") or {}
        result = {}
        for name, policy in overrides.items():
            if not self.policy_supported(name, policy):
                raise RuntimeError(f"{name}: the {policy} policy is not supported")
            result[name] = policy
        normalized = dict(config)
        normalized["dependencies"] = {"overrides": result}
        return normalized

    def mason_provider(self, name, policy):
        """Plan one Mason tool using its configured provider.

        ``provider`` is the configured Private/Shared provider.  ``install``
        reports that a Private Mason package still needs provisioning.
        """
        decision = self.resolve(name, policy=policy)
        install = (policy == "private" and decision["target"] is None
                   and self.policy_supported(name, "private"))
        chosen = decision.get("result") or {}
        return {
            "name": name,
            "policy": policy,
            "provider": policy if decision["target"] is not None else None,
            "install": install,
            "target": str(decision["target"]) if decision["target"] is not None else None,
            "version": chosen.get("version"),
            "label": self.mason.get(name, {}).get("label", name),
            "reason": decision["error"],
        }

    def private_tools(self, with_size=False):
        """Return recorded Private release installations, including broken ones."""
        tools = self._observe("private tools", self._private_tools)
        if with_size:
            return {name: dict(item, size=self.observed_size(Path(item["directory"])))
                    for name, item in tools.items()}
        return tools

    def _private_tools(self):
        import renorm_private
        result = {}
        records = renorm_private.load(self.app)["installations"]
        for name, record in records.items():
            if record.get("backend") != renorm_private.BACKEND_RELEASE:
                continue
            directory = Path(record["location"])
            entry = directory / self.release_entry(name)
            try:
                chosen = entry if entry.exists() or entry.is_symlink() else directory
            except OSError:
                chosen = directory
            result[name] = {
                "name": name,
                "directory": str(directory),
                "path": str(chosen),
            }
        return result

    def private_release_names(self, selected=None):
        import renorm_private
        return sorted(name for name, record in
                      renorm_private.load(self.app)["installations"].items()
                      if record.get("backend") == renorm_private.BACKEND_RELEASE)

    def _private_selection(self, name, value):
        path = Path(value)
        return not path.is_absolute() or path.is_relative_to(self.app.RUNTIME_DATA)

    def release_refresh_names(self, selected=None):
        """Recorded Private releases whose current pin or content is broken."""
        import renorm_private
        records = renorm_private.load(self.app)
        names = []
        for name, record in sorted(records["installations"].items()):
            if record.get("backend") != renorm_private.BACKEND_RELEASE:
                continue
            state = renorm_private.classify(self.app, name, records)
            if state["status"] == renorm_private.BROKEN and state["reason"] in (
                    "pin-mismatch", "corrupt", "incomplete"):
                names.append(name)
        return names

    def bundle_unchanged(self, name):
        return self._observe(("bundle identity", name), self._bundle_unchanged, name)

    def _bundle_unchanged(self, name):
        bundle = (self.records.get("files") or {}).get(name)
        if not bundle:
            return False
        try:
            directory = Path(bundle["directory"])
            recorded = bundle["files"]
            link = self.app.ENTRY.parent / name
            if directory.is_symlink() or not directory.is_dir():
                return False
            if set(map(str, path_list(directory))) != set(recorded) - {str(link)}:
                return False
            return all(identity(Path(path)) == info for path, info in recorded.items())
        except (OSError, KeyError, TypeError):
            return False

    def origin(self, name, path):
        resolved = path.resolve()
        if path.is_relative_to(self.app.RUNTIME_DATA):
            return "private"
        bundle = self.records["files"].get(name, {}).get("files", {})
        if str(path) in bundle:
            try:
                if all(file_metadata(entry) == bundle.get(str(entry), [])[:4]
                       for entry in {path, resolved}):
                    return "RenormTerm shared release"
            except OSError:
                pass
            return "existing shared (release changed)"
        if host.DARWIN and resolved.is_relative_to("/opt/homebrew/Cellar"):
            return "Homebrew"
        package = self.packages.get(name)
        if path.parent.resolve() == Path("/usr/bin") and any(
                candidate.split(":")[0] == package for candidate in self.records["apt"]):
            return "RenormTerm APT" if any(key.split(":")[0] == package for key in self.apt_owned()) else "existing shared (APT changed)"
        return "existing shared"

    def check(self, name, path, env=None):
        env = self.env if env is None else env
        if name == "gh":
            # Even version and help probes can create a telemetry device ID.
            env = dict(env, GH_TELEMETRY="0")
        return self._observe_probe("compatibility", name, path, env, self._check, name, path, env)

    def _check(self, name, path, env):
        spec = self.requirements.get(name, {})
        version = "unavailable"
        try:
            result = probe([path, spec.get("version", "--version")], env)
            if result.returncode == 0:
                version = next(iter(result.stdout.splitlines()), version)
            elif name != "termpdf":
                return version, "version command failed"
            if name == "tmux":
                result = probe([path, "-N", "-S", "/dev/null/renormterm", "list-panes"], env)
                if "usage:" in result.stdout or "unknown option" in result.stdout:
                    return version, "missing non-starting client (-N)"
            if not self.accepts_version(name, version):
                return version, f"requires >= {spec['minimum']}"
            for args, required in spec.get("interfaces", []):
                result = probe([path, *args], env)
                if (result.returncode and name != "tmux") or any(s not in result.stdout for s in required):
                    return version, f"missing interface {' '.join(args)} ({', '.join(required)})"
        except (OSError, sp.TimeoutExpired) as error:
            return version, str(error)
        return version, ""

    def capability(self, name, capability, path, env=None):
        env = self.env if env is None else env
        return self._observe_probe(
            "capability", (name, capability), path, env,
            tool_capability, self.requirements, name, capability, path, env)

    def accepts_version(self, name, version):
        floor = self.requirements.get(name, {}).get("minimum")
        if floor is None:
            return True
        numbers = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", version)
        return bool(numbers and tuple(int(number or 0) for number in numbers.groups())
                    >= tuple(map(int, floor.split("."))))

    def apt_available(self, name, package):
        return self._observe_probe("apt candidate", name, package, self.env,
                                   self._apt_available, name, package)

    def _apt_available(self, name, package):
        try:
            result = probe(["apt-cache", "policy", package], self.env)
        except (OSError, sp.TimeoutExpired):
            return False
        version = re.search(r"^\s*Candidate:\s*(\S+)", result.stdout, re.MULTILINE)
        return bool(not result.returncode and version and version[1] != "(none)"
                    and self.accepts_version(name, version[1]))



    def mason_receipt(self, name):
        path = self.app.RUNTIME_DATA / "mason/packages" / name / "mason-receipt.json"
        return self._observe(("mason receipt", path), self._read_mason_receipt, path)

    def _read_mason_receipt(self, path):
        try:
            if path.is_symlink():
                return None
            return json.loads(path.read_text())
        except (FileNotFoundError, OSError, ValueError):
            return None

    def _mason_binary(self, name, path, *, runtime=None):
        companion, _error = self._mason_companion(name, path)
        if companion is not None and companion.is_file() and os.access(companion, os.X_OK):
            return companion
        return Path(path)

    def _mason_probe(self, name, path, env=None, *, runtime=None):
        """Return a version and whether the executable starts successfully."""
        root = self._private_mason_runtime(path, runtime)
        if root is not None:
            error = self.mason_probe_target_error(name, path, runtime=root)
            if error:
                return "unavailable", False
        binary = self._mason_binary(name, path, runtime=root)
        env = self.env if env is None else env
        return self._observe_probe("mason start", (name, os.fspath(path)), binary,
                                   env, self._probe_mason_binary, binary, env)

    def _probe_mason_binary(self, binary, env):
        try:
            result = probe([binary, "--version"], env, timeout=8)
        except (OSError, sp.TimeoutExpired):
            return "unavailable", False
        output = (result.stdout or "").strip()
        version = next(iter(output.splitlines()), "unavailable").strip() or "unavailable"
        if result.returncode == 0:
            return version, True
        # LSP servers such as pyright-langserver and vscode-json-language-server
        # reject --version after successfully starting their Node runtime.
        if ("connection input stream is not set" in output.lower()
                or "command line parameters" in output.lower()):
            return version, True
        return version, False

    def _xcode_clangd(self):
        try:
            result = probe(["/usr/bin/xcrun", "--find", "clangd"], self.env, timeout=2)
            path = Path(result.stdout.strip())
            if result.returncode == 0 and path.is_absolute():
                return path
        except (OSError, sp.TimeoutExpired):
            pass
        return None

    def _clangd_paths(self, paths):
        shim = Path("/usr/bin/clangd")
        tried_xcode = False
        for path in paths:
            if host.DARWIN and path == shim:
                tried_xcode = True
                if xcode := self._xcode_clangd():
                    yield xcode
            else:
                yield path
        if host.DARWIN:
            if not tried_xcode and (xcode := self._xcode_clangd()):
                yield xcode
            brew = Path(host.homebrew())
            yield brew.parent.parent / "opt/llvm/bin/clangd"
        elif host.LINUX:
            versioned = []
            for path in Path("/usr/bin").glob("clangd-*"):
                if (major := path.name.removeprefix("clangd-")).isdigit():
                    versioned.append((int(major), path))
            yield from (path for _, path in sorted(versioned, reverse=True))

    def external_mason_probe(self, name, path):
        if name != "clangd":
            return self._mason_probe(name, path)
        path = Path(path)
        return self._observe_probe("external clangd", name, path, self.env, self._check_clangd, path)

    def _check_clangd(self, path):
        version = "unavailable"
        if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
            return version, False
        try:
            runtime = self.app.RUNTIME_DATA.resolve()
            if path.is_relative_to(self.app.RUNTIME_DATA) or path.resolve().is_relative_to(runtime):
                return version, False
            result = probe([path, "--version"], self.env, timeout=2)
            version = next(iter(result.stdout.splitlines()), version)
            match = re.match(r"(?:(?:Apple|Ubuntu|Debian) )?clangd version (\d+)\.\d+\.\d+\b", version)
            if result.returncode or not match:
                return version, False
            with tempfile.TemporaryDirectory(prefix="renorm-clangd-") as folder:
                root = Path(folder)
                env = dict(self.env, HOME=folder, XDG_CACHE_HOME=folder, XDG_CONFIG_HOME=folder)
                fixtures = (
                    ("check.c", "cc", "c17", "#include <stddef.h>\nsize_t size(void) { return 1; }\n"),
                    ("check.cpp", "c++", "c++17", "#include <cstddef>\nstd::size_t size() { return 1; }\n"),
                )
                commands = []
                for filename, compiler, standard, source in fixtures:
                    driver = shutil.which(compiler, path=env["PATH"])
                    if not driver:
                        return version, False
                    entry = root / filename
                    entry.write_text(source)
                    commands.append({"directory": folder, "file": str(entry),
                                     "arguments": [driver, f"-std={standard}", "-c", str(entry)]})
                (root / "compile_commands.json").write_text(json.dumps(commands))
                for command in commands:
                    result = probe([path, f"--check={command['file']}", "--log=info"],
                                   env, timeout=2, cwd=root)
                    if result.returncode or "All checks completed, 0 errors" not in result.stdout:
                        return version, False
        except (OSError, RuntimeError, sp.TimeoutExpired):
            return version, False
        return version, True

    def mason_presence(self, name):
        """Return installation presence for one Mason package without judging compatibility."""
        info = self.mason.get(name)
        if not info:
            raise RuntimeError(f"Unknown Mason tool: {name}")
        executable = info["executable"]
        private = self.app.RUNTIME_DATA / "mason/bin" / executable
        private = private if _executable(private) else None
        package = self.app.RUNTIME_DATA / "mason/packages" / name
        receipt = self.mason_receipt(name)
        source = (receipt or {}).get("source")
        identifier = source.get("id") if isinstance(source, dict) else None
        version = identifier.rsplit("@", 1)[1] if isinstance(identifier, str) and "@" in identifier else None
        return {
            "name": name,
            "label": info.get("label", name),
            "executable": executable,
            "private": private,
            "package": package.is_dir() and not package.is_symlink(),
            "version": version,
            "runtime": list(info.get("runtime", [])),
        }

    def mason_external_paths(self, name):
        """Return ordered external Mason candidates without probing them."""
        executable = self.mason[name]["executable"]
        paths = (directory / executable for directory in self.base_path)
        if name == "clangd":
            paths = self._clangd_paths(paths)
        return list(self._external_mason_paths(name, paths))

    def _external_mason_paths(self, name, paths):
        runtime = self.app.RUNTIME_DATA.resolve()
        seen = set()
        for path in paths:
            try:
                if not path.is_file() or not os.access(path, os.X_OK):
                    continue
                resolved = path.resolve()
                if (path.is_relative_to(self.app.RUNTIME_DATA)
                        or resolved.is_relative_to(runtime) or resolved in seen):
                    continue
                seen.add(resolved)
                yield path
            except OSError:
                continue

    def source(self, name, path, origin):
        if origin == "private":
            return "private"
        system = {"cc", "c++", "make", "git", "curl", "gio", "systemctl",
                  "systemd-run", "bash"}
        if name in system or (path.parent.resolve() == Path("/usr/bin") and origin == "existing shared"
                              and name not in self.records.get("apt", {})):
            return "system"
        return "shared"

    def ownership(self, name, path, origin):
        if origin in ("private", "RenormTerm shared release", "RenormTerm APT"):
            return "renormterm"
        if name in self.records.get("brew", {}):
            return "renormterm"
        if origin == "Homebrew":
            return "user"
        if self.source(name, path, origin) == "system":
            return "system"
        return "unknown"

    def backend(self, name, path, origin):
        if origin == "private":
            if name in self.mason:
                return "Mason"
            return "Official Release" if name in self.releases else "External"
        if origin in ("RenormTerm shared release", "existing shared (release changed)"):
            return "Official Release"
        if origin == "Homebrew":
            return "Homebrew"
        if origin in ("RenormTerm APT", "existing shared (APT changed)"):
            return "APT"
        resolved = path.resolve()
        if host.DARWIN and (resolved.is_relative_to("/opt/homebrew") or
                            "/Cellar/" in str(resolved)):
            return "Homebrew"
        if self.source(name, path, origin) == "system":
            return "System"
        return "External"


    def inventory(self, names, *, probe=False):
        """Observe both providers for each name without judging configuration."""
        selected = self.saved().get("selected") or {}
        result = {}
        for name in names:
            result[name] = {
                "mason": self.mason_presence(name) if name in self.mason else None,
                "candidates": self._inventory_candidates(
                    name, selected.get(name), probe=probe),
            }
        return result

    def _inventory_candidates(self, name, saved, *, probe):
        rows, seen = [], set()

        def add(path, source, *, selected=False):
            path = Path(path)
            try:
                identity = str(path.resolve())
            except OSError:
                identity = str(path)
            if identity in seen:
                for row in rows:
                    if str(row["path"].resolve()) == identity:
                        row["selected"] = row["selected"] or selected
                        break
                return
            seen.add(identity)
            origin = self.origin(name, path)
            evidence = self.candidate_evidence(name, path, probe=probe)
            ownership = self.ownership(name, path, origin)
            if source == "private" and name in self.mason:
                ownership = ("renormterm" if self.mason_owned(name)
                             else "user")
            rows.append({
                "name": name,
                "path": path,
                "source": self.source(name, path, origin),
                "backend": self.backend(name, path, origin),
                "origin": origin,
                "ownership": ownership,
                "version": evidence.get("version", "unavailable"),
                "compatible": bool(evidence.get("ok") and not evidence.get("unverified")),
                "unverified": bool(evidence.get("unverified")),
                "error": evidence.get("error") or "",
                "selected": selected,
            })

        if name in self.mason:
            presence = self.mason_presence(name)
            if presence["private"] is not None:
                add(presence["private"], "private", selected=bool(
                    saved and self._same_selection(name, saved, presence["private"])))
            elif presence["package"]:
                package = self.app.RUNTIME_DATA / "mason/packages" / name
                entry = package / self.mason[name]["executable"]
                add(entry if entry.is_file() else package, "private", selected=bool(
                    saved and self._same_selection(name, saved, entry)))
        elif name in self.releases:
            directory = self.app.RUNTIME_DATA / "tools" / name
            try:
                present = directory.exists() or directory.is_symlink()
                entry = directory / self.release_entry(name)
                chosen = entry if present and (entry.exists() or entry.is_symlink()) else directory
            except OSError:
                present = True
                entry = directory / self.release_entry(name)
                chosen = directory
            if present:
                add(chosen, "private", selected=bool(
                    saved and self._same_selection(name, saved, chosen)))

        for path in self.provider_paths(name, "shared"):
            add(path, "shared")

        if isinstance(saved, str):
            path = Path(saved)
            if not path.is_absolute():
                path = self.app.RUNTIME_DATA / path
            add(path, "private" if self._private_selection(name, saved) else "shared",
                selected=True)
        return rows

    def _same_selection(self, name, saved, path):
        try:
            value = Path(saved)
            if not value.is_absolute():
                value = self.app.RUNTIME_DATA / value
            return value.resolve() == Path(path).resolve()
        except (OSError, RuntimeError):
            return False

    def scan(self, names=None, full=False, quiet=False, policies=None,
             libraries=None, exclude=None):
        """Resolve the configured provider for each tool via :meth:`resolve`."""
        policies = policies or {}
        selected = {}
        for name in (self.names if names is None else names):
            policy = policies.get(name) or self.default_policy(name)
            decision = self.resolve(name, policy=policy, probe=True,
                                    recheck=full, exclude=exclude)
            if not quiet:
                for item in decision["candidates"]:
                    path = item["path"]
                    print(f"{name}: {path} -> {path.resolve()} | "
                          f"{item.get('version') or 'unavailable'} | "
                          f"{self.origin(name, path)} | {item.get('error') or 'compatible'}")
            if decision["target"] is not None:
                selected[name] = decision["target"]
            elif not quiet:
                print(f"{name}: {decision['error']}")
        for package, library in self.libraries.items():
            if libraries is not None and package not in libraries:
                continue
            try:
                ctypes.CDLL(library)
                if not quiet:
                    print(f"{library}: available ({package})")
            except OSError:
                if not quiet:
                    print(f"{library}: missing ({package})")
                selected[package] = None
        return selected

    def encode(self, path):
        return str(path.relative_to(self.app.RUNTIME_DATA) if path.is_relative_to(self.app.RUNTIME_DATA) else path)

    def release_entry(self, name):
        release = self.releases.get(name, {})
        return release["members"][0] if "tree" in release else name

    def verify(self, name, path, env=None):
        """Exercise features which cannot be verified by CLI help alone."""
        env = dict(self.env if env is None else env)
        with tempfile.TemporaryDirectory(prefix="renorm-probe-",
                                         dir="/private/tmp" if host.DARWIN else None) as folder:
            temp = Path(folder)
            for key in ("CONFIG", "DATA", "STATE", "CACHE"):
                env[f"XDG_{key}_HOME"] = str(temp / key.lower())
            def checked(*args, timeout=12):
                result = probe([path, *args], env, timeout=timeout, cwd=temp)
                if result.returncode:
                    raise RuntimeError(f"{name} {' '.join(map(str, args))}: {result.stdout.strip()}")
                return result.stdout

            if name == "nvim":
                checked("--headless", "-u", "NONE", "-i", "NONE",
                        "+lua local ok,err=pcall(function() assert(vim.lsp.enable and vim.system "
                        "and vim.treesitter.language.add) end); if not ok then "
                        "io.stderr:write(tostring(err)..'\\n'); vim.cmd('cquit') end", "+qa")
                checked("--headless", "-u", "NONE", "-i", "NONE",
                        "+lua local ok,err=pcall(vim.api.nvim_create_autocmd, 'OptionSet', "
                        "{pattern='modified',callback=function() end}); if not ok then "
                        "io.stderr:write(tostring(err)..'\\n'); vim.cmd('cquit') end", "+qa")
            elif name == "tmux":
                socket = temp / "tmux"
                env.pop("TMUX", None)
                checked("-S", socket, "-f", self.app.ROOT / "config/tmux.conf",
                        "new-session", "-d", "/bin/sleep 60")
                try:
                    checked("-N", "-S", socket, "list-panes", "-a")
                finally:
                    checked("-N", "-S", socket, "kill-server")
            elif name == "typst":
                (temp / "test.typ").write_text("RenormTerm")
                checked("compile", "--root", temp, temp / "test.typ", temp / "test.pdf")
                if not (temp / "test.pdf").read_bytes().startswith(b"%PDF-"):
                    raise RuntimeError("Typst did not produce a PDF")
            elif name == "pandoc":
                (temp / "test.md").write_text("# RenormTerm\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n")
                output = checked("test.md", "--to", "typst", "--standalone")
                if "RenormTerm" not in output:
                    raise RuntimeError("Pandoc did not produce Typst output")
            elif name == "termpdf":
                write_pdf(temp / "test.pdf")
                checked("extract", temp / "test.pdf", "--out", temp / "layout")
            elif name == "timg":
                image = temp / "test.ppm"
                image.write_bytes(b"P6\n1 1\n255\n\xff\x00\x00")
                output = checked("-pk", "-I", "--frames=1", "--threads=2", "-C", "-g8x4", image)
                if "\x1b_G" not in output:
                    raise RuntimeError("timg did not emit Kitty graphics")
            elif name == "lazygit":
                checked("--use-config-file", self.app.ROOT / "config/lazygit/config.yml", "--print-config-dir")
            elif name == "zellij":
                self.verify_zellij(path, temp, env, checked)

    def verify_zellij(self, path, temp, env, checked):
        for key in tuple(env):
            if key.startswith("ZELLIJ"):
                env.pop(key)
        if host.DARWIN:
            env.update(HOME=str(temp), TMPDIR=str(temp))
        env["ZELLIJ_SOCKET_DIR"] = str(temp / "run")
        (temp / "run").mkdir(mode=0o700)
        plugin = self.app.ROOT / "config/zellij/popup/renorm-popup.wasm"
        url = json.dumps(plugin.as_uri())
        layout = temp / "test.kdl"
        layout.write_text(f'layout {{\n  pane size=1 {{\n    plugin location={url} {{ project_bar "1"; }}\n  }}\n  pane command="/bin/sleep" {{ args "60"; }}\n}}\n')
        config = self.app.ROOT / "config/zellij/config.kdl"
        client = None
        try:
            with (temp / "startup.log").open("w+") as output:
                result = sp.run([path, "--config", config, "--layout", layout, "attach",
                                 "--create-background", "probe"], env=env, cwd=temp,
                                stdin=sp.DEVNULL, stdout=output, stderr=output, timeout=25)
                if result.returncode:
                    output.seek(0)
                    raise RuntimeError("Zellij startup failed: " + output.read().strip())
            if host.DARWIN:
                # The Darwin build starts a default tab with --create-background.
                # Attach a PTY before applying the test layout to exercise the WASM.
                client = Frontend([str(path), "--config", str(config), "attach", "probe"],
                                  dict(env, TERM="xterm-256color"), temp)
                for _ in range(30):
                    client.drain()
                    clients = checked("--session", "probe", "action", "list-clients").strip().splitlines()
                    if len(clients) > 1:
                        break
                    if client.exited():
                        raise RuntimeError(f"Zellij probe client exited: {client.output[-400:]!r}")
                    time.sleep(0.1)
                else:
                    raise RuntimeError("Zellij probe client did not attach")
                checked("--session", "probe", "action", "new-tab", "--layout", layout)
            for _ in range(30):
                if client:
                    client.drain()
                listing = checked("--session", "probe", "action", "list-panes", "--all", "--json")
                try:
                    panes = json.loads(listing)
                except ValueError:
                    panes = []
                if isinstance(panes, list):
                    if host.DARWIN:
                        if any(pane.get("is_plugin")
                               and (pane.get("plugin_url") or "").endswith("/renorm-popup.wasm") for pane in panes):
                            return
                    elif any(pane.get("is_plugin") for pane in panes):
                        return
                time.sleep(0.1)
            raise RuntimeError("Zellij did not load the bundled WASM")
        finally:
            if client:
                client.cleanup()
            probe([path, "kill-session", "probe"], env)
            probe([path, "delete-session", "probe"], env)

    def unpack(self, name, target, archive_path=None):
        item = self.releases[name]
        target.mkdir()
        with (archive_path.open("rb") if archive_path is not None else tempfile.TemporaryFile()) as archive:
            if archive_path is None:
                with urllib.request.urlopen(item["url"], timeout=60) as response:
                    shutil.copyfileobj(response, archive)
            archive.seek(0)
            if file_digest(archive) != item["sha256"]:
                raise RuntimeError(f"Checksum mismatch: {name}")
            archive.seek(0)
            if item.get("gzip"):
                with gzip.GzipFile(fileobj=archive) as source, (target / name).open("wb") as out:
                    shutil.copyfileobj(source, out)
            else:
                with (zipfile.ZipFile(archive) if item.get("zip")
                      else tarfile.open(fileobj=archive)) as source:
                    if strip := item.get("strip"):
                        if item.get("zip"):
                            raise RuntimeError("Release strip is only supported for tar archives")
                        members = []
                        for member in source:
                            parts = Path(member.name).parts
                            if parts[:1] != (strip,):
                                continue
                            member.name = str(Path(*parts[1:])) if len(parts) > 1 else "."
                            if member.name != ".":
                                members.append(member)
                        source.extractall(target, members=members, filter="data")
                    elif tree := item.get("tree"):
                        members = [m for m in source if Path(m.name).parts[:1] == (tree,)]
                        source.extractall(target, members=members, filter="data")
                    else:
                        for member in item["members"]:
                            entry = source.open(member) if item.get("zip") else source.extractfile(member)
                            with entry as file, (target / Path(member).name).open("wb") as out:
                                shutil.copyfileobj(file, out)
        if notice := item.get("notice"):
            shutil.copyfile(self.app.ROOT / "deps" / notice, target / notice)
        path = target / self.release_entry(name)
        path.chmod(0o755)
        _, error = self.check(name, path)
        if error:
            raise RuntimeError(f"Release {name}: {error}")
        self.verify(name, path)
        return path

    def shared_destination(self, name):
        return self.app.HOME / ".local/opt" / name

    def legacy_shared_destination(self, name):
        return self.app.HOME / ".local/opt/renormterm" / name


    def apt_owned(self):
        if host.DARWIN:
            return set()
        if self.owned_packages is None:
            state = package_state() if self.records["apt"] else {}
            self.owned_packages = {name for name, recorded in self.records["apt"].items()
                                   if state.get(name) == recorded and (current := package_identity(name)) is not None
                                   and current == self.records.get("apt_identity", {}).get(name)}
        return self.owned_packages

def write_pdf(path):
    content = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Resources << >> >>"]
    pdf = b"%PDF-1.4\n"
    offsets = []
    for number, obj in enumerate(content, 1):
        offsets.append(len(pdf))
        pdf += f"{number} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(pdf)
    pdf += b"xref\n0 4\n0000000000 65535 f \n"
    pdf += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    pdf += f"trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(pdf)


_signature_cache = {}


def signature(path):
    """Return a content signature which is stable across runtime copies."""
    path = Path(path)
    info = path.lstat()
    target = path.stat()
    key = (str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
           info.st_mode, target.st_dev, target.st_ino, target.st_size,
           target.st_mtime_ns, target.st_mode)
    cached = _signature_cache.get(key)
    if cached is not None:
        return cached
    value = {"digest": file_digest(path), "size": target.st_size,
             "mtime_ns": target.st_mtime_ns,
             "mode": stat.S_IMODE(target.st_mode)}
    if path.is_symlink():
        value["link"] = os.readlink(path)
    if len(_signature_cache) > 512:
        _signature_cache.clear()
    _signature_cache[key] = value
    return value


def signature_matches(path, saved):
    """Compare content signatures, tolerating legacy inode-based records."""
    if isinstance(saved, dict):
        return signature(path) == saved
    if (isinstance(saved, list) and len(saved) == 2
            and all(isinstance(item, list) and len(item) >= 4 for item in saved)):
        try:
            link = Path(path).lstat()
            target = Path(path).stat()
        except OSError:
            return False
        # Legacy: [dev, inode, size, mtime]. Ignore dev/inode, which change
        # on every runtime copy, while still detecting normal edits.
        return ([saved[0][2], saved[0][3]] == [link.st_size, link.st_mtime_ns]
                and [saved[1][2], saved[1][3]] == [target.st_size, target.st_mtime_ns])
    return False


def mason_wrapper_aliases(deps, choices, root, clangd_command=None):
    """Derive Mason executable/version aliases from encoded runtime targets."""
    aliases = {}
    if clangd_command:
        target = Path(clangd_command)
        if target.is_absolute() or (Path(root) / target).is_file():
            aliases["clangd"] = clangd_command
    for name, value in choices.items():
        if name not in deps.mason:
            continue
        info = deps.mason[name]
        aliases[info["executable"]] = value
        version_tool = info.get("version_executable")
        if not version_tool:
            continue
        target = Path(value)
        absolute = target.is_absolute()
        base = target if absolute else Path(root) / target
        sibling = base.parent / version_tool
        if not sibling.is_file():
            continue
        private = (not absolute or target.is_relative_to(Path(root))
                   or target.resolve().is_relative_to(Path(root).resolve()))
        if private and deps.mason_target_error(name, sibling, runtime=root):
            continue
        aliases[version_tool] = (str(sibling) if absolute
                                else str(target.parent / version_tool))
    return aliases


def command_script(name, target):
    shell = (shlex.quote(target) if Path(target).is_absolute()
             else '"${0%/*}/../"' + shlex.quote(target))
    return (f'#!/bin/sh\ntarget={shell}\n'
            f'if [ ! -x "$target" ]; then\n'
            f'    printf "%s\\n" "RenormTerm: selected {name} is unavailable: $target. Run renorm manage doctor." >&2\n'
            f'    exit 127\nfi\nexec "$target" "$@"\n')


def command_target(runtime, name):
    """Return the wrapper's current target path, or None when unreadable."""
    script = Path(runtime) / "commands" / name
    try:
        if script.is_symlink() or not script.is_file():
            return None
        text = script.read_text()
    except (OSError, UnicodeError):
        return None
    match = re.search(r"^target=(.+)$", text, re.MULTILINE)
    if not match:
        return None
    try:
        value = shlex.split(match[1])[0]
    except (ValueError, IndexError):
        return None
    prefix = "${0%/*}/../"
    if value.startswith(prefix):
        value = value[len(prefix):]
    path = Path(value)
    if not path.is_absolute():
        path = Path(runtime) / path
    return path


def command_matches(runtime, name, target):
    script = Path(runtime) / "commands" / name
    try:
        if script.is_symlink() or not script.is_file() or not os.access(script, os.X_OK):
            return False
        text = script.read_text()
    except (OSError, UnicodeError):
        return False
    values = [str(target)]
    path = Path(target)
    try:
        if path.is_relative_to(runtime):
            values.append(str(path.relative_to(runtime)))
    except (OSError, ValueError):
        pass
    return any(text == command_script(name, value) for value in values)


def wrapper_entries(choices, aliases=None):
    """Return the final command wrappers written for a runtime selection."""
    entries = {name: target for name, target in choices.items() if target is not None}
    for alias, target in (aliases or {}).items():
        if alias and target:
            entries[alias] = target
    return entries


def write_selection(stage, choices, policy=None, metadata=None, aliases=None, *, affected=None):
    """Write execution-only runtime bindings; installation intent lives in records."""
    commands = stage / "commands"
    if commands.is_symlink():
        raise RuntimeError(f"Unsafe commands directory: {commands}")
    if affected is not None and commands.is_dir():
        for name in sorted(affected):
            (commands / name).unlink(missing_ok=True)
    else:
        if commands.exists():
            shutil.rmtree(commands)
        commands.mkdir()
        affected = None
    entries = wrapper_entries(choices, aliases)
    for name, target in entries.items():
        if affected is not None and name not in affected:
            continue
        script = commands / name
        script.write_text(command_script(name, target))
        script.chmod(0o755)
    (stage / "dependencies.json").write_text(json.dumps({
        "schema": DEPENDENCY_SCHEMA_VERSION,
        "selected": choices,
    }, indent=2) + "\n")
