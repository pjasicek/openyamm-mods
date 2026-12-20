#!/usr/bin/env python3
"""Writes a review's two gameplay scenarios from the one `oymap mod check --scenario` writes (REVIEW_AGENT.md, 5).

    python3 tools/review_scenarios.py <work>/check.yml --fixture <work>/fixture --out <work>

The input is Map Studio's own output: `oymap mod check <work>/fixture/<id> --mods <work>/fixture --scenario
<work>/check.yml` writes check.yml (a new game, every map the mod adds or changes loaded, a save, its load and the
mod checked again) and check_mods/enabled.yml beside it; the scenario's `mods` names that folder as `fixture` and the
mod folders it copies in as `extra`. Every `extra` folder must be the review fixture's own folder of that mod
(tools/review_fixture.py): the Studio check and the gameplay review then read the same bytes.

<work>/review_standard.yml is the generated scenario run on the review fixture itself (`mods: {fixture: <work>/
fixture}`: every mod of its enabled.yml, in that order) with each `mods` console check replaced by one check per mod
of the fixture, so that every reviewed mod is asserted on after the new game and again after the reload.
<work>/review_maw.yml is the same under the MAW ruleset: the new game starts with `ruleset: {id: maw}`, the party is
immortal (MAW's monsters on a mod's map must not end the run early), and the ruleset is checked after the reload.

A translation add-on has no maps: pass the scenario written for the mod it translates (`oymap mod check
<work>/fixture/<target> --mods <work>/fixture --scenario <work>/check.yml`); the review fixture holds the add-on, so
the target's maps load with the add-on on and both are checked on. The add-on's own scenario loads no map and is
refused here.

Run both from the OpenYAMM checkout (each is a gameplay check of its own):

    tools/heavy.sh 6 timeout 600 ./build/game/openyamm --headless-run-scenario <work>/review_standard.yml \\
        --scenario-no-color
"""
import argparse
import copy
import sys
from pathlib import Path

import yaml


class ScenarioError(Exception):
    pass


def step_name(step):
    return next(iter(step)) if isinstance(step, dict) and step else None


def is_mods_line(step):
    return step_name(step) == "console" and isinstance(step["console"], dict) and step["console"].get("line") == "mods"


def read_yaml(path, what):
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise ScenarioError(f"{what} {path} cannot be read: {error}") from None


def enabled_list(folder, what):
    document = read_yaml(folder / "enabled.yml", what) or {}
    enabled = document.get("enabled") if isinstance(document, dict) else None
    if not isinstance(enabled, list) or not enabled or not all(isinstance(mod_id, str) for mod_id in enabled):
        raise ScenarioError(f"{folder / 'enabled.yml'} lists no mods")
    return enabled


def manifest_of(folder):
    manifest = read_yaml(folder / "mod.yml", "the mod manifest")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("id"), str):
        raise ScenarioError(f"{folder / 'mod.yml'} has no id")
    return manifest


def review_fixture_mods(fixture):
    """[(id, version, manifest)] of the review fixture's enabled.yml, in its order."""
    if not (fixture / "enabled.yml").is_file():
        raise ScenarioError(f"{fixture} has no enabled.yml: it is not a review fixture (tools/review_fixture.py)")
    mods = []
    for mod_id in enabled_list(fixture, "the review fixture's enabled.yml"):
        if not (fixture / mod_id / "mod.yml").is_file():
            raise ScenarioError(f"{fixture / 'enabled.yml'} lists {mod_id}, but {fixture / mod_id / 'mod.yml'} is "
                                "missing")
        manifest = manifest_of(fixture / mod_id)
        if manifest["id"] != mod_id:
            raise ScenarioError(f"{fixture / mod_id / 'mod.yml'} holds the id {manifest['id']}")
        mods.append((mod_id, str(manifest.get("version")), manifest))
    return mods


def studio_mods(scenario, fixture):
    """The ids of the mods Studio's scenario turns on, after checking that each of its `extra` folders is the review
    fixture's folder of that mod and that its own fixture's enabled.yml turns on exactly those."""
    mods = scenario.get("mods")
    if not isinstance(mods, dict) or not isinstance(mods.get("fixture"), str) or not isinstance(mods.get("extra"),
                                                                                                    list):
        raise ScenarioError("the scenario's mods has no fixture and extra: it is not what `oymap mod check "
                            "--scenario` writes (an older oymap?)")
    generated = Path(mods["fixture"])
    if not generated.is_absolute():
        raise ScenarioError(f"the scenario's mods fixture {generated} is not an absolute path")
    ids = []
    for folder_text in mods["extra"]:
        folder = Path(str(folder_text))
        if not folder.is_absolute() or not (folder / "mod.yml").is_file():
            raise ScenarioError(f"the scenario's extra mod folder {folder} is not an absolute path with a mod.yml")
        mod_id = manifest_of(folder)["id"]
        own = fixture / mod_id
        if folder.resolve() != own.resolve():
            raise ScenarioError(f"the Studio check read {mod_id} from {folder}, not from the review fixture's {own}: "
                                "run `oymap mod check <fixture>/<id> --mods <fixture> --scenario ...`")
        ids.append(mod_id)
    turned_on = enabled_list(generated, "the scenario's own enabled.yml")
    if sorted(turned_on) != sorted(ids):
        raise ScenarioError(f"{generated / 'enabled.yml'} turns on {', '.join(turned_on)}, but the scenario copies in "
                            f"{', '.join(ids)}")
    return ids


