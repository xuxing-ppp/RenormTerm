"""Preview and untrack files matched by Git's current ignore rules."""

import hashlib
import os
from pathlib import Path
import subprocess


def git(*args, cwd=None, env=None, data=None, allowed=(0,)):
    result = subprocess.run(["git", *args], cwd=cwd, env=env, input=data, capture_output=True)
    if result.returncode not in allowed:
        raise RuntimeError(os.fsdecode(result.stderr).strip() or "Git command failed.")
    return result.stdout


def display_path(path):
    return repr(os.fsdecode(path))


def remove_cached(paths, cwd, env):
    git("--literal-pathspecs", "rm", "--cached", "--sparse", "--quiet",
        "--pathspec-from-file=-", "--pathspec-file-nul", cwd=cwd, env=env,
        data=b"\0".join(paths) + b"\0")


def rule_contents(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        return None
    return path.read_bytes() if path.exists() else b""


def single_file(action, name, root, env):
    path = os.fsencode(name)
    worktree = Path(os.fsdecode(root))
    local_file = worktree / name
    if (not path or any(part in (b"", b".", b"..") for part in path.split(b"/"))
            or (not local_file.is_symlink() and local_file.is_dir())):
        raise RuntimeError("Select a single file.")

    def repo_git(*args, **kwargs):
        return git(*args, cwd=root, env=env, **kwargs)

    match = repo_git("check-ignore", "--no-index", "-v", "-z", "--stdin",
                     data=path + b"\0", allowed=(0, 1))
    source, line, pattern, *_ = match.split(b"\0") if match else (b"", b"", b"")
    ignored = bool(pattern and not pattern.startswith(b"!"))
    ignore = worktree / ".gitignore"
    exclude = Path(os.fsdecode(repo_git("rev-parse", "--path-format=absolute",
                                      "--git-path", "info/exclude").removesuffix(b"\n")))
    source_file = worktree / os.fsdecode(source)
    source_is_ignore = not source.startswith(b"/") and source_file.name == ".gitignore"
    source_is_exclude = source_file == exclude

    rule = b"/" + b"".join(b"\\" + bytes([char]) if char in b"\\*?[] " else bytes([char])
                          for char in path)
    writable_rule = not any(char in path for char in b"\r\n")
    options = {}
    if not ignored and writable_rule:
        options = {"file-add-ignore": "Add to .gitignore",
                   "file-add-exclude": "Add to .git/info/exclude"}
    elif ignored:
        options["file-untrack"] = "Untrack"

    destination = exclude if source_is_ignore else ignore
    source_data = None
    if ignored and writable_rule and (source_is_ignore or source_is_exclude):
        relative = (os.fsencode(Path(name).relative_to(source_file.parent.relative_to(worktree)))
                    if source_is_ignore else path)
        # A root-anchored literal rule matches just this path. Unanchored
        # basenames can also match files deeper in the tree.
        if pattern in (b"/" + relative, relative if b"/" in relative else b"") \
                and not any(char in pattern for char in b"\\*?[]"):
            source_data = rule_contents(source_file)
            destination_data = rule_contents(destination)
            ancestors = [worktree / parent / ".gitignore" for parent in Path(name).parents]
            rows = source_data.split(b"\n") if source_data is not None else []
            row = int(line) - 1
            if (source_data is not None and destination_data is not None
                    and 0 <= row < len(rows) and rows[row].removesuffix(b"\r") == pattern
                    and sum(item.removesuffix(b"\r") == pattern for item in rows) == 1
                    and all(not any(row.startswith(b"!") for row in (rule_contents(file) or b"").splitlines())
                            for file in (*ancestors, exclude))):
                if source_is_ignore:
                    options["file-move-exclude"] = "Move to .git/info/exclude"
                else:
                    options["file-move-ignore"] = "Move to .gitignore"

    if action == "file-menu":
        for key, label in options.items():
            print(f"{key}\t{label}")
        return 0
    if action not in options:
        raise RuntimeError("The selected action is unavailable. Reopen the ignore menu.")
    if action == "file-untrack":
        entries = repo_git("--literal-pathspecs", "ls-files", "--stage", "-z", "--", path)
        stages = [metadata.rsplit(b" ", 1)[1] for entry in entries.split(b"\0")[:-1]
                  for metadata, entry_path in [entry.split(b"\t", 1)] if entry_path == path]
        if any(stage != b"0" for stage in stages):
            raise RuntimeError(f"Unresolved merge conflict in {display_path(path)}.")
        if stages:
            remove_cached([path], root, env)
        return 0

    moving = action.startswith("file-move-")
    if not moving:
        destination = ignore if action == "file-add-ignore" else exclude
    contents = rule_contents(destination)
    if contents is None:
        raise RuntimeError(f"Cannot edit {destination}.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    separator = b"\n" if contents and not contents.endswith(b"\n") else b""
    destination.write_bytes(contents + separator + rule + b"\n")
    if moving:
        del rows[row]
        try:
            source_file.write_bytes(b"\n".join(rows))
        except OSError:
            destination.write_bytes(contents)
            raise
    return 0


def main(action, selection=None):
    if action not in ("preview", "view") and not (selection and (
            action == "apply" or action.startswith("file-"))):
        raise RuntimeError("Expected preview, view, or an approved Apply Ignore Rules selection.")

    root = os.path.realpath(git("rev-parse", "--show-toplevel").removesuffix(b"\n"))
    index = git("rev-parse", "--path-format=absolute", "--git-path", "index").removesuffix(b"\n")
    env = dict(os.environ, GIT_INDEX_FILE=os.fsdecode(index))
    if action.startswith("file-"):
        return single_file(action, selection, root, env)
    snapshot = git("ls-files", "-ci", "--exclude-standard", "--stage", "-z", cwd=root, env=env)
    fingerprint = hashlib.sha256(b"\0".join((root, index, snapshot))).hexdigest()
    paths = {}
    conflicts = set()
    for entry in snapshot.split(b"\0")[:-1]:
        metadata, path = entry.split(b"\t", 1)
        paths[path] = None
        if not metadata.endswith(b" 0"):
            conflicts.add(path)

    if action == "preview":
        print("view\tView")
        print(f"{fingerprint}\tUntrack ({len(paths)})")
        return 0

    if action == "view":
        untracked = git("ls-files", "-oi", "--exclude-standard", "-z", cwd=root, env=env)
        for label, entries in (("Tracked", paths), ("Untracked", untracked.split(b"\0")[:-1])):
            print(f"{label}:")
            for path in entries:
                print(f"  {display_path(path)}")
            if not entries:
                print("  (none)")
        return 0

    if conflicts:
        files = "\n".join(f"  {display_path(path)}" for path in sorted(conflicts))
        raise RuntimeError(f"These matching files have unresolved merge conflicts:\n{files}")

    if selection != fingerprint:
        raise RuntimeError("The worktree, index, or matching files changed. Preview again.")
    if not paths:
        print("No tracked files match the current ignore rules.")
        return 0

    remove_cached(paths, root, env)
    return 0
