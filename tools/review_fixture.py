#!/usr/bin/env python3
"""Assembles a review's fixture: one mods folder with the candidate release and the registry release of every mod it
needs, the folder every review step uses (REVIEW_AGENT.md, section 3).

    python3 tools/review_fixture.py <id> <version> --out <work>/fixture [--ref review/<number>] \\
        [--previous <work>/previous] [--zip <work>/<id>-<version>.zip]

Each release is downloaded, checked against its pinned size and SHA-256 and every rule of the registry check, and
unpacked with the registry's own writer (tools/fetch_release.py does the same for one release). The candidate's check
is printed: it is the review's package check, and a failure stops here with nothing unpacked. The fixture holds
<id>/ for the candidate, <dep>/ for each mod it requires, directly or through another required mod, or, for a
translation add-on, the mod it translates, and enabled.yml listing them with every mod after the mods it needs. The
releases are chosen together (Resolver): each the newest approved one that meets every requirement of every chosen
release at once, minimum and `below` alike, going back to an older release of an earlier choice when a later one
needs that; no fitting set stops the tool. The fixture has the layout of the game's mods folder, of `oymap mod check
--mods`, of a scenario's `mods: {fixture}` and of `tools/run_game.sh --isolated ... --mods`.

--ref reads the candidate's entry from a git ref (the pull request's branch). Every other release is an approved one:
the mods it needs and --previous (the newest earlier release of the candidate, unpacked there for the diff) come from
the working tree's mods/, which is the current main. --zip keeps the candidate's ZIP (tools/review_record.py --zip
compares it with the pin). Nothing from a ZIP is executed.
"""
import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import registry_lib as lib  # noqa: E402


def entry_at(mod_id, ref):
    """mods/<id>.yml at a git ref, or in the working tree without one; None when it is not there."""
    path = f"mods/{mod_id}.yml"
    if ref:
        result = subprocess.run(["git", "-C", str(lib.ROOT), "show", f"{ref}:{path}"], capture_output=True,
                                text=True)
        if result.returncode != 0:
            return None
        text = result.stdout
    else:
        if not lib.ROOT.joinpath(path).is_file():
            return None
        text = lib.ROOT.joinpath(path).read_text(encoding="utf-8")
    return lib.load_entry_text(text, path)


def fetch_into(mod_id, release, destination, keep_zip=None, show_report=False):
    """Downloads, checks and unpacks one release as destination/<id>/. Returns its manifest. show_report prints the
    package check's report (the candidate's: its warnings and notes are part of the review)."""
    report = lib.Report(f"{mod_id} {release['version']}")
    workdir = Path(tempfile.mkdtemp(prefix="oyreg-fixture-"))
    try:
        unpacked = workdir / "unpacked"
        unpacked.mkdir()
        result = lib.check_release(mod_id, release, report, unpack_to=unpacked, keep_zip=keep_zip)
        if result is None or not report.ok:
            if not any(destination.iterdir()):
                destination.rmdir()
            sys.exit(report.markdown() + f"\nreview_fixture: {mod_id} {release['version']} failed its check")
        if show_report:
            print(report.markdown())
        source = unpacked / result["prefix"].rstrip("/") if result["prefix"] else unpacked
        shutil.move(str(source), str(destination / mod_id))
        return result["manifest"]
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def fits(version, minimum, below):
    """Whether version is at or above minimum and, with an upper bound, below it (the game's rule)."""
    key = lib.padded_version_key(version)
    return key >= lib.padded_version_key(minimum) and (below is None or key < lib.padded_version_key(below))


def wanted(minimum, below):
    return f"{minimum} or newer" + (f" and below {below}" if below else "")


def needs(manifest):
    """The mods a manifest needs on before it: its requirements (minimum, optional upper bound), or an add-on's
    target (any version)."""
    if lib.is_translation_addon(manifest):
        return [(manifest["translation_for"], "0", None)]
    return [(r["mod"], r["version"], r.get("below")) for r in manifest.get("requires", []) or []]


