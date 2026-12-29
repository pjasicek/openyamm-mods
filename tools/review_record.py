#!/usr/bin/env python3
"""Writes the review record of one release: reviews/<id>/<version>.yml (REVIEW_AGENT.md, section 8).

    python3 tools/review_record.py <id> <version> --openyamm <OpenYAMM checkout> --fixture <review fixture> \\
        --package-check pass --studio-check pass --standard pass --maw pass --save-load pass \\
        --scenarios <count> --lua-read full [--pr <number>] [--ref review/<number>] [--zip <reviewed ZIP>] \\
        [--reviewer "agent:<name> for github:<owner>"] [--note <text>]...

It fills in what it can read itself: the pinned SHA-256 and size from mods/<id>.yml (from --ref, the pull request's
branch, when given), the game's commit and `git describe`, whether the checkout had uncommitted changes, the oymap
binary's SHA-256, the Lua contract (game/events/ModLuaApi.yml: api, features, the file's SHA-256), the version of
each mod the candidate needs in the fixture, directly or through another needed mod (for a translation add-on: the
mod it translates), with its pinned SHA-256,
today's date and the reviewer (`gh`'s login). The results
are the reviewer's: pass or fail for each, with what was run. --zip checks the reviewed file against the pin.

The record goes into the pull request with the release (push it to the pull request's branch before the merge): the
publish step refuses a release without one. Nothing in it reaches index.json or the game.
"""
import argparse
import datetime
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import registry_lib as lib  # noqa: E402


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git(checkout, *args):
    return subprocess.run(["git", "-C", str(checkout), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def entry_at(mod_id, ref):
    path = f"mods/{mod_id}.yml"
    if ref:
        text = git(lib.ROOT, "show", f"{ref}:{path}")
    else:
        text = lib.ROOT.joinpath(path).read_text(encoding="utf-8")
    return lib.load_entry_text(text, path)


def lua_contract(openyamm):
    path = openyamm / "game" / "events" / "ModLuaApi.yml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {"api": str(document["api"]),
            "features": {item["name"]: int(item["revision"]) for item in document.get("features", [])},
            "contract_sha256": sha256_of(path)}


def needed_by(manifest):
    """The mods a manifest needs: its requirements, or for a translation add-on the mod it translates."""
    if lib.is_translation_addon(manifest):
        return [manifest["translation_for"]]
    return [requirement["mod"] for requirement in manifest.get("requires", []) or []]


def dependencies(fixture, mod_id):
    """Each mod the candidate needs, directly (`direct: true`) or through another needed mod, as the fixture holds
    it, with the SHA-256 its registry entry pins; in the order the game turns them on."""
    manifest = yaml.safe_load((fixture / mod_id / "mod.yml").read_text(encoding="utf-8"))
    direct = needed_by(manifest)
    needed = []
    queue = list(direct)
    while queue:
        dependency = queue.pop(0)
        if dependency in needed or dependency == mod_id:
            continue
        dependency_manifest = fixture / dependency / "mod.yml"
        if not dependency_manifest.is_file():
            raise SystemExit(f"review_record: {mod_id} needs {dependency}, which the fixture {fixture} lacks")
        needed.append(dependency)
        queue.extend(needed_by(yaml.safe_load(dependency_manifest.read_text(encoding="utf-8"))))
    enabled_file = fixture / "enabled.yml"
    enabled = (yaml.safe_load(enabled_file.read_text(encoding="utf-8")) or {}).get("enabled", []) \
        if enabled_file.is_file() else []
    needed.sort(key=lambda dependency: (enabled.index(dependency) if dependency in enabled else len(enabled),
                                        dependency))
    found = []
    for dependency in needed:
        dependency_manifest = fixture / dependency / "mod.yml"
        version = str(yaml.safe_load(dependency_manifest.read_text(encoding="utf-8"))["version"])
        # A needed mod is an approved release: its entry is the working tree's (the current main), never the ref's.
        if not lib.entry_path(dependency).is_file():
            raise SystemExit(f"review_record: {mod_id} needs {dependency}, which has no mods/{dependency}.yml")
        entry = entry_at(dependency, None)
        release = next((r for r in entry["releases"] if r["version"] == version), None)
        if release is None:
            raise SystemExit(f"review_record: the fixture's {dependency} {version} is no release in "
                             f"mods/{dependency}.yml")
        found.append({"mod": dependency, "version": version, "sha256": release["sha256"],
                      "direct": dependency in direct})
    return found


def reviewer_login():
    if shutil.which("gh") is None:
        return None
    result = subprocess.run(["gh", "api", "user", "--jq", ".login"], capture_output=True, text=True)
    return f"github:{result.stdout.strip()}" if result.returncode == 0 and result.stdout.strip() else None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("id")
    parser.add_argument("version")
    parser.add_argument("--openyamm", type=Path, required=True, help="the OpenYAMM checkout the review ran")
    parser.add_argument("--fixture", type=Path,
                        help="the review fixture (the candidate and its dependencies, each in its folder)")
    parser.add_argument("--ref", help="read mods/<id>.yml from this git ref (the pull request's branch)")
    parser.add_argument("--zip", type=Path, help="the reviewed ZIP: its SHA-256 must be the pinned one")
    parser.add_argument("--oymap", type=Path, help="the oymap binary (default: <openyamm>/openyamm-studio/build/oymap)")
    parser.add_argument("--no-oymap-hash", action="store_true", help="leave the oymap binary's hash out (unknown)")
    parser.add_argument("--game-commit", help="the commit the review ran (default: the checkout's HEAD)")
    parser.add_argument("--modified", choices=("yes", "no"), help="override: the checkout had uncommitted changes")
    for name in ("package-check", "standard", "maw", "save-load"):
        parser.add_argument(f"--{name}", choices=("pass", "fail"), required=True)
    parser.add_argument("--studio-check", choices=("pass", "fail", "accepted"), required=True,
                        help="accepted: the audit has errors and the registry's owner takes the release with them")
    parser.add_argument("--accepted-by", help="with --studio-check accepted: the owner, github:<login>")
    parser.add_argument("--known-issue", action="append", default=[],
                        help="with --studio-check accepted: one known issue (repeat it)")
    parser.add_argument("--package-how", default="tools/review_fixture.py: size, SHA-256 and every rule of the "
                                                  "registry check, on the downloaded ZIP")
    parser.add_argument("--studio-how", default="oymap mod check --json on the fixture (no problems) and oymap audit "
                                                "--strict --reach --dressing on each new map (no errors)")
    parser.add_argument("--gameplay-how", default="the fixture's review scenario under Standard and under MAW: the mod "
                                                  "on, every map it touches loaded, a save, a reload and a check "
                                                  "after the reload")
    parser.add_argument("--scenarios", type=int, help="how many scenarios passed")
    parser.add_argument("--lua-read", choices=("full", "none"), required=True)
    parser.add_argument("--pr", type=int, help="the pull request")
    parser.add_argument("--reviewer", help="default: github:<gh login>")
    parser.add_argument("--date", help="YYYY-MM-DD (default: today, UTC)")
    parser.add_argument("--note", action="append", default=[])
    parser.add_argument("--replace", action="store_true", help="overwrite an existing record")
    args = parser.parse_args()

    entry = entry_at(args.id, args.ref)
    release = next((r for r in entry["releases"] if r["version"] == args.version), None)
    if release is None:
        sys.exit(f"review_record: mods/{args.id}.yml has no release {args.version}")
    if args.zip and sha256_of(args.zip) != release["sha256"]:
        sys.exit(f"review_record: {args.zip} is not the pinned ZIP {release['sha256']}")
    reviewer = args.reviewer or reviewer_login()
    if not reviewer:
        sys.exit("review_record: pass --reviewer (gh is not logged in)")

    openyamm = args.openyamm.resolve()
    commit = args.game_commit or git(openyamm, "rev-parse", "HEAD")
    modified = (args.modified == "yes" if args.modified
                else bool(git(openyamm, "status", "--porcelain", "--untracked-files=no")))
    studio = {"commit": commit}
    if not args.no_oymap_hash:
        oymap = args.oymap or openyamm / "openyamm-studio" / "build" / "oymap"
        studio["oymap_sha256"] = sha256_of(oymap)

    record = {
        "format": 1,
        "mod": args.id,
        "version": args.version,
        "sha256": release["sha256"],
        "size": release["size"],
        "reviewed": args.date or datetime.datetime.now(datetime.timezone.utc).date().isoformat(),
        "reviewer": reviewer,
        "pull_request": args.pr,
        "game": {"commit": commit, "version": git(openyamm, "describe", "--tags", "--always", commit),
                 "modified": modified},
        "studio": studio,
        "lua_api": lua_contract(openyamm),
        "dependencies": dependencies(args.fixture.resolve(), args.id) if args.fixture else [],
        "results": {
            "package_check": {"result": args.package_check, "how": args.package_how},
            "studio_check": {"result": args.studio_check, "how": args.studio_how},
            "gameplay": {"standard": args.standard, "maw": args.maw, "save_load": args.save_load,
                         "how": args.gameplay_how},
        },
        "lua_read": args.lua_read,
    }
    if args.accepted_by:
        record["results"]["studio_check"]["accepted_by"] = args.accepted_by
    if args.known_issue:
        record["results"]["studio_check"]["known_issues"] = args.known_issue
    if args.scenarios is not None:
        record["results"]["gameplay"]["scenarios_passed"] = args.scenarios
    if args.note:
        record["notes"] = args.note
    problems = lib.schema_errors(record, lib.load_schema("review.schema.json"))
    if problems:
        sys.exit("review_record: the record does not match schema/review.schema.json:\n" + "\n".join(problems))

    path = lib.review_path(args.id, args.version)
    if path.exists() and not args.replace:
        sys.exit(f"review_record: {path.relative_to(lib.ROOT)} exists; --replace overwrites it")
    path.parent.mkdir(parents=True, exist_ok=True)
    header = (f"# The review of {args.id} {args.version} (written by tools/review_record.py; "
              "schema/review.schema.json).\n")
    path.write_text(header + yaml.safe_dump(record, sort_keys=False, allow_unicode=True, width=110),
                    encoding="utf-8")
    problems = lib.review_record_problems(args.id, release, path.read_text(encoding="utf-8"))
    print(f"wrote {path.relative_to(lib.ROOT)}")
    for problem in problems:
        print(f"  the publish step will refuse it: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
