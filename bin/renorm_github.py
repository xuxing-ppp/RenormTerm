"""GitHub operations behind Lazygit's native command menu."""

import base64
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import subprocess as sp
import sys
import tempfile
from urllib.parse import urlsplit


HOST = "github.com"
GIT = os.environ.get("RENORM_GIT", "git")
GH = os.environ.get("RENORM_GH", "gh")


def ssh_session():
    return bool(os.environ.get("SSH_CONNECTION"))


def command(argv, *, interactive=False, env=None, timeout=30):
    return sp.run(argv, text=True, errors="replace", env=env, timeout=timeout,
                  stdin=None if interactive else sp.DEVNULL,
                  capture_output=not interactive)


def checked(result, description):
    if result.returncode:
        raise RuntimeError(description)
    return result.stdout.strip()


def git(*args):
    return checked(command([GIT, *args]), f"Git could not {args[0]}")


def gh_env():
    env = os.environ.copy()
    env.pop("GH_DEBUG", None)
    return env


def gh(*args):
    return command([GH, *args], env=gh_env())


def lookup(endpoint):
    result = gh("api", "--hostname", HOST, "--include", endpoint)
    header, _, body = result.stdout.partition("\n\n")
    status = re.match(r"HTTP/\S+ (\d{3})", header)
    if status and status[1] == "404":
        return None
    if result.returncode or not status or status[1] != "200":
        raise RuntimeError("Could not verify GitHub authentication or repository state. Check Authentication Status and retry.")
    return json.loads(body)


def current(name, visibility, protocol):
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", name) or name in (".", ".."):
        raise RuntimeError("Enter a GitHub repository name using letters, digits, dots, hyphens or underscores.")
    if visibility not in ("private", "public"):
        raise RuntimeError("Choose Private or Public.")
    if protocol not in ("ssh", "https"):
        raise RuntimeError("Choose SSH or HTTPS as the publishing transport.")
    root = git("rev-parse", "--show-toplevel")
    branch = checked(command([GIT, "symbolic-ref", "--quiet", "--short", "HEAD"]),
                     "Switch to a local branch before publishing.")
    commit = checked(command([GIT, "rev-parse", "--verify", "HEAD^{commit}"]),
                     "Create the first commit in Lazygit before publishing.")
    account = lookup("user")["login"]
    return dict(root=root, name=name, visibility=visibility, branch=branch, commit=commit,
                account=account, protocol=protocol)


def repository(spec):
    return f"{spec['account']}/{spec['name']}"


def journal_path():
    return Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")) / "renorm-publish.json"


