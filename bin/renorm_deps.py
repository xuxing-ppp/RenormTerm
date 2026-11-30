"""Discover, verify and record the tools used by a RenormTerm deployment."""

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
import tarfile
import tempfile
import time
import urllib.request
import zipfile

import renorm_platform as host
from renorm_config import Catalog
from renorm_test import Frontend


def probe(argv, env=None, timeout=8, cwd=None):
    return sp.run(argv, env=env, cwd=cwd, stdin=sp.DEVNULL, stdout=sp.PIPE,
                  stderr=sp.STDOUT, text=True, errors="replace", timeout=timeout)


def file_metadata(path):
    info = path.lstat()
    return [info.st_dev, info.st_ino, info.st_mode, info.st_ctime_ns]


def identity(path):
    result = file_metadata(path)
    if path.is_symlink():
        result.append(os.readlink(path))
    elif path.is_file():
        with path.open("rb") as file:
            result.append(hashlib.file_digest(file, "sha256").hexdigest())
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


def installed(state):
    return bool(state and state[0] == "installed")


def apt_plan(action, packages):
    args = ["apt-get", "-s"]
    if action == "install":
        args += ["--no-upgrade", "--no-remove"]
    command = [*args, action, "--", *packages]
    result = probe(command, dict(os.environ, LC_ALL="C"), timeout=60)
    print(result.stdout.rstrip(), flush=True)
    if result.returncode:
        raise RuntimeError("APT simulation failed")
    return [line.split() for line in result.stdout.splitlines() if line.startswith(("Inst ", "Remv ", "Purg "))]