class Resolver:
    """Chooses one approved release of every mod the candidate needs, directly or through other mods, so that every
    requirement of every chosen release holds at once (the game's rule for the enabled set). Each mod takes the newest
    release that fits all the constraints known so far; when a later choice brings a constraint that an earlier one
    breaks, the search goes back and tries that mod's next older fitting release. The answer does not depend on the
    order in which requirements are listed. `manifest(mod, release)` reads a release's mod.yml (downloading it once)."""

    def __init__(self, candidate, candidate_manifest, manifest, releases):
        self.candidate = candidate
        self.candidate_manifest = candidate_manifest
        self.manifest = manifest
        self.releases = releases  # mod id -> its approved releases, or None when it is not in the registry
        self.failure = None

    def constraints(self, chosen):
        """{mod: [(minimum, below, needed by)]} of every chosen release's requirements."""
        found = {}
        for mod_id, release in chosen.items():
            manifest = self.candidate_manifest if mod_id == self.candidate else self.manifest(mod_id, release)
            for dependency, minimum, below in needs(manifest):
                found.setdefault(dependency, []).append((minimum, below, mod_id))
        return found

    def fail(self, depth, text):
        if self.failure is None or depth >= self.failure[0]:
            self.failure = (depth, text)

    @staticmethod
    def described(mod_id, bounds):
        return "; ".join(f"{needer} needs {mod_id} {wanted(minimum, below)}" for minimum, below, needer in bounds)

    @staticmethod
    def fits_all(version, bounds):
        return all(fits(version, minimum, below) for minimum, below, _ in bounds)

    def solve(self, chosen):
        constraints = self.constraints(chosen)
        for mod_id, bounds in sorted(constraints.items()):
            if mod_id == self.candidate:
                self.fail(len(chosen), "a requirement cycle: " + ", ".join(needer for _, _, needer in bounds)
                          + f" needs the candidate {mod_id}")
                return None
            if mod_id in chosen and not self.fits_all(chosen[mod_id]["version"], bounds):
                self.fail(len(chosen), f"{mod_id} {chosen[mod_id]['version']} does not fit "
                          + self.described(mod_id, bounds))
                return None
        open_mods = sorted(mod_id for mod_id in constraints if mod_id not in chosen)
        if not open_mods:
            return chosen
        mod_id = open_mods[0]
        bounds = constraints[mod_id]
        releases = self.releases(mod_id)
        if releases is None:
            needers = ", ".join(sorted({needer for _, _, needer in bounds}))
            sys.exit(f"review_fixture: {needers} needs {mod_id}, which is not in the registry (admission: reject)")
        fitting = sorted((r for r in releases if self.fits_all(r["version"], bounds)),
                         key=lambda r: lib.padded_version_key(r["version"]), reverse=True)
        if not fitting:
            self.fail(len(chosen), f"no release of {mod_id} fits " + self.described(mod_id, bounds)
                      + "; the registry has " + ", ".join(r["version"] for r in releases))
            return None
        for release in fitting:
            solved = self.solve(dict(chosen, **{mod_id: release}))
            if solved is not None:
                return solved
        return None


