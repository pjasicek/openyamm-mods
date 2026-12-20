#!/usr/bin/env python3
"""The pull request check: every changed mods/<id>.yml is read and every release it adds is downloaded and checked.

    python3 tools/check_pr.py --base origin/main [--report report.md]

Runs without secrets and with a read-only token (.github/workflows/check.yml). Exit status 1 when a check failed.
"""
import argparse
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import registry_lib as lib  # noqa: E402


def git(*args):
    return subprocess.run(["git", "-C", str(lib.ROOT), *args], check=True, capture_output=True, text=True).stdout


def changed_files(base):
    output = git("diff", "--name-status", "--no-renames", f"{base}...HEAD")
    changes = []
    for line in output.splitlines():
        status, _, path = line.partition("\t")
        changes.append((status, path))
    return changes


def base_entry(base, path):
    try:
        text = git("show", f"{base}:{path}")
    except subprocess.CalledProcessError:
        return None
    try:
        return lib.load_entry_text(text, f"{path} on the base branch")
    except lib.RegistryError:
        return None


def check_schema_sync(report):
    """schema/listing.schema.json must equal the game repository's copy, once that is published."""
    settings = lib.load_settings()
    url = settings["listing_schema_upstream"]
    request = urllib.request.Request(url, headers={"User-Agent": lib.USER_AGENT})
    try:
        with lib.https_opener().open(request, timeout=30) as response:
            upstream = response.read(1024 * 1024)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            report.notes.append("listing schema: not published yet in the game repository; nothing to compare")
            return
        report.warnings.append(f"listing schema: could not fetch the game repository's copy (HTTP {error.code})")
        return
    except (urllib.error.URLError, OSError, lib.RegistryError) as error:
        report.warnings.append(f"listing schema: could not fetch the game repository's copy ({error})")
        return
    local = lib.ROOT.joinpath("schema", "listing.schema.json").read_bytes()
    if json.loads(upstream) != json.loads(local):
        report.errors.append("schema/listing.schema.json differs from the game repository's "
                             "openyamm-studio/schema/listing.schema.json: copy it over")
    else:
        report.notes.append("listing schema: equal to the game repository's copy")


def check_entry_change(base, status, path, reports):
    report = lib.Report(path)
    reports.append(report)
    if status == "D":
        report.warnings.append("the entry is removed: only the registry's owner removes a mod")
        return
    try:
        text = lib.ROOT.joinpath(path).read_text(encoding="utf-8")
        entry = lib.load_entry_text(text, path)
    except (lib.RegistryError, OSError, UnicodeDecodeError) as error:
        report.errors.append(str(error))
        return
    if entry["id"] != Path(path).stem:
        report.errors.append(f"the file holds id {entry['id']}; it must be named mods/{entry['id']}.yml")
        return
    old = base_entry(base, path) if status != "A" else None
    old_releases = {release["version"]: release for release in (old or {}).get("releases", [])}
    if old and old.get("contact") != entry["contact"]:
        report.warnings.append("the contact changed: the owner confirms that with the author")
    if old and old.get("repository") and old.get("repository") != entry.get("repository"):
        report.warnings.append("the repository changed: the owner confirms that the new one is the same author's")
    for version, release in old_releases.items():
        new = next((r for r in entry["releases"] if r["version"] == version), None)
        if new is None:
            report.warnings.append(f"release {version} is removed: only the registry's owner removes a release")
        elif (new["sha256"], new["size"]) != (release["sha256"], release["size"]):
            report.errors.append(f"release {version} is approved already: its ZIP cannot change; publish a new "
                                 "version instead")
        elif new["url"] != release["url"]:
            report.notes.append(f"release {version}: its URL changes; the hash pins the same file")
    added = [r for r in entry["releases"] if r["version"] not in old_releases]
    if old_releases and added:
        newest_old = max(old_releases, key=lib.version_key)
        for release in added:
            if lib.version_key(release["version"]) <= lib.version_key(newest_old):
                report.warnings.append(f"release {release['version']} is not newer than {newest_old}")
    if not added:
        report.notes.append("no new release to check")
    for release in added:
        release_report = lib.Report(f"{entry['id']} {release['version']}")
        reports.append(release_report)
        result = lib.check_release(entry["id"], release, release_report)
        if result:
            manifest = result["manifest"]
            release_report.notes.append(
                f"mod.yml: {manifest.get('name')!r} by {manifest.get('author', '?')!r}, api {manifest.get('api')}, "
                f"worlds {', '.join(manifest.get('worlds', [])) or '-'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", required=True, help="the branch the pull request goes into, e.g. origin/main")
    parser.add_argument("--report", help="also write the Markdown report here")
    args = parser.parse_args()

    reports = []
    general = lib.Report("Pull request")
    reports.append(general)
    changes = changed_files(args.base)
    entries = [(status, path) for status, path in changes
               if path.startswith("mods/") and path.endswith(".yml") and path.count("/") == 1]
    others = sorted(path for _status, path in changes if not path.startswith("mods/"))
    if others:
        general.warnings.append("changes outside mods/ need the owner's review: " + ", ".join(others[:10]))
    if any(path.startswith("mods/") and (status, path) not in entries for status, path in changes):
        general.errors.append("mods/ holds only <id>.yml files")
    if not entries:
        general.notes.append("no mod entry changed")
    for status, path in entries:
        check_entry_change(args.base, status, path, reports)
    check_schema_sync(general)

    ok = all(report.ok for report in reports)
    text = "\n".join(["## Registry check: " + ("passed" if ok else "FAILED"), ""] + [r.markdown() for r in reports])
    text += ("\nThis check reads the ZIP as data only. The owner's review agent plays the mod in the game before a "
             "merge.\n")
    print(text)
    lib.write_summary(text)
    if args.report:
        Path(args.report).write_text(text, encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