def apt_apply(action, packages):
    flags = ["--no-upgrade", "--no-remove"] if action == "install" else []
    sudo = ["sudo"] if os.geteuid() else []
    if sudo and not os.isatty(0):
        sudo += ["-n"]
    return sp.run([*sudo, "apt-get", "-y", *flags, action, "--", *packages], check=False).returncode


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
            self.brew = {"tmux": "tmux", "utf8proc": "utf8proc",
                         "node": "node", "npm": "node"}
        self.names = sorted((self.packages.keys() | self.requirements.keys()) - ({"timg"} if host.DARWIN else set()))
        self.receipt = app.STATE / "dependencies.json"
        self.records = app.Manager.read_json(self.receipt) or {"apt": {}, "files": {}, "transactions": []}
        self.base_path = self.public_path()
        self.env = dict(os.environ, PATH=os.pathsep.join(map(str, self.base_path)), LC_ALL="C")
        self.owned_packages = None

    def public_path(self):
        paths = dict.fromkeys([*map(Path, os.environ.get("PATH", "").split(os.pathsep)),
                               self.app.ENTRY.parent, Path("/usr/local/bin"), Path("/usr/bin")])
        inherited = os.environ.get("RENORM_DATA")
        private = [self.app.RUNTIME_DATA.resolve()]
        if inherited:
            private.append(Path(inherited).resolve())
        return [p for p in paths if p.is_absolute() and not any(
            p.resolve().is_relative_to(root) for root in private)]

    def saved(self):
        return self.app.Manager.read_json(self.app.RUNTIME_DATA / "dependencies.json") or {}

    def store(self):
        self.app.Manager.write_file(self.receipt, json.dumps(self.records, indent=2) + "\n")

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
        spec = self.requirements.get(name, {})
        env = self.env if env is None else env
        if name == "gh":
            # Even version and help probes can create a telemetry device ID.
            env = dict(env, GH_TELEMETRY="0")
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

    def accepts_version(self, name, version):
        floor = self.requirements.get(name, {}).get("minimum")
        if floor is None:
            return True
        numbers = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", version)
        return bool(numbers and tuple(int(number or 0) for number in numbers.groups())
                    >= tuple(map(int, floor.split("."))))

    def apt_available(self, name, package):
        result = probe(["apt-cache", "policy", package], self.env)
        version = re.search(r"^\s*Candidate:\s*(\S+)", result.stdout, re.MULTILINE)
        return bool(not result.returncode and version and version[1] != "(none)"
                    and self.accepts_version(name, version[1]))

    def candidates(self, name, saved):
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
        try:
            if path.is_symlink():
                return None
            return json.loads(path.read_text())
        except (FileNotFoundError, OSError, ValueError):
            return None

    def mason_version(self, name, path):
        receipt = self.mason_receipt(name)
        source = (receipt or {}).get("source", {})
        identifier = source.get("id") if isinstance(source, dict) else None
        if isinstance(identifier, str) and "@" in identifier:
            return identifier.rsplit("@", 1)[1]
        info = self.mason.get(name, {})
        executable = info.get("version_executable") or info.get("executable")
        if not executable:
            return "unavailable"
        binary = path.parent / executable if path.parent.name == "bin" else Path(executable)
        if not binary.is_absolute():
            binary = next((directory / executable for directory in self.base_path
                           if (directory / executable).is_file()), binary)
        try:
            result = probe([binary, "--version"], self.env)
            if result.stdout.strip():
                return next(iter(result.stdout.splitlines())).strip()
        except (OSError, sp.TimeoutExpired):
            pass
        return "unavailable"

    def mason_state(self, name, full_path=None):
        info = self.mason.get(name)
        if not info:
            raise RuntimeError(f"Unknown Mason tool: {name}")
        executable = info["executable"]
        private = self.app.RUNTIME_DATA / "mason/bin" / executable
        shared = next((path for directory in self.base_path
                       if (path := directory / executable).is_file() and os.access(path, os.X_OK)), None)
        private = private if private.is_file() and os.access(private, os.X_OK) else None
        if full_path:
            if Path(full_path).is_relative_to(self.app.RUNTIME_DATA):
                private = Path(full_path)
            else:
                shared = Path(full_path)
        return {
            "name": name,
            "label": info.get("label", name),
            "executable": executable,
            "private": private,
            "shared": shared,
            "version": self.mason_version(name, private or shared) if (private or shared) else "unavailable",
            "runtime": list(info.get("runtime", [])),
        }

    def masonry(self, names):
        return {name: self.mason_state(name) for name in names if name in self.mason}

    def source(self, name, path, origin):
        if origin == "private":
            return "private"
        system = {"cc", "c++", "make", "git", "curl", "unzip", "gio", "systemctl",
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

    def tool_state(self, name, path, version, error, origin, selected=False):
        state = {
            "name": name,
            "label": self.mason.get(name, {}).get("label", name),
            "path": str(path),
            "version": version,
            "compatible": not error,
            "error": error,
            "source": self.source(name, path, origin),
            "origin": origin,
            "ownership": self.ownership(name, path, origin),
            "selected": selected,
        }
        if path.is_relative_to(self.app.RUNTIME_DATA / "tools"):
            parts = path.relative_to(self.app.RUNTIME_DATA / "tools").parts
            if parts and parts[0] in self.releases:
                state["size"] = path_size(self.app.RUNTIME_DATA / "tools" / parts[0])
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
            if not error:
                states.append(self.tool_state(name, path, version, error, origin))
        return states

    def inventory(self, names):
        result = {}
        for name in names:
            if name in self.mason:
                state = self.mason_state(name)
                entries = []
                for source, path in (("private", state["private"]), ("shared", state["shared"])):
                    if path:
                        entries.append({
                            "name": name, "label": state["label"], "path": str(path),
                            "version": state["version"], "compatible": True, "error": "",
                            "source": source, "origin": "private" if source == "private" else "existing shared",
                            "ownership": "renormterm" if source == "private" else "user",
                            "selected": source == "private" and self.app.RUNTIME_DATA in path.parents,
                        })
                result[name] = {"mason": state, "candidates": entries}
            else:
                result[name] = {"mason": None, "candidates": self.candidate_states(name)}
        return result

    def duplicates(self, names):
        duplicates = []
        for name, entry in self.inventory(names).items():
            sources = {item["source"] for item in entry["candidates"]}
            if {"private", "shared"} <= sources:
                duplicates.append({"name": name, "candidates": entry["candidates"]})
        return duplicates

    def selected_state(self, choices):
        states = {}
        for name, path in (choices or {}).items():
            candidate = Path(path)
            if not candidate.is_absolute():
                candidate = self.app.RUNTIME_DATA / candidate
            try:
                origin = self.origin(name, candidate)
                version, error = self.check(name, candidate)
            except (OSError, ValueError):
                continue
            states[name] = self.tool_state(name, candidate, version, error, origin, selected=True)
        return states

    def scan(self, choices=None, promote=(), full=False, signatures=None, names=None, quiet=False,
             policies=None):
        choices = choices or {}
        signatures = signatures or {}
        policies = policies or {}
        selected, conflicts = {}, set()
        for name in (self.names if names is None else names):
            attempted = set()
            for path in self.candidates(name, choices.get(name)):
                if (host.DARWIN and name == "zellij"
                        and not path.resolve().is_relative_to(self.app.RUNTIME_DATA.resolve())):
                    continue
                private = path.is_relative_to(self.app.RUNTIME_DATA)
                policy = policies.get(name)
                if policy == "shared" and private:
                    continue
                if policy == "private" and name in self.releases and not private:
                    continue
                if not os.access(path, os.X_OK) or not path.is_file() or path in attempted:
                    continue
                attempted.add(path)
                origin = self.origin(name, path)
                version, error = self.check(name, path)
                if not error and full and signatures.get(name) != signature(path):
                    try:
                        self.verify(name, path)
                    except (OSError, RuntimeError, sp.SubprocessError) as failure:
                        error = str(failure)
                if not quiet:
                    print(f"{name}: {path} -> {path.resolve()} | {version} | {origin} | {error or 'compatible'}")
                if error:
                    if origin != "private":
                        conflicts.add(name)
                elif name not in promote or origin != "private":
                    selected[name] = path
                    break
            if name not in selected and not quiet:
                print(f"{name}: no compatible {'shared ' if name in promote else ''}tool")
        for package, library in self.libraries.items():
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
                        "+lua assert(vim.lsp.enable and vim.system and vim.treesitter.language.add)", "+qa")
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
            if hashlib.file_digest(archive, "sha256").hexdigest() != item["sha256"]:
                raise RuntimeError(f"Checksum mismatch: {name}")
            archive.seek(0)
            if item.get("gzip"):
                with gzip.GzipFile(fileobj=archive) as source, (target / name).open("wb") as out:
                    shutil.copyfileobj(source, out)
            else:
                with (zipfile.ZipFile(archive) if item.get("zip")
                      else tarfile.open(fileobj=archive)) as source:
                    if tree := item.get("tree"):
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

    def publish(self, name):
        link = self.app.ENTRY.parent / name
        parent = self.app.HOME / ".local/opt/renormterm"
        destination = parent / name
        if os.path.lexists(link) or os.path.lexists(destination):
            raise RuntimeError(f"Occupied public destination for {name}; use Private or Manual")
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

    def install_apt(self, packages, operations):
        before = package_state()
        expected = {}
        for kind, name, *details in operations:
            if kind != "Inst" or details[0].startswith("[") or installed(before.get(name)):
                raise RuntimeError("APT would modify an existing package; resolve this manually")
            expected[name] = details[0].removeprefix("(")
        transaction = {"result": "pending", "packages": packages, "changes": {
            name: [before.get(name), None] for name in set(expected) | set(packages)}}
        self.records["transactions"].append(transaction)
        self.store()
        result = apt_apply("install", packages)
        after = package_state()
        changed = set(before) ^ set(after) | {name for name in before.keys() & after.keys()
                                               if before[name] != after[name]}
        tracked = changed | set(packages)
        transaction.update(result=result, changes={
            name: [before.get(name), after.get(name)] for name in sorted(tracked)})
        for name, version in expected.items():
            matches = [key for key, state in after.items() if
                       (key == name or key.split(":")[0] == name)
                       and not installed(before.get(key)) and installed(state) and state[1] == version]
            for key in matches:
                self.records["apt"][key] = after[key]
                self.records.setdefault("apt_identity", {})[key] = package_identity(key)
        self.store()
        if result:
            raise RuntimeError("APT failed. Changes were recorded; system packages were left in place")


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