def enabled_order(chosen, manifests):
    """Every chosen mod after the mods it needs (an add-on after the mod it translates), ties by id."""
    order = []

    def visit(mod_id, trail):
        if mod_id in order:
            return
        if mod_id in trail:
            sys.exit(f"review_fixture: a requirement cycle: {' -> '.join(trail + [mod_id])}")
        for dependency, _, _ in sorted(needs(manifests[mod_id])):
            visit(dependency, trail + [mod_id])
        order.append(mod_id)

    for mod_id in sorted(chosen):
        visit(mod_id, [])
    return order


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("id")
    parser.add_argument("version")
    parser.add_argument("--out", type=Path, required=True, help="a folder that does not exist yet")
    parser.add_argument("--ref", help="read the candidate's entry from this git ref (the pull request's branch)")
    parser.add_argument("--oymap", type=Path, help="Studio CLI for checking every compatible prior release")
    parser.add_argument("--assets", type=Path, help="asset root for Studio")
    parser.add_argument("--previous", type=Path, help="also unpack the last approved release here (a new folder)")
    parser.add_argument("--zip", type=Path, help="also keep the candidate's downloaded ZIP here")
    args = parser.parse_args()

    entry = entry_at(args.id, args.ref)
    if entry is None:
        sys.exit(f"review_fixture: no mods/{args.id}.yml" + (f" at {args.ref}" if args.ref else ""))
    release = next((r for r in entry["releases"] if r["version"] == args.version), None)
    if release is None:
        sys.exit(f"review_fixture: mods/{args.id}.yml has no release {args.version}")
    if args.previous and args.previous.exists():
        sys.exit(f"review_fixture: {args.previous} exists already")

    args.out.mkdir(parents=True, exist_ok=False)
    candidate_manifest = fetch_into(args.id, release, args.out, keep_zip=args.zip, show_report=True)

    # Every release the search reads is downloaded, checked and unpacked once, in a folder of its own; the chosen ones
    # move into the fixture.
    staging = Path(tempfile.mkdtemp(prefix="oyreg-resolve-"))
    read = {}

    def manifest(mod_id, candidate_release):
        key = (mod_id, candidate_release["version"])
        if key not in read:
            folder = staging / f"{mod_id}-{candidate_release['version']}"
            folder.mkdir()
            read[key] = (folder, fetch_into(mod_id, candidate_release, folder))
        return read[key][1]

    def releases(mod_id):
        entry = entry_at(mod_id, None)
        return None if entry is None else entry["releases"]

    try:
        resolver = Resolver(args.id, candidate_manifest, manifest, releases)
        solved = resolver.solve({args.id: release})
        if solved is None:
            shutil.rmtree(args.out, ignore_errors=True)
            sys.exit("review_fixture: no set of approved releases meets every requirement: "
                     + (resolver.failure[1] if resolver.failure else "(no reason)"))
        manifests = {args.id: candidate_manifest}
        for mod_id, chosen_release in solved.items():
            if mod_id == args.id:
                continue
            manifests[mod_id] = manifest(mod_id, chosen_release)
            shutil.move(str(read[(mod_id, chosen_release["version"])][0] / mod_id), str(args.out / mod_id))
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    chosen = {mod_id: chosen_release["version"] for mod_id, chosen_release in solved.items()}
    order = enabled_order(chosen, manifests)
    args.out.joinpath("enabled.yml").write_text("format: 1\nenabled: [" + ", ".join(order) + "]\n", encoding="utf-8")

    if "compatible_from" in candidate_manifest:
        if not args.oymap or not args.assets:
            sys.exit("review_fixture: compatible_from requires --oymap and --assets for release comparisons")
        approved = entry_at(args.id, None) or {}
        for prior in approved.get("releases", []):
            if not fits(prior["version"], candidate_manifest["compatible_from"], args.version):
                continue
            with tempfile.TemporaryDirectory(prefix="oyreg-compare-") as work:
                previous = fetch_into(args.id, prior, Path(work))
                if previous.get("save_schema") == candidate_manifest["save_schema"]:
                    print(f"Checking save compatibility with {prior['version']}", flush=True)
                    subprocess.run([args.oymap, "mod", "check", args.out / args.id, "--assets", args.assets,
                                    "--mods", args.out, "--against", Path(work) / args.id], check=True)

    if args.previous:
        approved = entry_at(args.id, None)
        earlier = [r for r in (approved or {}).get("releases", [])
                   if lib.version_key(r["version"]) < lib.version_key(args.version)]
        if earlier:
            previous = max(earlier, key=lambda r: lib.version_key(r["version"]))
            args.previous.mkdir(parents=True)
            fetch_into(args.id, previous, args.previous)
            print(f"previous release {previous['version']} in {args.previous / args.id}")
        else:
            print("no earlier approved release: the whole mod is the diff")

    print(f"fixture {args.out.resolve()}:")
    for mod_id in order:
        print(f"  {mod_id} {chosen[mod_id]}" + ("  (the candidate)" if mod_id == args.id else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