def checked_mod(scenario):
    scenario_id = str(scenario.get("id", ""))
    if not scenario_id.startswith("mods.check."):
        raise ScenarioError(f"the scenario's id {scenario_id!r} is not mods.check.<id>: it is not what `oymap mod "
                            "check --scenario` writes")
    return scenario_id[len("mods.check."):]


def mods_checks(mods):
    return [{"console": {"line": "mods", "expect_contains": f"{mod_id} {version}: on, content mod"}}
            for mod_id, version, _ in mods]


def review_scenario(scenario, fixture):
    """The generated scenario on the review fixture, with every mod of the fixture checked on wherever the generated
    scenario checks its mod."""
    mods = review_fixture_mods(fixture)
    covered = set(studio_mods(scenario, fixture))
    by_id = {mod_id: manifest for mod_id, _, manifest in mods}
    for mod_id, _, manifest in mods:
        target = manifest.get("translation_for")
        if mod_id not in covered and not (isinstance(target, str) and target in covered):
            raise ScenarioError(f"the review fixture holds {mod_id}, which the Studio check did not read (nor the mod "
                                "it translates)")
    checked = checked_mod(scenario)
    steps = scenario.get("steps")
    if not isinstance(steps, list):
        raise ScenarioError("the scenario has no steps")
    names = [step_name(step) for step in steps]
    if checked in by_id and isinstance(by_id[checked].get("translation_for"), str) and "load_map" not in names:
        raise ScenarioError(f"{checked} is a translation add-on and its scenario loads no map: pass the scenario of "
                            f"`oymap mod check <fixture>/{by_id[checked]['translation_for']} --mods <fixture> "
                            "--scenario ...` instead")
    if "save_game" not in names or "load_game" not in names[names.index("save_game"):]:
        raise ScenarioError("the scenario does not save and load again: it is not what `oymap mod check --scenario` "
                            "writes (an older oymap?)")
    if "new_game_flow" not in names:
        raise ScenarioError("the scenario has no new_game_flow step")
    if not any(is_mods_line(step) for step in steps[names.index("load_game"):]):
        raise ScenarioError("the scenario checks no mod after its reload")

    review = copy.deepcopy(scenario)
    review["mods"] = {"fixture": str(fixture)}
    checks = mods_checks(mods)
    review["steps"] = []
    for step in steps:
        review["steps"].extend(copy.deepcopy(checks) if is_mods_line(step) else [copy.deepcopy(step)])
    return review


def maw_variant(scenario):
    maw = copy.deepcopy(scenario)
    maw["id"] = scenario["id"] + ".maw"
    maw["title"] = str(scenario.get("title", maw["id"])) + " (MAW)"
    maw["tags"] = list(scenario.get("tags", [])) + ["maw"]
    steps = maw["steps"]
    for index, step in enumerate(steps):
        if step_name(step) == "new_game_flow":
            flow = step["new_game_flow"] if isinstance(step["new_game_flow"], dict) else {}
            step["new_game_flow"] = dict(flow, ruleset={"id": "maw"})
            steps.insert(index + 1, {"setup_shortcut": {"kind": "immortal"}})
            break
    steps.append({"assert": {"ruleset": {"id": "maw"}}})
    return maw


def write(path, header, scenario):
    text = header + yaml.safe_dump(scenario, sort_keys=False, allow_unicode=True, default_flow_style=None,
                                   width=120)
    path.write_text(text, encoding="utf-8")
    print(f"wrote {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenario", type=Path, help="the file oymap mod check --scenario wrote")
    parser.add_argument("--fixture", type=Path, required=True, help="the review fixture (tools/review_fixture.py)")
    parser.add_argument("--out", type=Path, required=True, help="the folder for the two scenarios")
    args = parser.parse_args()

    try:
        scenario = read_yaml(args.scenario, "the scenario")
        if not isinstance(scenario, dict):
            raise ScenarioError(f"{args.scenario} is not a scenario")
        standard = review_scenario(scenario, args.fixture.resolve())
        mods = review_fixture_mods(args.fixture.resolve())
    except ScenarioError as error:
        sys.exit(f"review_scenarios: {error}")
    header = (f"# Written by tools/review_scenarios.py from {args.scenario.resolve()} on the review fixture "
              f"{args.fixture.resolve()}\n")
    args.out.mkdir(parents=True, exist_ok=True)
    print("mods on: " + ", ".join(f"{mod_id} {version}" for mod_id, version, _ in mods))
    write(args.out / "review_standard.yml", header, standard)
    write(args.out / "review_maw.yml", header, maw_variant(standard))
    return 0


if __name__ == "__main__":
    sys.exit(main())
