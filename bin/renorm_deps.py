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

CLANGD_MINIMUM_MAJOR = 21
DEPENDENCY_SCHEMA_VERSION = 3


def require_current_schema(app):
    import renorm_config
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
    path = app.RUNTIME_DATA / "dependencies.json"
    try:
        data = json.loads(path.read_text())
    except OSError:
        return
    except ValueError as error:
        raise RuntimeError(
            "Dependency metadata is unreadable; preserve it and perform a clean "
            "reinstall of RenormTerm") from error
    if (not isinstance(data, dict)
            or data.get("schema") != DEPENDENCY_SCHEMA_VERSION
            or set(data) != {"schema", "selected", "verified", "releases"}):
        raise RuntimeError(
            "This installation uses historical dependency metadata. Clean reinstall "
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
            self.packages = {name: None for name in self.packages
                             if name not in ("gio", "systemctl", "systemd-run", "timg")}
            self.libraries = {"utf8proc": host.utf8proc()}
            self.brew = {
                "tmux": "tmux", "utf8proc": "utf8proc", "node": "node", "npm": "node",
                "fzf": "fzf", "rg": "ripgrep", "fd": "fd", "zoxide": "zoxide",
                "gh": "gh", "lazygit": "lazygit", "nvim": "neovim",
                "pandoc": "pandoc", "typst": "typst", "tree-sitter": "tree-sitter",
                "zellij": "zellij",
            }
        self.names = sorted((self.packages.keys() | self.requirements.keys()) - ({"timg"} if host.DARWIN else set()))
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
        path = self.app.RUNTIME_DATA / "dependencies.json"
        return self._observe(("selection", path), self.app.Manager.read_json, path) or {}

    def store(self):
        self.app.Manager.write_file(self.receipt, json.dumps(self.records, indent=2) + "\n")

    def snapshot_records(self):
        return json.loads(json.dumps(self.records))

    def restore_records(self, records):
        self.records = json.loads(json.dumps(records))
        self.owned_packages = None
        self.store()

    def mason_selection(self):
        """Return the active private Mason selection, or None for legacy runtimes."""
        selected = self.app.RUNTIME_DATA / "mason-selected.txt"
        try:
            if selected.is_symlink() or not selected.is_file():
                return None
            return [line for line in selected.read_text().splitlines() if line]
        except OSError:
            return None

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
        """Packages whose ownership cannot be established are retained by default."""
        result = []
        entries = self._observe("mason package directories", self._mason_package_dirs)
        for package in entries:
            receipt = package / "mason-receipt.json"
            if package.is_symlink() or not package.is_dir() or receipt.is_symlink() or not receipt.is_file():
                result.append(package.name)
                continue
            if not isinstance(self.mason_receipt(package.name), dict):
                result.append(package.name)
        return result

    def mason_record(self, name):
        return (self.records.get("mason") or {}).get(name)

    def mason_owned(self, name, packages=None):
        """Only a receipt recorded by RenormTerm proves ownership."""
        current = (packages if packages is not None else self.mason_receipts()).get(name)
        record = self.mason_record(name)
        return bool(current and record and record.get("source") == current.get("source")
                    and record.get("receipt_sha256") == current.get("receipt_sha256"))

    def sync_mason_records(self, selected, before=None, *, removed=None, packages=None, persist=True):
        """Track packages RenormTerm installed.

        A package that already existed with an unchanged receipt and has no
        ownership record is treated as a manual installation and is not claimed.
        """
        packages = self.mason_receipts() if packages is None else packages
        records = self.records.setdefault("mason", {})
        changed = False
        for name in (list(records) if removed is None else sorted(records.keys() & removed)):
            if name not in packages:
                del records[name]
                changed = True
        for name in selected:
            package = packages.get(name)
            if package is None:
                continue
            wanted = {key: package[key] for key in ("source", "version", "receipt_sha256")}
            prior = (before or {}).get(name)
            if name not in records and prior and all(prior[key] == value for key, value in wanted.items()):
                continue
            if records.get(name) != wanted:
                records[name] = wanted
                changed = True
        if changed and persist:
            self.store()
        return changed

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
        """True when a path or its real target belongs to the private runtime."""
        try:
            return (Path(path).is_relative_to(self.app.RUNTIME_DATA)
                    or Path(path).resolve().is_relative_to(self.app.RUNTIME_DATA.resolve()))
        except (OSError, RuntimeError):
            return False

    def private_candidates(self, name):
        """Yield the installation paths declared by the private manifests."""
        if name in self.releases:
            yield self.app.RUNTIME_DATA / "tools" / name / self.release_entry(name)
        if name in self.mason:
            yield self.app.RUNTIME_DATA / "mason/bin" / self.mason[name]["executable"]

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

    def resolve(self, name, config=None, *, policy=None, recheck=False,
                allow_fallback=True, probe=True, exclude=None):
        """Return the authoritative provider decision for one installation.

        Preference is Private or Shared.  A Shared preference uses the first
        Shared candidate when it is compatible and otherwise falls back to a
        verified Private installation.  A Private preference never falls back
        to Shared.  This method is the single provider decision used by
        startup, planning, validation and Manager consumers.
        """
        import renorm_validation

        preference = policy or self.configured_policy(config, name)
        if preference not in ("private", "shared"):
            raise RuntimeError(f"Unknown dependency policy for {name}: {preference}")
        mason = name in self.mason
        if mason:
            executable = self.mason[name]["executable"]
            private = self.app.RUNTIME_DATA / "mason/bin" / executable
            private_paths = [private] if _executable(private) else []
            shared_paths = self.mason_external_paths(name)[:1] if preference == "shared" else []
            shared_hint = "no Shared installation is installed"
        else:
            private_paths = [path for path in self.private_candidates(name)
                             if _executable(path)]
            shared_paths = list(self.shared_candidates(name))
            shared_hint = "no Shared installation is installed"
        if exclude is not None:
            private_paths = [path for path in private_paths if not exclude(name, path)]
            shared_paths = [path for path in shared_paths if not exclude(name, path)]

        candidates = []

        def evaluate(source, paths, validate=None):
            for path in paths:
                if probe:
                    result = renorm_validation.probe_candidate(
                        self, name, Path(path), recheck=recheck)
                else:
                    result = renorm_validation.cached_candidate(self, name, Path(path))
                    if result is None:
                        result = {"ok": False, "version": "unavailable",
                                  "error": "behavioral validation has not run",
                                  "cached": False, "unverified": True}
                if validate is not None:
                    error = validate(path)
                    if error:
                        result = {"ok": False,
                                  "version": result.get("version", "unavailable"),
                                  "error": error, "cached": False,
                                  "invalid_private": True, "unverified": False}
                candidates.append({"source": source, "path": Path(path), **result})
                return Path(path), result
            return None, None

        def usable(value):
            return bool(value and value.get("ok") and not value.get("unverified"))

        shared_path = shared_result = None
        private_path = private_result = None
        if preference == "shared":
            shared_path, shared_result = evaluate("shared", shared_paths[:1])
        private_check = None
        if mason:
            private_check = lambda path: renorm_validation._mason_receipt_error(self, name)
        if preference == "private" or (allow_fallback and not usable(shared_result)):
            private_path, private_result = evaluate(
                "private", private_paths[:1], validate=private_check)

        target = result = chosen_source = None
        reason = error = ""
        fallback = False

        if preference == "private":
            result = private_result
            if usable(private_result):
                target, chosen_source = private_path, "private"
            if target is None:
                if self.policy_supported(name, "private"):
                    error = ("Private installation is unavailable or unverified; "
                             "install or repair it in Manager")
                else:
                    error = "no supported Private backend; install or repair it externally"
                if private_result and private_result.get("error"):
                    error = private_result["error"]
        elif usable(shared_result):
            target, result, chosen_source = shared_path, shared_result, "shared"
        elif usable(private_result):
            target, result, chosen_source = private_path, private_result, "private"
            fallback = True
            detail = ((shared_result or {}).get("error") or shared_hint)
            reason = (f"Shared {name} is unavailable; using verified Private"
                      + (f" ({detail})" if detail else ""))
        else:
            result = shared_result or private_result
            detail = ((shared_result or {}).get("error") or shared_hint)
            error = (f"Shared {name} is unavailable ({detail}) and no verified "
                     "Private fallback is installed; install or repair it in Manager")

        if target is not None:
            status = "compatible"
        elif result and result.get("invalid_private"):
            status = "invalid-private"
        elif result and result.get("unverified"):
            status = "not-checked"
        elif result:
            status = "incompatible"
        else:
            status = "missing"
        return {
            "name": name,
            "preference": preference,
            "effective": chosen_source,
            "target": target,
            "result": result,
            "reason": reason,
            "error": error,
            "fallback": fallback,
            "status": status,
            "installable": bool(preference == "private"
                                and self.policy_supported(name, "private")),
            "shared_conflict": bool(shared_result and not shared_result.get("ok")),
            "candidates": candidates,
        }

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

    def ensure_command(self, name, target=None, config=None):
        """Repair a wrapper, refusing to change an unknown implicit target."""
        commands = self.app.RUNTIME_DATA / "commands"
        if commands.is_symlink():
            raise RuntimeError(f"Unsafe commands directory: {commands}")
        commands.mkdir(parents=True, exist_ok=True)
        path = commands / name
        if path.is_symlink():
            raise RuntimeError(f"Unsafe command wrapper: {path}")
        explicit = target is not None
        if target is None:
            target = self.previous_target(name)
            if target is None:
                decision = self.resolve(name, config, probe=False)
                target = decision["target"]
            if target is None:
                policy = self.configured_policy(config, name) if config is not None else self.default_policy(name)
                paths = (self.private_candidates(name) if policy == "private"
                         else self.shared_candidates(name))
                target = next((item for item in paths if _executable(item)), None)
            if target is None:
                raise RuntimeError(f"{name} has no established execution target; "
                                   "run renorm manage install")
        target = Path(target)
        if not target.is_file() or not os.access(target, os.X_OK):
            raise RuntimeError(f"{name} is unavailable; run renorm manage install to repair")
        previous = self.previous_target(name)
        if previous is not None:
            try:
                same = previous.resolve() == target.resolve()
            except OSError:
                same = False
            if not same:
                raise RuntimeError(
                    f"{name} execution target changed; run renorm manage install or switch policy")
        elif not explicit:
            raise RuntimeError(f"{name} has no established execution target; run renorm manage install")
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

    def ensure_commands(self, choices, aliases=None):
        """Repair stale wrappers for an already selected runtime."""
        entries = {name: target for name, target in choices.items() if target is not None}
        for alias, target in (aliases or {}).items():
            if alias and target:
                entries[alias] = target
        for name, target in entries.items():
            path = Path(target)
            if not path.is_absolute():
                path = self.app.RUNTIME_DATA / path
            self.ensure_command(name, path)

    def policy_capabilities(self, name):
        """Return the ownership choices that are actually possible.

        Private means a RenormTerm-owned release or Mason package. Shared means
        an existing user installation. No Shared installation or provisioning
        backend exists.
        """
        mason = name in self.mason
        release = name in self.releases
        private_existing = False
        shared_existing = False
        if mason:
            try:
                state = self.mason_state(name)
            except (OSError, RuntimeError, sp.SubprocessError):
                state = {"private": None, "shared": None}
            private_existing = bool(state.get("private"))
            shared_existing = bool(state.get("shared"))
        else:
            for path in self.private_candidates(name):
                try:
                    if path.is_file() and os.access(path, os.X_OK) and not self.check(name, path)[1]:
                        private_existing = True
                        break
                except (OSError, RuntimeError, sp.SubprocessError):
                    continue
            for path in self.shared_candidates(name):
                try:
                    if not self.check(name, path)[1]:
                        shared_existing = True
                        break
                except (OSError, RuntimeError, sp.SubprocessError):
                    continue
        private = self.policy_supported(name, "private")
        shared = self.policy_supported(name, "shared")
        return {
            "shared": shared,
            "private": private,
            "shared_backend": False,
            "private_backend": bool(release or mason),
            "shared_existing": shared_existing,
            "private_existing": private_existing,
            "release": release,
            "brew": False,
            "apt": False,
            "mason": mason,
            "brew_available": False,
            "apt_available": False,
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

    def shared_available(self, name, verify=False):
        """Return whether the preferred Shared provider is usable."""
        decision = self.resolve(name, policy="shared", allow_fallback=False,
                                probe=True, recheck=verify)
        if decision["effective"] == "shared":
            return True, ""
        result = decision["candidates"][0] if decision["candidates"] else {}
        return False, result.get("error") or "no compatible Shared installation is installed"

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

    def applied_source(self, name):
        """Return the source of the applied execution target, when recorded."""
        value = (self.saved().get("selected") or {}).get(name)
        if not isinstance(value, str):
            return None
        return "private" if self._private_selection(name, value) else "shared"

    def policy_resolution(self, config, name, capabilities=None):
        """Describe the configured preference and the applied effective provider."""
        configured = self.configured_policy(config, name)
        explicit = name in (((config.get("dependencies", {}) or {}).get("overrides", {}) or {}))
        if capabilities is None:
            capabilities = self.policy_capabilities(name)
        applied = self.applied_source(name)
        fallback = configured == "shared" and applied == "private"
        return {
            "name": name,
            "configured": configured,
            "effective": "private" if fallback else configured,
            "fallback": fallback,
            "explicit": explicit,
            "supported": bool(capabilities.get(configured)),
            "exception": (f"Shared {name} is unavailable; using verified Private"
                          if fallback else None),
            "options": [value for value in ("private", "shared") if capabilities.get(value)],
            "capabilities": capabilities,
        }

    def effective_policy(self, config, name):
        """Return only the effective provider for compatibility with existing callers."""
        return self.policy_resolution(config, name)["effective"]

    def mason_provider(self, name, policy):
        """Resolve one Mason tool through the same preference/fallback rules."""
        decision = self.resolve(name, policy=policy)
        provider = decision["effective"] or "unavailable"
        install = False
        if policy == "private" and decision["target"] is None and self.policy_supported(name, "private"):
            provider, install = "mason", True
        chosen = decision.get("result") or {}
        private = decision["target"] if decision["effective"] == "private" else None
        shared = decision["target"] if decision["effective"] == "shared" else None
        return {
            "name": name,
            "policy": policy,
            "provider": provider,
            "private": str(private) if private else None,
            "shared": str(shared) if shared else None,
            "install": install,
            "version": chosen.get("version"),
            "label": self.mason.get(name, {}).get("label", name),
            "reason": decision["reason"] or (decision["error"] if provider == "unavailable"
                                             else ""),
        }

    def private_tools(self, with_size=False):
        """Return release tools stored in the active private runtime."""
        tools = self._observe("private tools", self._private_tools)
        if with_size:
            return {name: dict(item, size=self.observed_size(Path(item["directory"])))
                    for name, item in tools.items()}
        return tools

    def _private_tools(self):
        result = {}
        root = self.app.RUNTIME_DATA / "tools"
        try:
            entries = sorted(root.iterdir())
        except OSError:
            return result
        for directory in entries:
            if directory.is_symlink() or not directory.is_dir() or directory.name not in self.releases:
                continue
            entry = directory / self.release_entry(directory.name)
            item = {
                "name": directory.name,
                "directory": str(directory),
                "path": str(entry if entry.exists() else directory),
            }
            result[directory.name] = item
        return result

    def private_release_names(self, selected):
        return {name for name, value in (selected or {}).items()
                if name in self.releases and self._private_selection(name, value)}

    def _private_selection(self, name, value):
        path = Path(value)
        return not path.is_absolute() or path.is_relative_to(self.app.RUNTIME_DATA)

    def release_refresh_names(self, selected):
        """Installed private release tools whose pin or content changed."""
        saved = self.saved()
        pins = saved.get("releases", {}) or {}
        verified = saved.get("verified", {}) or {}
        legacy = self.records.get("private_files", {}) or {}
        refresh = set()
        for name in self.private_release_names(selected):
            value = Path(selected[name])
            path = value if value.is_absolute() else self.app.RUNTIME_DATA / value
            if not path.is_file():
                continue
            release = self.releases[name]
            old = legacy.get(name, {}) if isinstance(legacy.get(name), dict) else {}
            if name in pins:
                if pins[name] != release["sha256"]:
                    refresh.add(name)
                    continue
            elif old.get("archive_sha256") != release["sha256"]:
                refresh.add(name)
                continue
            if name in verified and not signature_matches(path, verified[name]):
                refresh.add(name)
        return refresh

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
            if resolved.is_relative_to(self.app.RUNTIME_DATA.resolve()):
                return "private"
            return self.origin(name, resolved)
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

    def candidates(self, name, saved):
        if self._observation is None:
            return self._candidate_paths(name, saved)
        key = ("candidates", name, saved, tuple(self.base_path), self.app.RUNTIME_DATA)
        return iter(self._observe(key, lambda: tuple(self._candidate_paths(name, saved))))

    def _candidate_paths(self, name, saved):
        aliases = (name, *self.requirements.get(name, {}).get("aliases", []))
        if saved:
            path = Path(saved)
            if not path.is_absolute():
                path = self.app.RUNTIME_DATA / path
            yield path
        for directory in [*self.base_path, self.app.RUNTIME_DATA / "bin"]:
            for alias in aliases:
                yield directory / alias
        yield self.app.RUNTIME_DATA / "tools" / name / self.release_entry(name)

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

    def _mason_binary(self, name, path):
        info = self.mason.get(name, {})
        executable = info.get("version_executable")
        if executable:
            binary = Path(path).parent / executable
            if binary.is_file() and os.access(binary, os.X_OK):
                return binary
        return Path(path)

    def _mason_probe(self, name, path, env=None):
        """Return a version and whether the executable starts successfully."""
        binary = self._mason_binary(name, path)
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
                if ((major := path.name.removeprefix("clangd-")).isdigit()
                        and int(major) >= CLANGD_MINIMUM_MAJOR):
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
            if result.returncode or not match or int(match[1]) < CLANGD_MINIMUM_MAJOR:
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

    def mason_version(self, name, path, private=None):
        path = Path(path)
        if private is None:
            private = path.resolve().is_relative_to(self.app.RUNTIME_DATA.resolve())
        if private:
            receipt = self.mason_receipt(name)
            source = (receipt or {}).get("source", {})
            identifier = source.get("id") if isinstance(source, dict) else None
            if isinstance(identifier, str) and "@" in identifier:
                return identifier.rsplit("@", 1)[1]
        import renorm_validation
        return renorm_validation.probe_candidate(self, name, path).get(
            "version", "unavailable")

    def mason_state(self, name, full_path=None):
        return self._observe_probe("mason state", (name, tuple(self.base_path)),
                                   full_path or "", self.env, self._mason_state, name, full_path)

    def _mason_state(self, name, full_path):
        info = self.mason.get(name)
        if not info:
            raise RuntimeError(f"Unknown Mason tool: {name}")
        executable = info["executable"]
        private = self.app.RUNTIME_DATA / "mason/bin" / executable
        private = private if private.is_file() and os.access(private, os.X_OK) else None
        shared = None
        runtime = self.app.RUNTIME_DATA.resolve()
        paths = (directory / executable for directory in self.base_path)
        if name == "clangd":
            paths = self._clangd_paths(paths)
        if full_path:
            explicit = Path(full_path)
            if not explicit.is_absolute():
                explicit = self.app.RUNTIME_DATA / explicit
            try:
                resolved = explicit.resolve()
                if explicit.is_relative_to(self.app.RUNTIME_DATA) or resolved.is_relative_to(runtime):
                    private = (explicit if resolved.is_relative_to(runtime)
                               and explicit.is_file() and os.access(explicit, os.X_OK) else None)
                    paths = ()
                else:
                    paths = (explicit,)
            except (OSError, RuntimeError):
                private, paths = None, ()
        shared, version, compatible = self._first_external_mason(name, paths)
        package_dir = self.app.RUNTIME_DATA / "mason/packages" / name
        return {
            "name": name,
            "label": info.get("label", name),
            "executable": executable,
            "private": private,
            "shared": shared if compatible else None,
            "external": str(shared) if shared else None,
            "external_version": version,
            "external_compatible": compatible,
            "package": package_dir.is_dir() and not package_dir.is_symlink(),
            "version": self.mason_version(name, private, private=True) if private else version,
            "shared_version": version,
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

    def mason_external_candidates(self, name):
        def read():
            import renorm_validation
            rows = []
            for path in self.mason_external_paths(name):
                result = renorm_validation.probe_candidate(self, name, path)
                rows.append({
                    "path": path,
                    "version": result.get("version", "unavailable"),
                    "ready": bool(result.get("ok")),
                    "error": result.get("error") or "",
                    "unverified": bool(result.get("unverified")),
                })
            return rows
        return self._observe(("Mason external candidates", name), read)

    def _first_external_mason(self, name, paths):
        """Return the first eligible external installation through the cache."""
        import renorm_validation
        for path in self._external_mason_paths(name, paths):
            result = renorm_validation.probe_candidate(self, name, path)
            return path, result.get("version", "unavailable"), bool(result.get("ok"))
        return None, "unavailable", False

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

    def tool_state(self, name, path, version, error, origin, selected=False):
        state = {
            "name": name,
            "label": self.mason.get(name, {}).get("label", name),
            "path": str(path),
            "version": version,
            "compatible": not error,
            "error": error,
            "source": self.source(name, path, origin),
            "backend": self.backend(name, path, origin),
            "origin": origin,
            "ownership": self.ownership(name, path, origin),
            "selected": selected,
        }
        if path.is_relative_to(self.app.RUNTIME_DATA / "tools"):
            parts = path.relative_to(self.app.RUNTIME_DATA / "tools").parts
            if parts and parts[0] in self.releases:
                state["size"] = self.observed_size(self.app.RUNTIME_DATA / "tools" / parts[0])
        return state

    def candidate_states(self, name, saved=None):
        states, seen = [], set()
        for path in self.candidates(name, saved):
            try:
                if path in seen or not path.is_file() or not os.access(path, os.X_OK):
                    continue
                seen.add(path)
                origin = self.origin(name, path)
                version, error = self.check(name, path)
            except (OSError, ValueError):
                continue
            states.append(self.tool_state(name, path, version, error, origin))
        return states

    def inventory(self, names):
        result = {}
        for name in names:
            if name in self.mason:
                state = self.mason_state(name)
                entries = []
                if state["private"]:
                    entries.append({
                        "name": name, "label": state["label"], "path": str(state["private"]),
                        "version": state["version"], "compatible": True, "error": "",
                        "source": "private", "backend": "Mason", "origin": "private",
                        "ownership": "renormterm",
                        "selected": self.app.RUNTIME_DATA in state["private"].parents,
                    })
                for candidate in self.mason_external_candidates(name):
                    entries.append({
                        "name": name, "label": state["label"],
                        "path": str(candidate["path"]),
                        "version": candidate["version"],
                        "compatible": bool(candidate["ready"]),
                        "error": candidate["error"],
                        "source": "shared", "backend": "External",
                        "origin": "existing shared", "ownership": "user",
                        "selected": False,
                        "unverified": bool(candidate["unverified"]),
                    })
                result[name] = {"mason": state, "candidates": entries}
            else:
                result[name] = {"mason": None, "candidates": self.candidate_states(name)}
        return result

    def selected_state(self, choices):
        if self._observation is not None:
            key = ("selected states", tuple((choices or {}).items()),
                   tuple(sorted(self.env.items())), os.getcwd())
            return self._observe(key, self._selected_state, choices)
        return self._selected_state(choices)

    def _selected_state(self, choices):
        states = {}
        for name, path in (choices or {}).items():
            if path is None:
                continue
            candidate = Path(path)
            external = candidate.is_absolute() and not candidate.is_relative_to(self.app.RUNTIME_DATA)
            if not candidate.is_absolute():
                candidate = self.app.RUNTIME_DATA / candidate
            try:
                origin = self.origin(name, candidate)
                if name == "clangd" and external:
                    import renorm_validation
                    result = renorm_validation.probe_candidate(self, name, candidate)
                    version = result.get("version", "unavailable")
                    error = ("" if result.get("ok") else
                             result.get("error") or "selected external clangd is missing or incompatible")
                else:
                    version, error = self.check(name, candidate)
            except (OSError, ValueError):
                continue
            states[name] = self.tool_state(name, candidate, version, error, origin, selected=True)
        return states

    def scan(self, names=None, full=False, quiet=False, policies=None,
             libraries=None, exclude=None):
        """Resolve the configured provider for each tool via :meth:`resolve`."""
        policies = policies or {}
        selected, conflicts = {}, set()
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
            elif decision["shared_conflict"]:
                conflicts.add(name)
            if decision["target"] is None and not quiet:
                print(f"{name}: no compatible {'shared ' if policy == 'shared' else ''}tool")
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
        return selected, conflicts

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
            elif name == "fzf":
                checked("--bash")
            elif name == "zoxide":
                checked("init", "bash")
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

    def publish(self, name):
        """Legacy-owned Shared bundle fixture; no production caller.

        Retained for ownership and recovery tests until the one-time legacy
        migration has completed.
        """
        link = self.app.ENTRY.parent / name
        destination = self.shared_destination(name)
        parent = destination.parent
        if os.path.lexists(link) or os.path.lexists(destination):
            raise RuntimeError(f"Occupied public destination for {name}; use Private or Manual")
        if parent.is_symlink():
            raise RuntimeError(f"Unsafe shared installation directory: {parent}")
        parent.mkdir(parents=True, exist_ok=True)
        link.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".download-", dir=parent) as temp:
            folder = Path(temp) / name
            path = self.unpack(name, folder)
            entry = destination / path.relative_to(folder)
            destination.mkdir()
            try:
                for child in folder.iterdir():
                    child.rename(destination / child.name)
                link.symlink_to(entry)
            except OSError:
                shutil.rmtree(destination)
                raise
        files = [link, *path_list(destination)]
        self.records["files"][name] = {"directory": str(destination),
                                       "sha256": self.releases[name]["sha256"],
                                       "files": {str(path): identity(path) for path in files}}
        self.store()
        return link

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
        if sibling.is_file():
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


def write_selection(stage, choices, policy, metadata=None, aliases=None, *, affected=None):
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
    entries = {name: target for name, target in choices.items() if target is not None}
    for alias, target in (aliases or {}).items():
        if alias and target:
            entries[alias] = target
    for name, target in entries.items():
        if affected is not None and name not in affected:
            continue
        script = commands / name
        script.write_text(command_script(name, target))
        script.chmod(0o755)
    payload = dict(policy)
    if metadata:
        payload.update(metadata)
    (stage / "dependencies.json").write_text(json.dumps(payload, indent=2) + "\n")