def read_journal(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def write_journal(path, record):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            json.dump(record, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
            staged.replace(path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            staged.unlink(missing_ok=True)


def target_key(spec):
    return {key: spec[key] for key in ("account", "name", "visibility", "branch", "protocol")}


def check_repository(spec, remote):
    if (remote["full_name"].casefold() != repository(spec).casefold()
            or remote["visibility"] != spec["visibility"]):
        raise RuntimeError("GitHub returned a different repository or visibility.")


def require_empty(spec):
    result = gh("repo", "view", f"{HOST}/{repository(spec)}", "--json", "isEmpty", "--jq", ".isEmpty")
    if checked(result, "Could not verify that the recovery repository is empty.") != "true":
        raise RuntimeError("The existing repository has Git refs. Review it on GitHub before connecting it.")


def remote_url(spec):
    repo = repository(spec)
    return f"git@{HOST}:{repo}.git" if spec["protocol"] == "ssh" else f"https://{HOST}/{repo}.git"


def github_path(path):
    parts = [part for part in path.strip("/").split("/") if part]
    if len(parts) != 2:
        return None
    owner, repo = parts
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    if any(re.fullmatch(r"\.+", part) for part in (owner, repo)):
        return None
    if not (re.fullmatch(r"[A-Za-z0-9._-]+", owner) and re.fullmatch(r"[A-Za-z0-9._-]+", repo)):
        return None
    return owner, repo


def github_target(url):
    try:
        url = url.strip()
        if "://" in url:
            parsed = urlsplit(url)
            if parsed.scheme.lower() not in ("https", "ssh"):
                return None
            if (parsed.hostname or "").lower() not in (HOST, "ssh." + HOST):
                return None
            return github_path(parsed.path)
        scp = re.fullmatch(r"(?:[^@/\s]+@)?([^:/\s]+):(.+)", url)
        if not scp or scp[1].lower() not in (HOST, "ssh." + HOST):
            return None
        return github_path(scp[2])
    except ValueError:
        return None


def open_url():
    origin = {}
    targets = {}

    def key(target):
        return target[0].casefold(), target[1].casefold()

    for name in git("remote").splitlines():
        result = command([GIT, "remote", "get-url", "--all", name])
        if result.returncode:
            continue
        for url in result.stdout.splitlines():
            target = github_target(url)
            if target:
                targets.setdefault(key(target), target)
                if name == "origin":
                    origin.setdefault(key(target), target)
    if len(origin) == 1:
        owner, repo = next(iter(origin.values()))
    elif len(origin) > 1 or len(targets) > 1:
        raise RuntimeError("More than one GitHub remote is configured. Set the GitHub origin to open.")
    elif targets:
        owner, repo = next(iter(targets.values()))
    else:
        raise RuntimeError("No GitHub remote is configured. Add a GitHub origin or publish the repository first.")
    print(f"https://{HOST}/{owner}/{repo}")


def protocols():
    record = read_journal(journal_path())
    if record:
        protocol = record["target"]["protocol"]
        print(f"{protocol}\t{protocol.upper()}")
        return
    preferred = gh("config", "get", "git_protocol", "--host", HOST).stdout.strip()
    for protocol in (["ssh", "https"] if preferred == "ssh" else ["https", "ssh"]):
        print(f"{protocol}\t{protocol.upper()}")


def check_remotes(spec, allow_origin):
    remotes = git("remote").splitlines()
    if not remotes:
        return False
    if (not allow_origin or remotes != ["origin"]
            or git("remote", "get-url", "--all", "origin") != remote_url(spec)
            or git("remote", "get-url", "--push", "--all", "origin") != remote_url(spec)):
        raise RuntimeError("A remote is already configured. Use Lazygit's native Push or resolve the remote conflict.")
    return True


def review(name, visibility, protocol):
    spec = current(name, visibility, protocol)
    record = read_journal(journal_path())
    if record and record["target"] != target_key(spec):
        raise RuntimeError("A different publication is pending. Reopen Publish with the original account, name, visibility, transport and branch.")
    check_remotes(spec, record and record.get("id"))
    label = f"Publish {repository(spec)} · {visibility.title()} · {spec['protocol'].upper()} · {spec['branch']}"
    if record and not record.get("id"):
        remote = lookup("repos/" + repository(spec))
        if remote:
            check_repository(spec, remote)
            require_empty(spec)
            spec["adopt"] = remote["id"]
            label = f"Resume using existing empty {repository(spec)} · {visibility.title()} · {spec['protocol'].upper()} · {spec['branch']}"
    value = base64.urlsafe_b64encode(json.dumps(spec).encode()).decode()
    # Lazygit's menu prompt already provides its own cancellation.
    print(value + "\t" + label)


def publish(value):
    if value == "cancel":
        return
    approved = json.loads(base64.urlsafe_b64decode(value))
    adopt = approved.pop("adopt", None)
    path = journal_path()
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        spec = current(approved["name"], approved["visibility"], approved["protocol"])
        if spec != approved:
            raise RuntimeError("The account, worktree or branch changed. Review Publish again.")
        repo = repository(spec)
        endpoint = "repos/" + repo
        record = read_journal(path)
        if record and record["target"] != target_key(spec):
            raise RuntimeError("The pending publication has a different target.")
        attached = check_remotes(spec, record and record.get("id"))
        remote = lookup(endpoint)
        if record and record.get("id"):
            if not remote or remote["id"] != record["id"]:
                raise RuntimeError("The repository created by Publish is unavailable or was replaced.")
        elif remote:
            if not record or remote["id"] != adopt:
                raise RuntimeError(f"https://{HOST}/{repo} already exists. No repository was changed.")
            check_repository(spec, remote)
            require_empty(spec)
        else:
            if adopt is not None:
                raise RuntimeError("The repository selected for recovery is no longer available.")
            write_journal(path, {"target": target_key(spec)})
            env = dict(gh_env(), GH_HOST=HOST, GH_PROMPT_DISABLED="1")
            result = command([GH, "repo", "create", repo, "--" + spec["visibility"]], env=env)
            if result.returncode:
                if not record and re.search(r"\b(already exists|already taken|HTTP (401|403|422))\b",
                                            result.stderr, re.I):
                    path.unlink()
                    raise RuntimeError("GitHub rejected creation. Check authentication, repository name and permissions.")
                raise RuntimeError(f"Creation of https://{HOST}/{repo} could not be verified. Reopen Publish to check and resume.")
            remote = lookup(endpoint)
            if not remote:
                raise RuntimeError(f"GitHub has not returned https://{HOST}/{repo} yet. Reopen Publish to check and resume.")
        check_repository(spec, remote)
        write_journal(path, dict(target=target_key(spec), id=remote["id"]))
        if current(spec["name"], spec["visibility"], spec["protocol"]) != approved:
            raise RuntimeError(f"https://{HOST}/{repo} is ready. Reopen Publish to verify current Git and account state.")
        if not check_remotes(spec, attached):
            git("remote", "add", "origin", remote_url(spec))
        check_remotes(spec, True)
        branch = "refs/heads/" + spec["branch"]
        push = [GIT, "-c", "push.followTags=false"]
        if spec["protocol"] == "https":
            # Authenticate this push with gh without changing the repository's stored helpers.
            helper = "!" + shlex.quote(GH) + " auth git-credential"
            push += ["-c", f"credential.https://{HOST}.helper=",
                     "-c", f"credential.https://{HOST}.helper={helper}"]
        # Push the confirmed commit even if an external process advances the ref.
        result = command(push + ["push", "--no-mirror",
                          "--recurse-submodules=no", "origin", spec["commit"] + ":" + branch],
                         env=dict(gh_env(), GIT_TERMINAL_PROMPT="0"), timeout=300)
        if result.returncode:
            raise RuntimeError(f"https://{HOST}/{repo} was created. Push failed. Check access, network and branch state, then reopen Publish.")
        git("branch", "--set-upstream-to=origin/" + spec["branch"], spec["branch"])
        path.unlink()
        print(f"Published {spec['branch']} to https://{HOST}/{repo}")


def login_arguments():
    args = [GH, "auth", "login", "--hostname", HOST, "--web"]
    if ssh_session():
        # Older gh versions do not know --clipboard; keep the device code in the terminal.
        help_text = command([GH, "auth", "login", "--help"], env=gh_env()).stdout
        if "--clipboard" in help_text:
            args.append("--clipboard=false")
    return args


def main(action, *args):
    if action == "default-name":
        print(Path(git("rev-parse", "--show-toplevel")).name)
    elif action == "protocols":
        protocols()
    elif action == "review":
        review(*args)
    elif action == "publish":
        publish(*args)
    elif action == "login":
        env = dict(gh_env(), GH_PROMPT_DISABLED="1")
        if ssh_session():
            env["GH_BROWSER"] = "true"
        print("Open the device URL on your local machine and enter the one-time code.", flush=True)
        return command(login_arguments(), interactive=True, env=env, timeout=900).returncode
    elif action in ("status", "switch", "logout"):
        return command([GH, "auth", action, "--hostname", HOST],
                       interactive=True, env=gh_env(), timeout=300).returncode
    elif action == "open":
        open_url()
    elif action == "prs":
        print(checked(gh("pr", "list", "--json", "number,title,url",
                         "--template", '{{range .}}{{.number}}  {{.title}}\n{{.url}}\n{{end}}'),
                      "Could not list pull requests. Check the remote and authentication.") or "No open pull requests.")
    elif action == "pr-create":
        branch = git("symbolic-ref", "--quiet", "--short", "HEAD")
        env = gh_env()
        if ssh_session():
            env["GH_BROWSER"] = "true"
        return command([GH, "pr", "create", "--head", branch], interactive=True,
                       env=env, timeout=900).returncode
    else:
        raise RuntimeError("Unknown GitHub action")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except (OSError, RuntimeError, ValueError, KeyError, sp.SubprocessError) as error:
        sys.exit(str(error))
