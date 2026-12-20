#!/usr/bin/env python3
"""The pull request check: every changed mods/<id>.yml is read and every release it adds is downloaded and checked.

    python3 tools/check_pr.py --base origin/main [--report report.md]

Beyond the ZIP's own rules: a translation add-on's target must be in the registry, and a release's id ranges and map
numbers must be clear of every other mod's in the whole proposed registry: the site's allocations.json plus each
release in mods/ it does not list yet (read from its ZIP). A review record the pull request carries
(reviews/<id>/<version>.yml) must match its release. Runs without secrets and with a read-only token (.github/workflows/check.yml). Exit status 1 when a check failed.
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
    count = len(entry["releases"])
    if count >= lib.CLIENT_RELEASES_PER_MOD * lib.LIMIT_WARNING_SHARE:
        report.warnings.append(f"{count} releases: the game reads at most {lib.CLIENT_RELEASES_PER_MOD} per mod")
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
            meta = lib.release_metadata(release, result)
            lib.check_registry_fit(entry["id"], meta, release_report, registry_ids(),
                                   context.allocations(release_report))
        record = lib.review_path(entry["id"], release["version"])
        if record.is_file():
            release_report.errors.extend(lib.review_record_problems(entry["id"], release,
                                                                    record.read_text(encoding="utf-8")))
        else:
            release_report.notes.append(f"no review record yet (reviews/{entry['id']}/{release['version']}.yml): the "
                                        "review adds it before the merge; publishing refuses a release without one")


def registry_ids():
    return {path.stem for path in lib.ROOT.joinpath("mods").glob("*.yml")}


class Context:
    """The proposed registry's allocations, built once per check: the published allocation list, plus every release of
    the pull request's tree (main merged with the pull request) that the list does not cover yet, read from its ZIP.
    A release merged but not published yet, or approved in a concurrent pull request that was merged first, is in
    the tree, so its numbers count even while allocations.json lags behind."""

    def __init__(self):
        self.loaded = False
        self.mods = None

    def allocations(self, report):
        if not self.loaded:
            self.loaded = True
            published = lib.published_allocations(report) or {}
            unlisted = {}
            for entry in lib.load_entries():
                listed = set((published.get(entry["id"]) or {}).get("releases", []))
                for release in entry["releases"]:
                    if release["version"] in listed:
                        continue
                    read = lib.Report(f"{entry['id']} {release['version']}")
                    result = lib.check_release(entry["id"], release, read)
                    if result is None or not read.ok:
                        report.warnings.append(f"{entry['id']} {release['version']}, in the registry but not in "
                                               "allocations.json, cannot be read: its numbers were not compared ("
                                               + "; ".join(read.errors)[:300] + ")")
                        continue
                    unlisted.setdefault(entry["id"], []).append(lib.release_metadata(release, result))
            if unlisted:
                report.notes.append("allocation list: also compared with "
                                    + ", ".join(f"{mod_id} {meta['version']}" for mod_id, metas in
                                                sorted(unlisted.items()) for meta in metas)
                                    + " (in the registry, not published yet)")
            self.mods = lib.merge_allocations(published, lib.build_allocations(unlisted))
        return self.mods


context = Context()


def check_review_change(status, path, reports):
    """A review record the pull request adds or changes: it must match its release in the entry."""
    report = lib.Report(path)
    reports.append(report)
    parts = path.split("/")
    if status == "D":
        report.errors.append("a review record is never removed")
        return
    if len(parts) != 3 or not parts[2].endswith(".yml"):
        report.errors.append("reviews/ holds reviews/<id>/<version>.yml and reviews/exempt.yml only")
        return
    mod_id, version = parts[1], parts[2][:-len(".yml")]
    entry_file = lib.entry_path(mod_id)
    entry = lib.load_entry_text(entry_file.read_text(encoding="utf-8"), f"mods/{mod_id}.yml") \
        if entry_file.is_file() else None
    release = next((r for r in (entry or {}).get("releases", []) if r["version"] == version), None)
    if release is None:
        report.errors.append(f"mods/{mod_id}.yml has no release {version}")
        return
    report.errors.extend(lib.review_record_problems(mod_id, release, lib.ROOT.joinpath(path).read_text(
        encoding="utf-8")))
    if report.ok:
        report.notes.append(f"the review record of {mod_id} {version} matches its release")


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
    records = [(status, path) for status, path in changes
               if path.startswith("reviews/") and path != "reviews/exempt.yml"]
    others = sorted(path for status, path in changes
                    if not path.startswith("mods/") and (status, path) not in records)
    if others:
        general.warnings.append("changes outside mods/ and review records need the owner's review: "
                                + ", ".join(others[:10]))
    if any(path.startswith("mods/") and (status, path) not in entries for status, path in changes):
        general.errors.append("mods/ holds only <id>.yml files")
    if not entries:
        general.notes.append("no mod entry changed")
    for status, path in entries:
        check_entry_change(args.base, status, path, reports)
    for status, path in records:
        check_review_change(status, path, reports)
    check_schema_sync(general)

    ok = all(report.ok for report in reports)
    text = "\n".join(["## Registry check: " + ("passed" if ok else "FAILED"), ""] + [r.markdown() for r in reports])
    text += ("\nThis check is the package check: it reads the ZIP as data only (size, SHA-256, ZIP safety, mod.yml, "
             "listing.yml and its images, an add-on's target, the numbers against allocations.json). The review "
             "adds the Studio check and the gameplay review (REVIEW_AGENT.md) and records all three before a merge.\n")
    print(text)
    lib.write_summary(text)
    if args.report:
        Path(args.report).write_text(text, encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
