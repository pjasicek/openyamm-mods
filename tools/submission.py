#!/usr/bin/env python3
"""The submission bot: turns a "Submit a mod" issue into a pull request that adds the release to mods/<id>.yml.

    python3 tools/submission.py prepare --event "$GITHUB_EVENT_PATH" --out out/
    python3 tools/submission.py open-pr --out out/

`prepare` runs with a read-only token: it parses the issue form, downloads the ZIP, computes its SHA-256 and size,
checks the release as tools/check_pr.py does and writes out/meta.json, out/entry.yml and out/report.md. `open-pr`
runs with write access and never touches the ZIP: it accepts entry.yml only if it is main's entry plus exactly the
submitted release, pushes the branch submission/issue-<n>, opens or updates the pull request, and comments the
check's result on the pull request and the issue. GitHub starts check.yml's pull_request run for the bot's pull
request only after the owner approves it ("Approve workflows to run"); the comment gives the same result at once.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import registry_lib as lib  # noqa: E402

FIELDS = {
    "Mod repository": "repository",
    "Release ZIP URL": "url",
    "Version": "version",
    "Mod id": "id",
    "Contact": "contact",
    "Notes for the reviewer": "notes",
    "Rights": "rights",
}
MARKER = "<!-- openyamm-registry-bot -->"


def parse_form(body):
    fields = {}
    current = None
    lines = []
    for line in (body or "").replace("\r\n", "\n").split("\n"):
        if line.startswith("### "):
            if current:
                fields[current] = "\n".join(lines).strip()
            current = FIELDS.get(line[4:].strip())
            lines = []
        elif current:
            lines.append(line)
    if current:
        fields[current] = "\n".join(lines).strip()
    return {key: ("" if value == "_No response_" else value) for key, value in fields.items()}


def form_errors(fields):
    errors = []
    for key, label in (("repository", "Mod repository"), ("url", "Release ZIP URL"), ("version", "Version"),
                       ("id", "Mod id"), ("contact", "Contact")):
        value = fields.get(key, "")
        if not value:
            errors.append(f"{label} is empty")
        elif "\n" in value or len(value) > 500:
            errors.append(f"{label} must be one line")
    if errors:
        return errors
    if not lib.ID_PATTERN.match(fields["id"]):
        errors.append("Mod id: lower case letters, digits and underscores, starting with a letter, as in mod.yml")
    if not lib.VERSION_PATTERN.match(fields["version"]):
        errors.append("Version: up to three dotted numbers, as in mod.yml (1.0.0)")
    for key, label in (("repository", "Mod repository"), ("url", "Release ZIP URL")):
        if not re.match(r"^https://[^\s\"'<>]+$", fields[key]) or len(fields[key]) > 300:
            errors.append(f"{label} must be an HTTPS URL")
        elif lib.client_url_problem(fields[key]):
            errors.append(f"{label}: the game cannot read this address: {lib.client_url_problem(fields[key])}")
    if len(fields["contact"]) > 120:
        errors.append("Contact is longer than 120 characters")
    if not re.search(r"^- \[[xX]\] ", fields.get("rights", ""), re.MULTILINE):
        errors.append("Rights: the box is not ticked")
    return errors


def prepare(args):
    event = json.loads(Path(args.event).read_text(encoding="utf-8"))
    issue = event["issue"]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    fields = parse_form(issue.get("body"))
    meta = {"issue": issue["number"], "author": issue["user"]["login"], "form_ok": False, "check_ok": False,
            "id": fields.get("id", ""), "version": fields.get("version", ""), "fields": fields}
    report = lib.Report("Submission")

    def finish():
        Path(out, "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
        Path(out, "report.md").write_text(report.markdown(), encoding="utf-8")
        print(report.markdown())
        lib.write_summary(report.markdown())
        return 0

    errors = form_errors(fields)
    if errors:
        report.errors.extend(errors)
        return finish()
    mod_id, version = fields["id"], fields["version"]
    path = lib.entry_path(mod_id)
    entry = None
    if path.is_file():
        entry = lib.load_entry_text(path.read_text(encoding="utf-8"), f"mods/{mod_id}.yml")
        if any(release["version"] == version for release in entry["releases"]):
            report.errors.append(f"{mod_id} {version} is in the registry already; a changed mod needs a new version")
            return finish()
        if entry.get("repository") and entry["repository"].rstrip("/") != fields["repository"].rstrip("/"):
            report.errors.append(f"the id {mod_id} belongs to the mod at {entry['repository']}. If that is yours, "
                                 "say so in a comment and the owner moves it; otherwise choose another id.")
            return finish()
        if entry["contact"] != fields["contact"]:
            report.warnings.append("the contact differs from the entry's; the entry keeps its contact until the owner "
                                   "changes it")

    workdir = Path(tempfile.mkdtemp(prefix="oyreg-submission-"))
    zip_path = workdir / "release.zip"
    report.warnings.extend(lib.host_warnings(fields["url"]))
    try:
        sha256, size, final_url = lib.download(fields["url"], zip_path)
    except lib.RegistryError as error:
        report.errors.append(str(error))
        return finish()
    with open(zip_path, "rb") as stream:
        if stream.read(4) not in (b"PK\x03\x04", b"PK\x05\x06"):
            report.errors.append("the Release ZIP URL does not return the ZIP itself (an HTML page or another file?)")
            return finish()
    report.notes.append(f"downloaded {size} bytes, sha256 {sha256}")
    if final_url != fields["url"]:
        report.notes.append(f"the URL redirects to {urllib.parse.urlsplit(final_url).hostname}")
    release = {"version": version, "url": fields["url"], "sha256": sha256, "size": size}
    if entry is None:
        entry = {"id": mod_id, "contact": fields["contact"], "repository": fields["repository"], "releases": []}
    if entry.get("repository") is None:
        entry["repository"] = fields["repository"]
    if any(r["sha256"] == sha256 for r in entry["releases"]):
        report.errors.append("this ZIP is an approved release already, under another version")
        return finish()
    entry["releases"].append(release)
    meta["form_ok"] = True
    Path(out, "entry.yml").write_text(lib.dump_entry(entry), encoding="utf-8")

    check = lib.Report(f"{mod_id} {version}")
    result = lib.check_release_zip(zip_path, mod_id, version, check)
    if result and result["manifest"]:
        manifest = result["manifest"]
        check.notes.append(f"mod.yml: {manifest.get('name')!r} by {manifest.get('author', '?')!r}, api "
                           f"{manifest.get('api')}, worlds {', '.join(manifest.get('worlds', [])) or '-'}")
        # The rest of the registry: an add-on's target is listed, the numbers are clear of other mods'.
        registry_ids = {path.stem for path in lib.ROOT.joinpath("mods").glob("*.yml")}
        lib.check_registry_fit(mod_id, lib.release_metadata(release, result), check, registry_ids,
                               lib.published_allocations(check))
    report.errors.extend(check.errors)
    report.warnings.extend(check.warnings)
    report.notes.extend(check.notes)
    meta["check_ok"] = check.ok
    return finish()


def run(*command, capture=False):
    result = subprocess.run(command, check=True, capture_output=capture, text=True, cwd=lib.ROOT)
    return result.stdout if capture else None


def upsert_comment(repository, number, body):
    body = MARKER + "\n" + body
    ids = run("gh", "api", f"repos/{repository}/issues/{number}/comments", "--paginate", "--jq",
              f'.[] | select(.user.login == "github-actions[bot]") | select(.body | contains("{MARKER}")) | .id',
              capture=True).split()
    if ids:
        run("gh", "api", "-X", "PATCH", f"repos/{repository}/issues/comments/{ids[-1]}", "-f", f"body={body}",
            capture=True)
    else:
        run("gh", "api", f"repos/{repository}/issues/{number}/comments", "-f", f"body={body}", capture=True)


def open_pr(args):
    out = Path(args.out)
    repository = os.environ["GITHUB_REPOSITORY"]
    meta = json.loads(Path(out, "meta.json").read_text(encoding="utf-8"))
    report = Path(out, "report.md").read_text(encoding="utf-8")[:60000]
    issue = int(meta["issue"])
    footer = ("\n\nEdit the issue to change the submission; the bot runs again. The check reads the ZIP as data only; "
              "the registry's owner plays the mod in the game before merging.")
    if not meta["form_ok"]:
        upsert_comment(repository, issue, "The submission cannot become a pull request yet:\n\n" + report + footer)
        return 0
    mod_id, version = meta["id"], meta["version"]
    if not lib.ID_PATTERN.match(mod_id) or not lib.VERSION_PATTERN.match(version):
        sys.exit("meta.json holds an invalid id or version")
    entry_text = Path(out, "entry.yml").read_text(encoding="utf-8")
    entry = lib.load_entry_text(entry_text, "entry.yml")
    path = lib.entry_path(mod_id)
    current = lib.load_entry_text(path.read_text(encoding="utf-8"), path.name) if path.is_file() else None
    added = [r for r in entry["releases"] if r["version"] == version]
    kept = [r for r in entry["releases"] if r["version"] != version]
    def by_version(releases):
        return sorted(releases, key=lambda r: lib.version_key(r["version"]))

    if entry["id"] != mod_id or len(added) != 1 or by_version(kept) != by_version(current["releases"] if current
                                                                                  else []):
        sys.exit("entry.yml is not main's entry plus the submitted release")
    if current and entry["contact"] != current["contact"]:
        sys.exit("entry.yml changes the entry's contact")
    if current and current.get("repository") and entry.get("repository") != current["repository"]:
        sys.exit("entry.yml changes the entry's repository")
    if lib.dump_entry(entry) != entry_text:
        sys.exit("entry.yml is not in the canonical form")

    branch = f"submission/issue-{issue}"
    run("git", "config", "user.name", "github-actions[bot]")
    run("git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    run("git", "checkout", "-B", branch, "origin/main")
    path.write_text(entry_text, encoding="utf-8")
    run("git", "add", str(path.relative_to(lib.ROOT)))
    title = f"{mod_id} {version}"
    run("git", "commit", "-m", f"Add {title} (#{issue})")
    run("git", "push", "--force", "origin", f"HEAD:refs/heads/{branch}")

    fields = meta["fields"]
    notes = lib.markdown_escape(fields.get("notes", ""))[:2000] or "-"
    body = "\n".join([
        f"Submitted in #{issue} by @{meta['author']}.", "",
        f"- Mod id: `{mod_id}`", f"- Version: `{version}`",
        f"- Repository: {lib.markdown_escape(fields['repository'])}",
        f"- ZIP: {lib.markdown_escape(added[0]['url'])}",
        f"- SHA-256: `{added[0]['sha256']}`, {added[0]['size']} bytes", "",
        f"Notes for the reviewer: {notes}", "",
        f"Closes #{issue}"])
    numbers = run("gh", "pr", "list", "--head", branch, "--state", "open", "--json", "number", "--jq", ".[].number",
                  capture=True).split()
    if numbers:
        number = numbers[0]
        run("gh", "pr", "edit", number, "--title", title, "--body", body, capture=True)
    else:
        url = run("gh", "pr", "create", "--base", "main", "--head", branch, "--title", title, "--body", body,
                  capture=True).strip()
        number = url.rstrip("/").split("/")[-1]
    verdict = "passed" if meta["check_ok"] else "found problems"
    upsert_comment(repository, int(number), f"The submission check {verdict}.\n\n" + report + footer)
    upsert_comment(repository, issue, f"Pull request #{number} adds {title}. The check {verdict}.\n\n" + report
                   + footer)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    prepare_parser = sub.add_parser("prepare")
    prepare_parser.add_argument("--event", required=True)
    prepare_parser.add_argument("--out", required=True)
    open_parser = sub.add_parser("open-pr")
    open_parser.add_argument("--out", required=True)
    args = parser.parse_args()
    return prepare(args) if args.command == "prepare" else open_pr(args)


if __name__ == "__main__":
    sys.exit(main())
