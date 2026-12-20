#!/usr/bin/env python3
"""Adds a mod's new maps to a review's staged mount, so that `oymap audit` reads them as installed (REVIEW_AGENT.md,
section 5).

    python3 tools/review_mount.py <fixture>/<id> --check <work>/check.json --mount <work>/mount

`oymap mod stage <fixture>/<id> --assets <assets> --mount <work>/mount` writes the mod's records into the mount's
tables only; `oymap audit <map> --world <w> --mount <work>/mount` reads a map by name from the asset root and the
mount. This copies each map that `oymap mod check --json` (the --check file) lists as new into the mount where its
world keeps maps: maps/<stem>.<blv|odm> and its companions (scene files, lighting, lamps, landshade, nav, render) to
worlds/<world>/maps/, maps/<stem>.lua to worlds/<world>/events/maps/. Then it prints the audit command of each map.
Nothing from the mod is executed.
"""
import argparse
import json
import shutil
import sys
from pathlib import Path

MAP_EXTENSIONS = (".blv", ".odm")
# .model_copies.yml: the list of shipped models a map copies (Studio's pack writes it); the strict audit reads it and
# still compares each copy with the shipped faces, so a wrong list hides nothing.
COMPANION_SUFFIXES = (".scene.yml", ".lighting", ".lamps", ".landshade", ".nav", ".render", ".model_copies.yml")
WORLD_PATTERN_CHARACTERS = set("abcdefghijklmnopqrstuvwxyz0123456789_")


def new_maps(check):
    """[(world, file)] of the maps the check lists as new."""
    found = []
    for item in check.get("maps", []):
        world, name = item.get("world"), item.get("file")
        if item.get("kind") != "new":
            continue
        if not isinstance(world, str) or not world or set(world) - WORLD_PATTERN_CHARACTERS:
            raise SystemExit(f"review_mount: not a world id: {world!r}")
        if not isinstance(name, str) or "/" in name or "\\" in name or not name.lower().endswith(MAP_EXTENSIONS):
            raise SystemExit(f"review_mount: not a map file name: {name!r}")
        found.append((world, name))
    return found


def copy_map(mod, world, name, mount):
    """Copies one map and its companions into the mount. Returns the copied names."""
    stem = name.rsplit(".", 1)[0]
    source = mod / "maps"
    if not (source / name).is_file():
        raise SystemExit(f"review_mount: {mod.name} lists the new map {name}, but maps/{name} is not in it")
    copied = []
    maps = mount / "worlds" / world / "maps"
    maps.mkdir(parents=True, exist_ok=True)
    for path in sorted(source.iterdir()):
        if path.is_file() and (path.name == name or path.name in [stem + suffix for suffix in COMPANION_SUFFIXES]):
            shutil.copyfile(path, maps / path.name)
            copied.append(f"worlds/{world}/maps/{path.name}")
    script = source / f"{stem}.lua"
    if script.is_file():
        events = mount / "worlds" / world / "events" / "maps"
        events.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(script, events / script.name)
        copied.append(f"worlds/{world}/events/maps/{script.name}")
    return copied


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mod", type=Path, help="the candidate's folder in the review fixture")
    parser.add_argument("--check", type=Path, required=True, help="the output of oymap mod check --json")
    parser.add_argument("--mount", type=Path, required=True, help="the mount oymap mod stage wrote")
    args = parser.parse_args()

    if not (args.mod / "mod.yml").is_file():
        sys.exit(f"review_mount: {args.mod} holds no mod.yml")
    if not args.mount.is_dir():
        sys.exit(f"review_mount: {args.mount} is not a folder: run oymap mod stage first")
    try:
        check = json.loads(args.check.read_text(encoding="utf-8"))
    except ValueError as error:
        sys.exit(f"review_mount: {args.check} is not the JSON of oymap mod check --json: {error}")
    maps = new_maps(check)
    if not maps:
        print("the mod adds no map: nothing to audit")
        return 0
    for world, name in maps:
        for copied in copy_map(args.mod, world, name, args.mount):
            print(f"mounted {copied}")
    print("audit each new map (no errors):")
    for world, name in maps:
        print(f"  oymap audit {name} --world {world} --assets <openyamm>/assets_dev --mount {args.mount.resolve()} "
              "--strict --reach --dressing")
    return 0


if __name__ == "__main__":
    sys.exit(main())
