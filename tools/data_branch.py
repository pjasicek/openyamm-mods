#!/usr/bin/env python3
"""The data branch: generated files the workflows keep between runs, never merged into main.

    python3 tools/data_branch.py get <folder>          # its files into <folder> (empty when there is no branch)
    python3 tools/data_branch.py put <file>...         # commit the files (by name) and push; prints changed=...

It holds comments.json (tools/build_comments.py), the last signed index.json with index.json.sig, and
release_cache.json, every published release's metadata by SHA-256 (tools/build_site.py; publish.yml), flat, one
commit per change. Writes go through git plumbing, so the main checkout stays on main.
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BRANCH = "data"
REMOTE_REF = f"refs/remotes/origin/{BRANCH}"


def git(*args, input_text=None, check=True):
    env = dict(os.environ, GIT_AUTHOR_NAME="github-actions[bot]", GIT_COMMITTER_NAME="github-actions[bot]",
               GIT_AUTHOR_EMAIL="41898282+github-actions[bot]@users.noreply.github.com",
               GIT_COMMITTER_EMAIL="41898282+github-actions[bot]@users.noreply.github.com")
    result = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, input=input_text,
                            env=env)
    if check and result.returncode != 0:
        raise SystemExit(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result


def fetch():
    """The branch's head commit, or None when it does not exist yet."""
    result = git("fetch", "--quiet", "origin", f"+refs/heads/{BRANCH}:{REMOTE_REF}", check=False)
    if result.returncode != 0:
        if "couldn't find remote ref" in result.stderr:
            return None
        raise SystemExit(f"git fetch {BRANCH}: {result.stderr.strip()}")
    return git("rev-parse", REMOTE_REF).stdout.strip()


def tree_entries(commit):
    entries = {}
    if commit:
        for line in git("ls-tree", commit).stdout.splitlines():
            meta, name = line.split("\t", 1)
            entries[name] = meta
    return entries


def get(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    commit = fetch()
    for name, meta in tree_entries(commit).items():
        if meta.split()[1] == "blob":
            data = subprocess.run(["git", "-C", str(ROOT), "cat-file", "blob", meta.split()[2]], check=True,
                                  capture_output=True).stdout
            folder.joinpath(name).write_bytes(data)
            print(f"{name}: {len(data)} bytes")


def put(files):
    for attempt in range(5):
        commit = fetch()
        entries = tree_entries(commit)
        for path in files:
            path = Path(path)
            blob = git("hash-object", "-w", str(path.resolve())).stdout.strip()
            entries[path.name] = f"100644 blob {blob}"
        tree = git("mktree", input_text="".join(f"{meta}\t{name}\n" for name, meta in sorted(entries.items())))
        tree = tree.stdout.strip()
        if commit and git("rev-parse", f"{commit}^{{tree}}").stdout.strip() == tree:
            print("data branch unchanged")
            return False
        parents = ["-p", commit] if commit else []
        message = "Update " + ", ".join(Path(path).name for path in files)
        new = git("commit-tree", tree, *parents, "-m", message).stdout.strip()
        if git("push", "--quiet", "origin", f"{new}:refs/heads/{BRANCH}", check=False).returncode == 0:
            print(f"data branch: {message}")
            return True
        print(f"push refused (attempt {attempt + 1}); fetching again")
    raise SystemExit("could not push the data branch")


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("get", "put"):
        sys.exit(__doc__)
    if sys.argv[1] == "get":
        get(sys.argv[2])
        return 0
    changed = put(sys.argv[2:])
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"changed={str(changed).lower()}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