def signature(path):
    return [[item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns]
            for item in (path.lstat(), path.stat())]


def write_selection(stage, choices, policy):
    commands = stage / "commands"
    if commands.exists():
        shutil.rmtree(commands)
    commands.mkdir()
    for name, target in choices.items():
        path = Path(target)
        shell = shlex.quote(target) if path.is_absolute() else '"${0%/*}/../"' + shlex.quote(target)
        script = commands / name
        script.write_text(f'#!/bin/sh\ntarget={shell}\n'
                          f'if [ ! -x "$target" ]; then\n'
                          f'    printf "%s\\n" "RenormTerm: selected {name} is unavailable: $target. Run renorm doctor." >&2\n'
                          f'    exit 127\nfi\nexec "$target" "$@"\n')
        script.chmod(0o755)
    (stage / "dependencies.json").write_text(json.dumps(policy, indent=2) + "\n")


def shared_cleanup(deps, names, dry, confirmed, pick, verify=lambda: None):
    files = deps.records["files"]
    packages = deps.apt_owned()
    all_names = set(files) | deps.records["apt"].keys() | deps.records.get("brew", {}).keys()
    eligible = set(packages)
    for name, bundle in files.items():
        try:
            directory = Path(bundle["directory"])
            recorded = bundle["files"]
            if directory.is_symlink() or set(map(str, path_list(directory))) != set(recorded) - {
                    str(deps.app.ENTRY.parent / name)}:
                continue
            if all(identity(Path(path)) == info for path, info in recorded.items()):
                eligible.add(name)
        except OSError:
            continue
    print("Retained by default: existing shared software and " +
          (", ".join(sorted(all_names)) or "no recorded shared additions"))
    if eligible:
        print("Optional shared cleanup (--remove-shared NAME): " + ", ".join(sorted(eligible)))
    if all_names - eligible:
        print("Shared additions with changed or unverified identity: " + ", ".join(sorted(all_names - eligible)))
    if not dry and not names and eligible and os.isatty(0):
        answer = pick("Also remove shared dependencies?", [("keep", "Keep all"), ("select", "Select by name")], "keep")
        if answer == "select":
            names = input("Shared names to remove (space-separated): ").split()
    if not set(names) <= eligible:
        raise RuntimeError("Shared removal is unavailable for: " + ", ".join(sorted(set(names) - eligible)))
    apt = sorted(set(names) & packages)

    def check_apt():
        for package in apt:
            result = probe(["apt-cache", "rdepends", "--installed", package], deps.env)
            if result.returncode:
                raise RuntimeError(f"Could not inspect reverse dependencies for {package}")
            print(result.stdout.rstrip())
        actions = apt_plan("remove", apt)
        removed = {row[1] for row in actions if row[0] in ("Remv", "Purg")}
        if removed != set(apt) or any(row[0] == "Inst" for row in actions):
            raise RuntimeError("APT would change packages outside the selected removal")
        deps.owned_packages = None
        if not set(apt) <= deps.apt_owned():
            raise RuntimeError("APT ownership changed; review the removal again")

    if apt:
        check_apt()
    bundles = sorted(set(names) & files.keys())
    for name in bundles:
        for path in files[name]["files"]:
            print(f"Remove shared file {path}")
    if dry or not names:
        return
    if not confirmed:
        if not os.isatty(0):
            raise RuntimeError("Use --confirm-remove-shared to approve optional shared removal")
        if pick("Apply the shared removal shown above?", [("keep", "Keep shared dependencies"),
                                                           ("remove", "Remove selected")], "keep") != "remove":
            return
    verify()
    if apt:
        check_apt()
        if apt_apply("remove", apt):
            raise RuntimeError("APT removal failed; rerun doctor to inspect the current package state")
    for name in bundles:
        bundle = files[name]
        directory = Path(bundle["directory"])
        link = deps.app.ENTRY.parent / name
        try:
            unchanged = not directory.is_symlink() and set(map(str, path_list(directory))) == (
                set(bundle["files"]) - {str(link)}) and all(
                    identity(Path(path)) == info for path, info in bundle["files"].items())
        except OSError:
            unchanged = False
        if unchanged:
            link.unlink()
            shutil.rmtree(directory)
        else:
            print(f"Keeping {name}: shared files changed after confirmation")
