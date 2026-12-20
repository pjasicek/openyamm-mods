#!/usr/bin/env python3
"""Downloads one release of an entry, checks it as CI does, and unpacks it for a review.

    python3 tools/fetch_release.py mods/<id>.yml --version 1.0.0 --unpack /tmp/review/<id>-1.0.0 [--zip <file>]
    python3 tools/fetch_release.py mods/<id>.yml --version 1.0.0 --ref origin/<pr branch> ...

--ref reads the entry from a git ref (a pull request's branch) instead of the working tree. The ZIP is unpacked
with the registry's own safe writer into a new folder; nothing from it is executed.
"""
import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import registry_lib as lib  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("entry", help="mods/<id>.yml")
    parser.add_argument("--version", help="the release (default: the newest)")
    parser.add_argument("--ref", help="read the entry from this git ref")
    parser.add_argument("--unpack", help="a folder that does not exist yet: the mod is unpacked into it")
    parser.add_argument("--zip", help="also keep the downloaded ZIP here")
    args = parser.parse_args()

    if args.ref:
        text = subprocess.run(["git", "-C", str(lib.ROOT), "show", f"{args.ref}:{args.entry}"], check=True,
                              capture_output=True, text=True).stdout
    else:
        text = Path(args.entry).read_text(encoding="utf-8")
    entry = lib.load_entry_text(text, args.entry)
    releases = sorted(entry["releases"], key=lambda r: lib.version_key(r["version"]))
    release = releases[-1] if not args.version else next((r for r in releases if r["version"] == args.version), None)
    if release is None:
        sys.exit(f"{args.entry} has no release {args.version}")
    unpack = None
    if args.unpack:
        unpack = Path(args.unpack)
        unpack.mkdir(parents=True, exist_ok=False)
    report = lib.Report(f"{entry['id']} {release['version']}")
    result = lib.check_release(entry["id"], release, report, unpack_to=unpack, keep_zip=args.zip)
    print(report.markdown())
    if unpack and result and report.ok:
        print(f"unpacked to {unpack} (mod folder: {result['prefix'] or 'top'})")
    elif unpack:
        # A release that failed its check is never unpacked: leave no empty folder behind.
        unpack.rmdir()
        print(f"not unpacked: {entry['id']} {release['version']} failed its check")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
