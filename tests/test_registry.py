"""Tests of the registry tools. No network: downloads are replaced by local files.

    python3 -m unittest discover -s tests -v
"""
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import yaml

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import build_site  # noqa: E402
import check_pr  # noqa: E402
import cook_check  # noqa: E402
import publish_prepare  # noqa: E402
import registry_lib as lib  # noqa: E402
import review_fixture  # noqa: E402
import review_mount  # noqa: E402
import review_record  # noqa: E402
import review_scenarios  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
REGISTRY_SETTINGS = lib.ROOT / "registry.yml"
SITE = lib.load_settings()["site_url"]


def zip_folder(folder, destination, top_folder=True):
    """The folder as a release ZIP: one top folder named after the mod (or, top_folder=False, mod.yml at the top of
    the ZIP), files in a fixed order."""
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            inside = path.relative_to(folder).as_posix()
            archive.write(path, f"{folder.name}/{inside}" if top_folder else inside)
    data = Path(destination).read_bytes()
    return {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


class Workspace(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="oyreg-test-"))

    def tearDown(self):
        shutil.rmtree(self.temp, ignore_errors=True)

    def copy_fixture(self, relative, name=None):
        destination = self.temp / "src" / (name or Path(relative).name)
        shutil.copytree(FIXTURES / relative, destination)
        return destination

    def release(self, folder, version="1.0.0", top_folder=True):
        """A release of folder: its ZIP in the workspace and the entry's pin."""
        path = self.temp / "zips" / f"{folder.name}-{version}.zip"
        path.parent.mkdir(parents=True, exist_ok=True)
        pin = zip_folder(folder, path, top_folder)
        return path, dict(version=version, url=f"https://example.org/{folder.name}-{version}.zip", **pin)

    def check(self, folder, version="1.0.0", top_folder=True):
        path, release = self.release(folder, version, top_folder)
        report = lib.Report(folder.name)
        result = lib.check_release_zip(path, folder.name, version, report)
        return report, result, release


class TranslationAddOnTests(Workspace):
    def test_addon_without_listing_passes_and_is_derived(self):
        report, result, _ = self.check(self.copy_fixture("addons/isle_target_de"))
        self.assertEqual(report.errors, [])
        self.assertIsNone(result["listing"])
        self.assertEqual(result["languages"], ["de"])
        self.assertTrue(any("derives its listing" in note for note in report.notes))

    def test_addon_with_listing_and_picture_passes(self):
        report, result, _ = self.check(self.copy_fixture("addons/isle_target_fr"))
        self.assertEqual(report.errors, [])
        self.assertEqual(result["listing"]["tags"], ["translation"])

    def test_addon_with_gameplay_file_is_refused(self):
        folder = self.copy_fixture("addons/isle_target_de")
        (folder / "scripts").mkdir()
        (folder / "scripts" / "extra.lua").write_text("-- nothing\n", encoding="utf-8")
        report, _, _ = self.check(folder)
        self.assertTrue(any("scripts/extra.lua" in error for error in report.errors), report.errors)

    def test_addon_with_listing_picture_outside_listing_folder_is_refused(self):
        folder = self.copy_fixture("addons/isle_target_fr")
        shutil.copyfile(folder / "listing" / "preview.png", folder / "stray.png")
        report, _, _ = self.check(folder)
        self.assertTrue(any("stray.png" in error for error in report.errors), report.errors)

    def test_addon_declaring_gameplay_keys_is_refused(self):
        folder = self.copy_fixture("addons/isle_target_de")
        manifest = folder / "mod.yml"
        manifest.write_text(manifest.read_text(encoding="utf-8") + "worlds: [mm7]\nsave_schema: 1\n",
                            encoding="utf-8")
        report, _, _ = self.check(folder)
        self.assertTrue(any("cannot declare save_schema, worlds" in error for error in report.errors),
                        report.errors)

    def test_addon_without_catalogue_is_refused(self):
        folder = self.copy_fixture("addons/isle_target_de")
        shutil.rmtree(folder / "languages")
        report, _, _ = self.check(folder)
        self.assertTrue(any("needs a catalogue" in error for error in report.errors), report.errors)

    def test_addon_target_must_be_in_the_registry(self):
        report, result, release = self.check(self.copy_fixture("addons/isle_target_de"))
        meta = lib.release_metadata(release, result)
        lib.check_registry_fit("isle_target_de", meta, report, {"bloodmoon_isle"}, None)
        self.assertTrue(any("not in the registry" in error for error in report.errors))
        fit = lib.Report("fit")
        lib.check_registry_fit("isle_target_de", meta, fit, {"isle_target"}, None)
        self.assertEqual(fit.errors, [])

    def test_content_mod_still_needs_its_listing(self):
        folder = self.copy_fixture("mods/isle_target")
        (folder / "listing.yml").unlink()
        report, _, _ = self.check(folder)
        self.assertTrue(any("listing.yml is missing" in error for error in report.errors))


class ModFileRuleTests(Workspace):
    """The game's file rules (engine/ModFileRules.h): extensions, MP3 music only directly in assets/music/ and at most
    24 MiB, under cooked/ only the Android overlay's cooked textures; paths read inside the mod's folder, with or
    without the ZIP's one top folder."""

    MUSIC = "assets/music/isle_target_theme.mp3"

    def test_music_track_passes_in_both_layouts(self):
        for top_folder in (True, False):
            report, result, _ = self.check(self.copy_fixture("mods/isle_target"), top_folder=top_folder)
            self.assertEqual(report.errors, [], top_folder)
            self.assertIn(self.MUSIC, result["files"])
            self.assertEqual(result["prefix"], "isle_target/" if top_folder else "")
            shutil.rmtree(self.temp / "src")

    def test_music_track_elsewhere_is_refused(self):
        for place in ("assets/sounds/theme.mp3", "assets/music/extra/theme.mp3", "music/theme.mp3", "theme.mp3"):
            for top_folder in (True, False):
                folder = self.copy_fixture("mods/isle_target")
                target = folder / place
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(folder / self.MUSIC, target)
                report, _, _ = self.check(folder, top_folder=top_folder)
                self.assertTrue(any(place in error and ".mp3 only directly in assets/music/" in error
                                    for error in report.errors), (place, top_folder, report.errors))
                shutil.rmtree(self.temp / "src")

    def test_music_size_cap(self):
        folder = self.copy_fixture("mods/isle_target")
        (folder / self.MUSIC).write_bytes(bytes(lib.MAX_MUSIC_BYTES))
        report, _, _ = self.check(folder)
        self.assertEqual(report.errors, [])
        (folder / self.MUSIC).write_bytes(bytes(lib.MAX_MUSIC_BYTES + 1))
        report, _, _ = self.check(folder)
        self.assertEqual(len(report.errors), 1, report.errors)
        self.assertIn(f"the cap for this file is {lib.MAX_MUSIC_BYTES}", report.errors[0])

    def test_rules_match_the_game(self):
        allowed = ["mod.yml", "assets/videos/end.ogv", "assets/music/a.mp3", "ASSETS/Music/A.MP3", "maps/x.odm", "scripts/a.lua",
                   "cooked/android/assets/models/a.oytex", "Cooked/Android/Assets/a.OYTEX", "notes/readme.md",
                   "a.tar.png"]
        refused = ["assets/videos/x/end.ogv", "end.ogv", "assets/music/sub/a.mp3", "assets/a.mp3", "cooked/android/assets/a.png", "cooked/a.oytex",
                   "a.exe", "noextension", "folder.yml/file", "a.", "assets/music/a.ogg", "a.yml.zip"]
        self.assertEqual([path for path in allowed if not lib.is_allowed_mod_file(path)], [])
        self.assertEqual([path for path in refused if lib.is_allowed_mod_file(path)], [])
        self.assertEqual(lib.mod_file_size_limit("assets/music/a.MP3"), 24 * 1024 * 1024)
        self.assertEqual(lib.mod_file_size_limit("assets/videos/end.OGV"), 64 * 1024 * 1024)
        self.assertEqual(lib.mod_file_size_limit("maps/a.odm"), 256 * 1024 * 1024)


class ClientUrlTests(Workspace):
    """The game's address grammar (ModRegistry.cpp parseHttpsUrl) over the shared tests/fixtures/client_urls.json,
    the entry, the listing's links and the built index."""

    def setUp(self):
        super().setUp()
        self.urls = json.loads((FIXTURES / "client_urls.json").read_text(encoding="utf-8"))

    def test_shared_fixture(self):
        self.assertEqual([url for url in self.urls["accept"] if lib.client_url_problem(url)], [])
        self.assertEqual([url for url in self.urls["refuse"] if not lib.client_url_problem(url)], [])
        self.assertIsNone(lib.client_url_problem("https://example.org/" + "a" * (2048 - 20)))
        self.assertIsNotNone(lib.client_url_problem("https://example.org/" + "a" * (2048 - 19)))

    def test_entry_with_an_address_the_game_refuses_is_refused(self):
        release = {"version": "1.0.0", "url": "https://Example.org:8443/a.zip", "sha256": "a" * 64, "size": 100}
        with self.assertRaises(lib.RegistryError) as refused:
            lib.load_entry_text(lib.dump_entry(entry_for("isle_target", release)), "mods/isle_target.yml")
        self.assertIn("release 1.0.0: url is an address the game refuses", str(refused.exception))
        entry = entry_for("isle_target", dict(release, url="https://example.org/a.zip"))
        entry["repository"] = "https://GitHub.com/someone/isle"
        with self.assertRaises(lib.RegistryError) as refused:
            lib.load_entry_text(lib.dump_entry(entry), "mods/isle_target.yml")
        self.assertIn("repository is an address the game refuses", str(refused.exception))

    def test_listing_link_the_game_drops_is_refused(self):
        folder = self.copy_fixture("mods/isle_target")
        listing = folder / "listing.yml"
        listing.write_text(listing.read_text(encoding="utf-8") + "links:\n  source: https://example.org:8080/x\n",
                           encoding="utf-8")
        report, _, _ = self.check(folder)
        self.assertTrue(any("links.source: the game drops this address" in error for error in report.errors),
                        report.errors)

    def test_index_addresses(self):
        index = {"site": SITE, "info": {"submit": SITE, "comments": SITE + "comments.json", "stats": SITE},
                 "mods": [{"id": "isle_target", "page": SITE + "mods/isle_target/",
                           "preview": {"url": SITE + "p.png", "thumb": SITE + "t.png"}, "gallery": [],
                           "links": {}, "releases": [{"version": "1.0.0", "urls": [
                               "https://github.com/pjasicek/openyamm-mods/releases/download/x/a.zip",
                               "https://example.org:444/a.zip"]}]}]}
        problems = lib.index_url_problems(index)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("isle_target 1.0.0: download https://example.org:444/a.zip", problems[0])


class SaveCompatibilityTests(unittest.TestCase):
    def test_floor_and_declared_maps(self):
        manifest = {"api": "1.1", "version": "0.2.10", "compatible_from": "0.2.9",
                    "scripts": [{"file": "gate.lua", "map": "gate.blv"}], "map_state_revisions": {"gate.blv": 2}}
        self.assertEqual(lib.save_compatibility_problems(manifest), [])
        self.assertEqual(lib.save_compatibility_problems({**manifest, "map_state_revisions": {"gate.blv": 4294967295}}), [])
        for bad in ({"map_state_revisions": {"gate.blv": 4294967296}},
                    {"api": "1.0"}, {"compatible_from": "0.2.10"}, {"map_state_revisions": {"gate.blv": 0}},
                    {"map_state_revisions": {"else.blv": 1}}):
            self.assertTrue(lib.save_compatibility_problems({**manifest, **bad}))
        with self.assertRaises(lib.RegistryError):
            lib.safe_yaml("map_state_revisions: {gate.blv: 2, gate.blv: 1}", "mod.yml")


class LuaApiTests(Workspace):
    """mod.yml lua_api (ContentModManifest.cpp): checked as the game reads it and carried into the index."""

    def manifest_errors(self, lua_api):
        manifest = {"format": 2, "id": "isle_target", "name": "Isle Target", "version": "1.0.0", "api": "1.0",
                    "worlds": ["mm7"], "save_schema": 1, "lua_api": lua_api}
        report = lib.Report("isle_target")
        lib.check_manifest(manifest, "isle_target", "1.0.0", report)
        return [error for error in report.errors if "lua_api" in error]

    def test_valid_and_invalid_declarations(self):
        self.assertEqual(self.manifest_errors({"version": "1.0"}), [])
        self.assertEqual(self.manifest_errors({"version": "1.2", "features": {"observers": 2, "aliases": 1}}), [])
        for bad in ({"version": "1"}, {"version": "1.0.0"}, {"version": 1.0}, {"features": {"observers": 1}},
                    {"version": "1.0", "features": {"observers": 0}}, {"version": "1.0", "features": {"Obs": 1}},
                    {"version": "1.0", "features": ["observers"]}, {"version": "1.0", "extra": 1}, "1.0"):
            self.assertEqual(len(self.manifest_errors(bad)), 1, bad)

    def test_metadata(self):
        report, result, release = self.check(self.copy_fixture("mods/isle_target"))
        self.assertEqual(report.errors, [])
        self.assertEqual(lib.release_metadata(release, result)["lua_api"],
                         {"version": "1.0", "features": {"observers": 1}})
        undeclared = lib.release_metadata(release, {"manifest": {"api": "1.0"}})
        self.assertIsNone(undeclared["lua_api"])

    def test_addon_cannot_declare_it(self):
        folder = self.copy_fixture("addons/isle_target_de")
        manifest = folder / "mod.yml"
        manifest.write_text(manifest.read_text(encoding="utf-8") + 'lua_api: {version: "1.0"}\n', encoding="utf-8")
        report, _, _ = self.check(folder)
        self.assertTrue(any("cannot declare lua_api" in error for error in report.errors), report.errors)


class RegistryConflictTests(unittest.TestCase):
    """The publish's overlap gate over the whole proposed registry (build_site, registry_lib.registry_conflicts)."""

    @staticmethod
    def meta(sha, version, items, maps=()):
        return {"sha256": sha * 64, "version": version, "id_ranges": {"items": items}, "map_numbers": list(maps)}

    def test_new_overlaps_block_and_published_ones_warn(self):
        published = {"a" * 64, "b" * 64}
        registry = {"isle_a": [self.meta("a", "1.0.0", [100, 199])],
                    "isle_b": [self.meta("b", "1.0.0", [150, 160])]}
        new, old = lib.registry_conflicts(registry, published)
        self.assertEqual(new, [])
        self.assertEqual(len(old), 2)
        # A new release overlapping a published one: blocked, both ways round.
        registry["isle_c"] = [self.meta("c", "1.0.0", [190, 210])]
        new, old = lib.registry_conflicts(registry, published)
        self.assertEqual(len(old), 2)
        self.assertTrue(any(line.startswith("isle_c 1.0.0: idRanges.items 190-210 overlaps isle_a") for line in new),
                        new)
        self.assertTrue(any(line.startswith("isle_a 1.0.0: idRanges.items 100-199 overlaps isle_c") for line in new),
                        new)
        # Two new submissions that overlap each other (concurrent pull requests, both merged).
        new, _ = lib.registry_conflicts({"isle_d": [self.meta("d", "1.0.0", [500, 599])],
                                         "isle_e": [self.meta("e", "1.0.0", [550, 650])]}, set())
        self.assertEqual(len(new), 2)

    def test_accepted_overlap_covers_its_two_mods_and_numbers_only(self):
        with tempfile.TemporaryDirectory() as folder:
            exempt = Path(folder) / "exempt.yml"
            exempt.write_text("accepted_overlaps:\n  - {mods: [isle_b, isle_a], ranges: {items: [150, 160]}}\n",
                              encoding="utf-8")
            with mock.patch.object(lib, "REVIEW_EXEMPT", exempt):
                registry = {"isle_a": [self.meta("a", "1.0.0", [100, 199])],
                            "isle_b": [self.meta("b", "1.0.0", [150, 160])]}
                self.assertEqual(lib.registry_conflicts(registry, set()), ([], []))
                registry["isle_b"] = [self.meta("b", "1.0.0", [150, 161])]
                self.assertEqual(len(lib.registry_conflicts(registry, set())[0]), 2)
                registry["isle_c"] = [self.meta("c", "1.0.0", [155, 156])]
                registry["isle_b"] = [self.meta("b", "1.0.0", [150, 160])]
                self.assertEqual(len(lib.registry_conflicts(registry, set())[0]), 4)

    def test_site_shows_upper_bounds(self):
        self.assertEqual(build_site.requirement_text({"mod": "isle_target", "version": "1.0.1", "below": "2"}),
                         "isle_target 1.0.1 or newer, below 2")
        self.assertEqual(build_site.requirement_text({"mod": "isle_target", "version": "1.0.1"}),
                         "isle_target 1.0.1 or newer")


class MetadataAndAllocationTests(Workspace):
    def target_meta(self, folder=None, version="1.0.0"):
        report, result, release = self.check(folder or self.copy_fixture("mods/isle_target"), version)
        self.assertEqual(report.errors, [])
        return lib.release_metadata(release, result)

    def test_metadata_reads_ranges_and_map_numbers(self):
        meta = self.target_meta()
        self.assertEqual(meta["map_numbers"], [20010, 20011])
        self.assertEqual(meta["id_ranges"]["maps"], [20010, 20019])
        self.assertEqual(meta["id_ranges"]["placed_monster_names"], [3001, 3009])
        self.assertNotIn("monster_names", meta["id_ranges"])
        self.assertEqual(meta["worlds"], ["mm7"])

    def test_allocations_and_overlaps(self):
        meta = self.target_meta()
        allocations = lib.build_allocations({"isle_target": [meta]})
        self.assertEqual(allocations["isle_target"]["maps"], [20010, 20011])
        self.assertEqual(allocations["isle_target"]["ranges"]["items"], [[23200, 23299]])
        # The mod's own published numbers never conflict with its next release.
        self.assertEqual(lib.allocation_conflicts("isle_target", meta, allocations), [])

        neighbour = dict(meta, id_ranges={"items": [23250, 23260], "npcs": [7001, 7002]}, map_numbers=[])
        problems = lib.allocation_conflicts("neighbour", neighbour, allocations)
        self.assertEqual(len(problems), 1)
        self.assertIn("idRanges.items 23250-23260 overlaps isle_target", problems[0])

        same_map = dict(meta, id_ranges={}, map_numbers=[20011])
        self.assertTrue(any("isle_target's map numbers" in p
                            for p in lib.allocation_conflicts("neighbour", same_map, allocations)))
        in_range = dict(meta, id_ranges={}, map_numbers=[20015])
        self.assertTrue(any("maps range 20010-20019" in p
                            for p in lib.allocation_conflicts("neighbour", in_range, allocations)))
        holds = dict(meta, id_ranges={"maps": [20000, 20010]}, map_numbers=[])
        self.assertTrue(any("holds isle_target's map numbers 20010" in p
                            for p in lib.allocation_conflicts("neighbour", holds, allocations)))
        apart = dict(meta, id_ranges={"items": [23300, 23399], "maps": [20020, 20029]}, map_numbers=[20020])
        self.assertEqual(lib.allocation_conflicts("neighbour", apart, allocations), [])

    def test_allocations_keep_every_release_range(self):
        old = self.target_meta()
        new = dict(old, version="1.1.0", id_ranges=dict(old["id_ranges"], items=[23300, 23349]))
        allocations = lib.build_allocations({"isle_target": [new, old]})
        self.assertEqual(allocations["isle_target"]["ranges"]["items"], [[23200, 23299], [23300, 23349]])
        self.assertEqual(allocations["isle_target"]["releases"], ["1.0.0", "1.1.0"])

    def test_registry_fit_refuses_overlap(self):
        meta = self.target_meta()
        report = lib.Report("fit")
        lib.check_registry_fit("other", meta, report, set(), lib.build_allocations({"isle_target": [meta]}))
        self.assertTrue(report.errors)


class RequirementBoundTests(unittest.TestCase):
    def manifest(self, requirement):
        return {"format": 2, "id": "isle_trader", "name": "Isle Trader", "version": "1.0.0", "worlds": ["mm7"],
                "save_schema": 1, "requires": [requirement]}

    def errors(self, requirement):
        report = lib.Report("isle_trader")
        lib.check_manifest(self.manifest(requirement), "isle_trader", "1.0.0", report)
        return [error for error in report.errors if "requires" in error]

    def test_an_upper_bound_above_the_minimum_passes_and_reaches_the_index(self):
        requirement = {"mod": "isle_target", "version": "1.0.1", "below": "2"}
        self.assertEqual(self.errors(requirement), [])
        metadata = lib.release_metadata({"version": "1.0.0", "sha256": "0" * 64, "size": 1},
                                        {"manifest": self.manifest(requirement)})
        self.assertEqual(metadata["requires"], [requirement])

    def test_an_upper_bound_at_or_under_the_minimum_is_refused(self):
        for below in ("1.0.1", "1.0", "1.0.1.4", 2):
            self.assertEqual(len(self.errors({"mod": "isle_target", "version": "1.0.1", "below": below})), 1, below)


class IndexLimitTests(unittest.TestCase):
    def index(self, mods=1, releases=1):
        release = {"version": "1.0.0", "worlds": ["mm7"], "requires": [], "urls": ["https://a/", "https://b/"]}
        return {"mods": [{"id": f"m{n}", "gallery": [], "adds": [], "tags": ["map"],
                          "releases": [release] * releases} for n in range(mods)]}

    def test_within_limits(self):
        self.assertEqual(lib.index_limit_problems(self.index(), 1000), ([], []))

    def test_warns_from_three_quarters(self):
        errors, warnings = lib.index_limit_problems(self.index(releases=192), 3 * 1024 * 1024 + 1)
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 2)

    def test_refuses_past_a_limit(self):
        errors, _ = lib.index_limit_problems(self.index(releases=257), 4 * 1024 * 1024 + 1)
        self.assertEqual(len(errors), 2)
        self.assertIn("refuses an index over 4194304", errors[0])
        self.assertIn("m0: the number of releases is 257", errors[1])


def entry_for(mod_id, *releases):
    return {"id": mod_id, "contact": "github:tests", "repository": f"https://example.org/{mod_id}",
            "releases": list(releases)}


class BuildTests(Workspace):
    """The site build over local ZIPs: a derived add-on listing, the cache, the published images."""

    def setUp(self):
        super().setUp()
        self.zips = {}
        target_zip, self.target = self.release(self.copy_fixture("mods/isle_target"))
        addon_zip, self.addon = self.release(self.copy_fixture("addons/isle_target_de"))
        listed_zip, self.listed = self.release(self.copy_fixture("addons/isle_target_fr"))
        self.zips = {self.target["sha256"]: target_zip, self.addon["sha256"]: addon_zip,
                     self.listed["sha256"]: listed_zip}
        self.entries = [entry_for("isle_target", self.target), entry_for("isle_target_de", self.addon),
                        entry_for("isle_target_fr", self.listed)]
        self.reads = []

    def fake_read_release(self, entry, release, mirror, images):
        self.reads.append((entry["id"], release["version"]))
        if release["sha256"] not in self.zips:
            raise lib.RegistryError(f"{release['url']}: HTTP 404")
        report = lib.Report(entry["id"])
        result = lib.check_release_zip(self.zips[release["sha256"]], entry["id"], release["version"], report,
                                       images=images)
        if not report.ok:
            raise lib.RegistryError("; ".join(report.errors))
        return result

    def build(self, out, cache, download):
        builder = build_site.Builder(lib.load_settings(), {"mods": {}}, cache, out)
        with mock.patch.object(build_site, "read_release", self.fake_read_release), \
                mock.patch.object(lib, "download", download):
            mods, metadata = builder.build_all(self.entries)
        return builder, mods, metadata

    @staticmethod
    def offline(url, destination, max_bytes=0):
        raise lib.RegistryError(f"offline: {url}")

    def test_build_derives_the_addon_listing_and_validates(self):
        out = self.temp / "out"
        builder, mods, metadata = self.build(out, {}, self.offline)
        by_id = {mod["id"]: mod for mod in mods}
        self.assertEqual([mod["id"] for mod in mods], ["isle_target", "isle_target_de", "isle_target_fr"])
        derived = by_id["isle_target_de"]
        self.assertEqual(derived["summary"], "German translation of Isle Target")
        self.assertEqual(derived["tags"], ["translation"])
        self.assertEqual(derived["adds"], ["German text for Isle Target"])
        self.assertEqual(derived["releases"][0]["translation_for"], "isle_target")
        self.assertEqual(derived["releases"][0]["worlds"], [])
        self.assertEqual(derived["releases"][0]["save_schema"], None)
        self.assertTrue((out / "images/isle_target_de/1.0.0/preview.png").is_file())
        self.assertEqual((out / "images/isle_target_de/1.0.0/preview.png").read_bytes(),
                         (out / "images/isle_target/1.0.0/preview.png").read_bytes())
        self.assertEqual(by_id["isle_target_fr"]["summary"],
                         "Isle Target in French: every map name and line of text.")
        index = {"format": 1, "name": "t", "generated": "now", "site": SITE,
                 "info": {"privacy": "p", "submit": SITE, "comments": SITE, "stats": SITE}, "mods": mods}
        self.assertEqual(lib.schema_errors(index, lib.load_schema("index.schema.json")), [])
        self.assertEqual(lib.index_limit_problems(index, len(build_site.index_bytes(index)))[0], [])
        allocations = lib.build_allocations(metadata)
        # Every mod is listed with its published releases; only the content mod has numbers.
        self.assertEqual(sorted(allocations), ["isle_target", "isle_target_de", "isle_target_fr"])
        self.assertEqual(allocations["isle_target_de"], {"ranges": {}, "maps": [], "releases": ["1.0.0"]})
        self.assertIn("preview.png", builder.used[self.target["sha256"]]["images"])
        # The release's Lua contract reaches the index; an add-on has none.
        self.assertEqual(by_id["isle_target"]["releases"][0]["lua_api"], {"version": "1.0",
                                                                          "features": {"observers": 1}})
        self.assertIsNone(derived["releases"][0]["lua_api"])
        self.assertEqual(lib.index_url_problems(index), [])

    def test_second_build_reads_no_zip(self):
        first_out = self.temp / "first"
        builder, first_mods, _ = self.build(first_out, {}, self.offline)
        cache = json.loads(json.dumps(lib.release_cache_document(builder.used)))["releases"]

        def from_site(url, destination, max_bytes=0):
            self.assertTrue(url.startswith(SITE))
            source = first_out / url[len(SITE):]
            if not source.is_file():
                raise lib.RegistryError(f"HTTP 404 {url}")
            shutil.copyfile(source, destination)
            data = source.read_bytes()
            return hashlib.sha256(data).hexdigest(), len(data), url

        self.reads.clear()
        second_out = self.temp / "second"
        second, mods, _ = self.build(second_out, cache, from_site)
        self.assertEqual(self.reads, [])
        self.assertEqual(mods, first_mods)
        self.assertEqual(lib.release_cache_document(second.used)["releases"], cache)
        self.assertEqual((second_out / "images/isle_target/1.0.0/preview.png").read_bytes(),
                         (first_out / "images/isle_target/1.0.0/preview.png").read_bytes())

    def test_unreachable_cached_release_does_not_stop_the_build(self):
        builder, _, _ = self.build(self.temp / "first", {}, self.offline)
        cache = dict(builder.used)
        old = dict(self.target, version="0.9.0", sha256="0" * 64, url="https://gone.example.org/old.zip")
        cache[old["sha256"]] = dict(cache[self.target["sha256"]], version="0.9.0", sha256=old["sha256"])
        cache[old["sha256"]].pop("images", None)
        self.entries[0] = entry_for("isle_target", old, self.target)
        self.reads.clear()
        _, mods, _ = self.build(self.temp / "second", cache, self.offline)
        # Only the newest release is read again (its images, the site being offline here); 0.9.0 never.
        self.assertNotIn(("isle_target", "0.9.0"), self.reads)
        self.assertEqual([r["version"] for r in mods[0]["releases"]], ["1.0.0", "0.9.0"])

    def test_uncached_unreachable_release_stops_the_build(self):
        old = dict(self.target, version="0.9.0", sha256="0" * 64)
        self.entries[0] = entry_for("isle_target", old, self.target)
        with self.assertRaises(lib.RegistryError):
            self.build(self.temp / "out", {}, self.offline)


class RecordWorkspace(Workspace):
    """A temporary registry with one entry (isle_target 1.0.0) and an OpenYAMM checkout for tools/review_record.py."""

    def setUp(self):
        super().setUp()
        self.registry = self.temp / "registry"
        shutil.copytree(lib.ROOT / "schema", self.registry / "schema")
        (self.registry / "mods").mkdir()
        self.target_zip, self.target = self.release(self.copy_fixture("mods/isle_target"))
        (self.registry / "mods" / "isle_target.yml").write_text(
            lib.dump_entry(entry_for("isle_target", self.target)), encoding="utf-8")
        self.openyamm = self.temp / "openyamm"
        contract = self.openyamm / "game" / "events" / "ModLuaApi.yml"
        contract.parent.mkdir(parents=True)
        contract.write_text('api: "1.0"\nfeatures:\n  - {name: observers, revision: 1}\nentries: []\n',
                            encoding="utf-8")
        oymap = self.openyamm / "openyamm-studio" / "build" / "oymap"
        oymap.parent.mkdir(parents=True)
        oymap.write_bytes(b"oymap")
        for command in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm",
                                                       "x"]):
            subprocess.run(["git", "-C", str(self.openyamm), *command], check=True, capture_output=True)
        self.patches = [mock.patch.object(lib, "ROOT", self.registry),
                        mock.patch.object(lib, "REVIEWS", self.registry / "reviews"),
                        mock.patch.object(lib, "REVIEW_EXEMPT", self.registry / "reviews" / "exempt.yml")]
        for patch in self.patches:
            patch.start()
        self.addCleanup(lambda: [patch.stop() for patch in self.patches])

    def run_tool(self, *extra, results="pass"):
        arguments = ["review_record.py", "isle_target", "1.0.0", "--openyamm", str(self.openyamm),
                     "--package-check", "pass", "--studio-check", "pass", "--standard", "pass", "--maw", results,
                     "--save-load", "pass", "--lua-read", "none", "--reviewer", "agent:test for github:tests",
                     "--date", "2026-12-20", "--scenarios", "2", *extra]
        with mock.patch.object(sys, "argv", arguments), redirect_stdout(io.StringIO()):
            return review_record.main()


class ReviewRecordTests(RecordWorkspace):
    def test_written_record_satisfies_the_publish_gate(self):
        entries = [entry_for("isle_target", self.target)]
        self.assertEqual(len(lib.missing_reviews(entries)), 1)
        self.assertEqual(self.run_tool(), 0)
        record = lib.safe_yaml((self.registry / "reviews/isle_target/1.0.0.yml").read_text(encoding="utf-8"), "r")
        self.assertEqual(record["sha256"], self.target["sha256"])
        self.assertEqual(record["lua_api"]["api"], "1.0")
        self.assertEqual(record["lua_api"]["features"], {"observers": 1})
        self.assertFalse(record["game"]["modified"])
        self.assertEqual(record["studio"]["oymap_sha256"], hashlib.sha256(b"oymap").hexdigest())
        self.assertEqual(lib.missing_reviews(entries), [])

    def test_failed_result_does_not_approve(self):
        self.assertEqual(self.run_tool(results="fail"), 1)
        problems = lib.missing_reviews([entry_for("isle_target", self.target)])
        self.assertTrue(any("gameplay.maw" in problem for problem in problems), problems)

    def test_owner_accepts_audit_errors_as_known_issues(self):
        entries = [entry_for("isle_target", self.target)]
        # Without the owner and the issues there is no record: the schema refuses it.
        with self.assertRaises(SystemExit):
            self.run_tool("--studio-check", "accepted")
        self.assertEqual(self.run_tool("--studio-check", "accepted", "--accepted-by", "github:tests",
                                       "--known-issue", "isle.odm: 3 props over an edge"), 0)
        self.assertEqual(lib.missing_reviews(entries), [])
        # Only the Studio check can be accepted so, and a pass names no known issues.
        path = self.registry / "reviews/isle_target/1.0.0.yml"
        record = lib.safe_yaml(path.read_text(encoding="utf-8"), "r")
        record["results"]["package_check"]["result"] = "accepted"
        self.assertTrue(lib.schema_errors(record, lib.load_schema("review.schema.json")))
        record["results"]["package_check"]["result"] = "pass"
        record["results"]["studio_check"]["result"] = "pass"
        self.assertTrue(lib.schema_errors(record, lib.load_schema("review.schema.json")))

    def test_record_of_another_zip_does_not_approve(self):
        self.assertEqual(self.run_tool(), 0)
        other = dict(self.target, sha256="1" * 64)
        problems = lib.missing_reviews([entry_for("isle_target", other)])
        self.assertTrue(any("another ZIP" in problem for problem in problems), problems)

    def test_addon_record_names_the_release_it_translates(self):
        addon = self.copy_fixture("addons/isle_target_de")
        _, release = self.release(addon)
        (self.registry / "mods" / "isle_target_de.yml").write_text(
            lib.dump_entry(entry_for("isle_target_de", release)), encoding="utf-8")
        fixture = self.temp / "fixture"
        shutil.copytree(self.temp / "src" / "isle_target", fixture / "isle_target")
        shutil.copytree(addon, fixture / "isle_target_de")
        arguments = ["review_record.py", "isle_target_de", "1.0.0", "--openyamm", str(self.openyamm), "--fixture",
                     str(fixture), "--package-check", "pass", "--studio-check", "pass", "--standard", "pass",
                     "--maw", "pass", "--save-load", "pass", "--lua-read", "none", "--reviewer",
                     "agent:test for github:tests"]
        with mock.patch.object(sys, "argv", arguments), redirect_stdout(io.StringIO()):
            self.assertEqual(review_record.main(), 0)
        record = lib.safe_yaml((self.registry / "reviews/isle_target_de/1.0.0.yml").read_text(encoding="utf-8"), "r")
        self.assertEqual(record["dependencies"],
                         [{"mod": "isle_target", "version": "1.0.0", "sha256": self.target["sha256"], "direct": True}])

    def test_record_names_transitive_dependencies(self):
        # isle_shop needs isle_trader, which needs isle_target: the record names both, in the order the game turns
        # them on.
        fixture = self.temp / "fixture"
        shutil.copytree(self.temp / "src" / "isle_target", fixture / "isle_target")
        pins = {"isle_target": self.target}
        for mod_id, needed in (("isle_trader", "isle_target"), ("isle_shop", "isle_trader")):
            folder = fixture / mod_id
            folder.mkdir()
            (folder / "mod.yml").write_text(f'format: 2\nid: {mod_id}\nversion: "1.0.0"\nrequires:\n'
                                            f'  - {{mod: {needed}, version: "1.0.0"}}\n', encoding="utf-8")
            pins[mod_id] = dict(self.target, sha256=hashlib.sha256(mod_id.encode()).hexdigest(),
                                url=f"https://example.org/{mod_id}.zip")
            (self.registry / "mods" / f"{mod_id}.yml").write_text(lib.dump_entry(entry_for(mod_id, pins[mod_id])),
                                                                  encoding="utf-8")
        (fixture / "enabled.yml").write_text("format: 1\nenabled: [isle_target, isle_trader, isle_shop]\n",
                                             encoding="utf-8")
        self.assertEqual(review_record.dependencies(fixture, "isle_shop"),
                         [{"mod": "isle_target", "version": "1.0.0", "sha256": self.target["sha256"],
                           "direct": False},
                          {"mod": "isle_trader", "version": "1.0.0", "sha256": pins["isle_trader"]["sha256"],
                           "direct": True}])

    def test_exempt_release_needs_no_record(self):
        exempt = self.registry / "reviews" / "exempt.yml"
        exempt.parent.mkdir(parents=True)
        exempt.write_text(f"releases:\n  - {{mod: isle_target, version: \"1.0.0\", sha256: {self.target['sha256']}}}\n",
                          encoding="utf-8")
        self.assertEqual(lib.missing_reviews([entry_for("isle_target", self.target)]), [])


class PublishGateTests(RecordWorkspace):
    """tools/publish_prepare.py checks the review records before its first public write (mirror, discussion)."""

    class Wrote(Exception):
        pass

    def run_prepare(self):
        shutil.copyfile(REGISTRY_SETTINGS, self.registry / "registry.yml")
        calls = []

        def github(*args, **kwargs):
            calls.append(args)
            raise self.Wrote("GitHub reached")

        arguments = ["publish_prepare.py", "--state", str(self.temp / "state.json")]
        with mock.patch.object(sys, "argv", arguments), \
                mock.patch.multiple(publish_prepare.api, gh=github, rest=github, rest_or_none=github,
                                    graphql=github), redirect_stdout(io.StringIO()):
            try:
                publish_prepare.main()
            except (lib.RegistryError, self.Wrote) as stopped:
                return stopped, calls
        return None, calls

    def test_unreviewed_release_stops_before_github(self):
        stopped, calls = self.run_prepare()
        self.assertIsInstance(stopped, lib.RegistryError)
        self.assertIn("isle_target 1.0.0: no review record", str(stopped))
        self.assertEqual(calls, [])

    def test_reviewed_release_goes_on_to_mirror(self):
        self.assertEqual(self.run_tool(), 0)
        stopped, calls = self.run_prepare()
        self.assertIsInstance(stopped, self.Wrote)
        self.assertEqual(len(calls), 1)

    def test_pending_record_is_allowed_on_a_pull_request_only(self):
        entries = [entry_for("isle_target", self.target)]
        self.assertEqual(lib.missing_reviews(entries, allow_pending=True), [])
        self.assertEqual(len(lib.missing_reviews(entries)), 1)
        # A record that is there must approve its release, pending or not.
        self.assertEqual(self.run_tool(results="fail"), 1)
        self.assertEqual(len(lib.missing_reviews(entries, allow_pending=True)), 1)


class CheckPrTests(RecordWorkspace):
    """The pull request check on a pull request that carries its review record (REVIEW_AGENT.md, section 8)."""

    def setUp(self):
        super().setUp()
        self.zip_path = self.target_zip
        shutil.copyfile(REGISTRY_SETTINGS, self.registry / "registry.yml")
        entry = self.registry / "mods" / "isle_target.yml"
        entry_text = entry.read_text(encoding="utf-8")
        entry.unlink()
        (self.registry / "mods" / ".gitkeep").write_text("", encoding="utf-8")
        self.git("init", "-q")
        self.commit("the registry before the pull request")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        entry.write_text(entry_text, encoding="utf-8")

    def git(self, *command):
        subprocess.run(["git", "-C", str(self.registry), "-c", "user.name=t", "-c", "user.email=t@t", *command],
                       check=True, capture_output=True)

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)

    def local_download(self, url, destination, max_bytes=0):
        source = getattr(self, "zips", {}).get(url, self.zip_path)
        shutil.copyfile(source, destination)
        data = Path(destination).read_bytes()
        return hashlib.sha256(data).hexdigest(), len(data), url

    def run_check(self):
        output = io.StringIO()
        with mock.patch.object(sys, "argv", ["check_pr.py", "--base", "origin/main"]), \
                mock.patch.object(lib, "download", self.local_download), \
                mock.patch.object(lib, "fetch_json", lambda url, max_bytes: None), \
                mock.patch.object(check_pr, "check_schema_sync", lambda report: None), \
                mock.patch.object(check_pr, "context", check_pr.Context()), redirect_stdout(output):
            status = check_pr.main()
        return status, output.getvalue()

    def test_release_without_a_record_passes_with_a_note(self):
        self.commit("the bot's pull request")
        status, text = self.run_check()
        self.assertEqual(status, 0, text)
        self.assertIn("no review record yet", text)

    def test_release_with_its_record_passes(self):
        self.assertEqual(self.run_tool(), 0)
        self.commit("the pull request with the review record")
        status, text = self.run_check()
        self.assertEqual(status, 0, text)
        self.assertIn("the review record of isle\\_target 1.0.0 matches its release", text)
        self.assertNotIn("no review record yet", text)

    def test_concurrent_submission_overlapping_a_merged_one_fails(self):
        # isle_target is merged into main but not published yet (allocations.json does not list it); a second pull
        # request, checked after main was merged into it, adds isle_rival with the same numbers.
        self.assertEqual(self.run_tool(), 0)
        self.commit("isle_target merged with its record")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        rival = self.copy_fixture("mods/isle_target", "isle_rival")
        manifest = rival / "mod.yml"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace("id: isle_target", "id: isle_rival"),
                            encoding="utf-8")
        rival_zip, rival_release = self.release(rival)
        self.zips = {self.target["url"]: self.target_zip, rival_release["url"]: rival_zip}
        (self.registry / "mods" / "isle_rival.yml").write_text(lib.dump_entry(entry_for("isle_rival", rival_release)),
                                                               encoding="utf-8")
        self.commit("the rival's pull request")
        status, text = self.run_check()
        self.assertEqual(status, 1, text)
        self.assertIn("overlaps isle\\_target", text)
        self.assertIn("isle\\_target 1.0.0 (in the registry, not published yet)", text)

    def test_record_with_a_failed_result_fails_the_check(self):
        self.assertEqual(self.run_tool(results="fail"), 1)
        self.commit("the pull request with a failed review")
        status, text = self.run_check()
        self.assertEqual(status, 1, text)
        self.assertIn("not every result passed", text)


def cooked_texture(codec):
    """The header of a cooked texture (tools/cook_check.py): version 3, one level, source hash 7."""
    return struct.pack("<15Q", cook_check.MAGIC, cook_check.VERSION, codec, 0, 0, 4, 4, 1, 7, 0, 0, 0, 0, 0, 0)


class CookRuleTests(Workspace):
    """A half cook is refused, except in a release approved before the rule (reviews/exempt.yml)."""

    def half_cooked(self):
        folder = self.copy_fixture("mods/isle_target")
        texture = folder / "assets" / "models" / "textures" / "a.oytex"
        texture.parent.mkdir(parents=True)
        texture.write_bytes(cooked_texture(1))
        return folder

    def test_half_cook_is_refused(self):
        report, _, _ = self.check(self.half_cooked())
        self.assertEqual(len(report.errors), 1, report.errors)
        self.assertIn("no Android counterpart", report.errors[0])

    def test_both_profiles_pass(self):
        folder = self.half_cooked()
        overlay = folder / "cooked" / "android" / "assets" / "models" / "textures" / "a.oytex"
        overlay.parent.mkdir(parents=True)
        overlay.write_bytes(cooked_texture(4))
        report, _, _ = self.check(folder)
        self.assertEqual(report.errors, [])

    def test_map_faces_use_matching_x4_and_x2_cooks(self):
        def surface(codec, size, levels, source=7):
            return struct.pack("<15Q", cook_check.MAGIC, cook_check.VERSION, codec, 1, 0,
                               size, size, levels, source, 0, 0, 0, 0, 0, 0)

        folder = self.copy_fixture("mods/isle_target")
        desktop = folder / "assets/textures_x4/isle_wall.oytex"
        mobile = folder / "cooked/android/assets/textures_x2/isle_wall.oytex"
        desktop.parent.mkdir(parents=True)
        mobile.parent.mkdir(parents=True)
        desktop.write_bytes(surface(1, 256, 9))
        mobile.write_bytes(surface(9, 128, 8))
        self.assertEqual(self.check(folder)[0].errors, [])
        for bad in (surface(9, 256, 9), surface(4, 128, 8), surface(9, 128, 4), surface(9, 128, 8, 8)):
            mobile.write_bytes(bad)
            self.assertTrue(self.check(folder)[0].errors)
        mobile.unlink()
        self.assertIn("textures_x2/isle_wall.oytex", self.check(folder)[0].errors[0])
        wrong = mobile.parent.with_name("textures_x4") / mobile.name
        wrong.parent.mkdir()
        wrong.write_bytes(surface(9, 128, 8))
        self.assertTrue(self.check(folder)[0].errors)

    def test_release_approved_before_the_rule_is_read_with_a_warning(self):
        path, release = self.release(self.half_cooked())
        report = lib.Report("isle_target")
        unpacked = self.temp / "unpacked"
        unpacked.mkdir()
        result = lib.check_release_zip(path, "isle_target", "1.0.0", report, unpack_to=unpacked,
                                       before_cook_rule=True)
        self.assertEqual(report.errors, [])
        self.assertEqual(len(report.warnings), 1, report.warnings)
        self.assertIn("approved before the cook rule", report.warnings[0])
        self.assertIn("1 cook refusals", report.warnings[0])
        self.assertTrue((unpacked / "isle_target" / "mod.yml").is_file())
        self.assertIsNotNone(result)

    def test_exemptions_are_read_by_sha256(self):
        exempt = self.temp / "exempt.yml"
        exempt.write_text("releases: []\nbefore_cook_rule:\n"
                          f"  - {{mod: isle_target, version: \"1.0.0\", sha256: {'a' * 64}}}\n", encoding="utf-8")
        with mock.patch.object(lib, "REVIEW_EXEMPT", exempt):
            self.assertEqual(lib.load_cook_exemptions(), {"a" * 64})
        with mock.patch.object(lib, "REVIEW_EXEMPT", self.temp / "none.yml"):
            self.assertEqual(lib.load_cook_exemptions(), set())


class ReviewFixtureTests(Workspace):
    """tools/review_fixture.py over local ZIPs: the candidate, what it needs, enabled.yml, the earlier release."""

    def setUp(self):
        super().setUp()
        self.registry = self.temp / "registry"
        shutil.copytree(lib.ROOT / "schema", self.registry / "schema")
        (self.registry / "mods").mkdir()
        self.zips = {}
        patches = [mock.patch.object(lib, "ROOT", self.registry),
                   mock.patch.object(lib, "REVIEWS", self.registry / "reviews"),
                   mock.patch.object(lib, "REVIEW_EXEMPT", self.registry / "reviews" / "exempt.yml"),
                   mock.patch.object(lib, "download", self.local_download)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def local_download(self, url, destination, max_bytes=0):
        if url not in self.zips:
            raise lib.RegistryError(f"{url}: HTTP 404")
        shutil.copyfile(self.zips[url], destination)
        data = Path(destination).read_bytes()
        return hashlib.sha256(data).hexdigest(), len(data), url

    def publish(self, folder, *versions):
        """Releases of folder in the temporary registry's mods/<id>.yml, each a ZIP of its own."""
        releases = []
        for version in versions:
            manifest = folder / "mod.yml"
            manifest.write_text(re.sub(r'version: "[0-9.]+"', f'version: "{version}"',
                                       manifest.read_text(encoding="utf-8"), count=1), encoding="utf-8")
            path, release = self.release(folder, version)
            self.zips[release["url"]] = path
            releases.append(release)
        (self.registry / "mods" / f"{folder.name}.yml").write_text(
            lib.dump_entry(entry_for(folder.name, *releases)), encoding="utf-8")
        return releases

    def dependent(self):
        folder = self.copy_fixture("mods/isle_target", "isle_trader")
        manifest = folder / "mod.yml"
        text = manifest.read_text(encoding="utf-8").replace("id: isle_target", "id: isle_trader")
        text = text.replace("worlds: [mm7]", 'worlds: [mm7]\nrequires:\n  - {mod: isle_target, version: "1.0.1"}')
        manifest.write_text(text, encoding="utf-8")
        return folder

    def run_tool(self, *arguments):
        output = io.StringIO()
        with mock.patch.object(sys, "argv", ["review_fixture.py", *arguments]), redirect_stdout(output):
            status = review_fixture.main()
        return status, output.getvalue()

    def test_an_upper_bound_picks_the_newest_release_below_it(self):
        self.publish(self.copy_fixture("mods/isle_target"), "1.0.0", "1.0.1", "1.2.0")
        folder = self.dependent()
        manifest = folder / "mod.yml"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace(
            '{mod: isle_target, version: "1.0.1"}', '{mod: isle_target, version: "1.0.1", below: "1.2"}'),
            encoding="utf-8")
        self.publish(folder, "1.0.0")
        out = self.temp / "fixture"
        status, text = self.run_tool("isle_trader", "1.0.0", "--out", str(out))
        self.assertEqual(status, 0, text)
        self.assertIn('version: "1.0.1"', (out / "isle_target" / "mod.yml").read_text(encoding="utf-8"))

    def test_candidate_with_its_requirement_and_the_earlier_release(self):
        self.publish(self.copy_fixture("mods/isle_target"), "1.0.0", "1.0.1", "1.2.0")
        self.publish(self.dependent(), "1.0.0", "1.1.0")
        out, previous, kept = self.temp / "fixture", self.temp / "previous", self.temp / "candidate.zip"
        status, text = self.run_tool("isle_trader", "1.1.0", "--out", str(out), "--previous", str(previous),
                                     "--zip", str(kept))
        self.assertEqual(status, 0, text)
        self.assertEqual(lib.safe_yaml((out / "enabled.yml").read_text(encoding="utf-8"), "enabled.yml"),
                         {"format": 1, "enabled": ["isle_target", "isle_trader"]})
        # The newest approved release at or above the required 1.0.1.
        self.assertIn('version: "1.2.0"', (out / "isle_target" / "mod.yml").read_text(encoding="utf-8"))
        self.assertIn('version: "1.1.0"', (out / "isle_trader" / "mod.yml").read_text(encoding="utf-8"))
        self.assertIn('version: "1.0.0"', (previous / "isle_trader" / "mod.yml").read_text(encoding="utf-8"))
        self.assertIn("isle_trader 1.1.0: passed", text)
        self.assertTrue(zipfile.is_zipfile(kept))

    def test_addon_brings_the_mod_it_translates(self):
        self.publish(self.copy_fixture("mods/isle_target"), "1.0.0")
        self.publish(self.copy_fixture("addons/isle_target_de"), "1.0.0")
        out = self.temp / "fixture"
        status, text = self.run_tool("isle_target_de", "1.0.0", "--out", str(out), "--previous",
                                     str(self.temp / "previous"))
        self.assertEqual(status, 0, text)
        self.assertIn("enabled: [isle_target, isle_target_de]", (out / "enabled.yml").read_text(encoding="utf-8"))
        self.assertTrue((out / "isle_target_de" / "languages" / "de" / "text" / "mod.po").is_file())
        self.assertIn("no earlier approved release", text)
        self.assertFalse((self.temp / "previous").exists())

    def test_requirement_outside_the_registry_stops(self):
        self.publish(self.dependent(), "1.0.0")
        with self.assertRaises(SystemExit) as stopped:
            self.run_tool("isle_trader", "1.0.0", "--out", str(self.temp / "fixture"))
        self.assertIn("isle_target, which is not in the registry", str(stopped.exception))

    def test_requirement_newer_than_the_registry_has_stops(self):
        self.publish(self.copy_fixture("mods/isle_target"), "1.0.0")
        self.publish(self.dependent(), "1.0.0")
        with self.assertRaises(SystemExit) as stopped:
            self.run_tool("isle_trader", "1.0.0", "--out", str(self.temp / "fixture"))
        self.assertIn("needs isle_target 1.0.1 or newer; the registry has 1.0.0", str(stopped.exception))

    def mod_requiring(self, mod_id, *requirements):
        """A copy of isle_target named mod_id with these requirements ((mod, version, below or None), in order)."""
        folder = self.copy_fixture("mods/isle_target", mod_id)
        manifest = folder / "mod.yml"
        lines = "".join(f'  - {{mod: {mod}, version: "{version}"' + (f', below: "{below}"' if below else "") + "}\n"
                        for mod, version, below in requirements)
        text = manifest.read_text(encoding="utf-8").replace("id: isle_target", f"id: {mod_id}")
        manifest.write_text(text.replace("worlds: [mm7]", "worlds: [mm7]\nrequires:\n" + lines), encoding="utf-8")
        return folder

    def test_shared_dependency_meets_every_bound_in_either_order(self):
        # The candidate needs isle_target 1 or newer and a trader; the trader needs isle_target below 2. The registry
        # has isle_target 1.5.0 and 2.0.0: only 1.5.0 fits both, whichever requirement is met first and in whichever
        # order the candidate lists them. The trader's id sorts before or after isle_target, so the bound is known
        # before the choice in one case and forces the search back in the other.
        self.publish(self.copy_fixture("mods/isle_target"), "1.5.0", "2.0.0")
        for trader in ("isle_trader", "aisle_trader"):
            self.publish(self.mod_requiring(trader, ("isle_target", "1.0.0", "2")), "1.0.0")
            for requirements in ((("isle_target", "1", None), (trader, "1.0.0", None)),
                                 ((trader, "1.0.0", None), ("isle_target", "1", None))):
                self.publish(self.mod_requiring("isle_shop", *requirements), "1.0.0")
                out = self.temp / "fixture"
                status, text = self.run_tool("isle_shop", "1.0.0", "--out", str(out))
                self.assertEqual(status, 0, text)
                self.assertIn('version: "1.5.0"', (out / "isle_target" / "mod.yml").read_text(encoding="utf-8"))
                enabled = lib.safe_yaml((out / "enabled.yml").read_text(encoding="utf-8"), "enabled.yml")["enabled"]
                self.assertEqual(enabled, sorted([trader, "isle_target"], key=lambda m: m != "isle_target")
                                 + ["isle_shop"])
                shutil.rmtree(out)
                shutil.rmtree(self.temp / "src" / "isle_shop")
            shutil.rmtree(self.temp / "src" / trader)

    def test_constraints_no_release_meets_stop_with_the_reason(self):
        self.publish(self.copy_fixture("mods/isle_target"), "1.0.0", "2.0.0")
        self.publish(self.mod_requiring("isle_trader", ("isle_target", "1.0.0", "1.5")), "1.0.0")
        self.publish(self.mod_requiring("isle_shop", ("isle_target", "2", None), ("isle_trader", "1.0.0", None)),
                     "1.0.0")
        with self.assertRaises(SystemExit) as stopped:
            self.run_tool("isle_shop", "1.0.0", "--out", str(self.temp / "fixture"))
        message = str(stopped.exception)
        self.assertIn("no set of approved releases meets every requirement", message)
        self.assertIn("isle_trader needs isle_target 1.0.0 or newer and below 1.5", message)
        self.assertFalse((self.temp / "fixture").exists())

    def test_candidate_that_fails_its_check_leaves_no_fixture(self):
        folder = self.copy_fixture("mods/isle_target")
        (folder / "listing.yml").unlink()
        self.publish(folder, "1.0.0")
        out = self.temp / "fixture"
        with self.assertRaises(SystemExit) as stopped:
            self.run_tool("isle_target", "1.0.0", "--out", str(out))
        self.assertIn("listing.yml is missing", str(stopped.exception))
        self.assertFalse(out.exists())


STUDIO_SCENARIOS = FIXTURES / "studio_scenarios"


class ReviewScenarioTests(Workspace):
    """tools/review_scenarios.py on Map Studio's real `oymap mod check --scenario` output (tests/fixtures/
    studio_scenarios, source.yml): a standalone mod, a mod with its requirement, a translation add-on with its
    target. Each recorded file's absolute paths are moved into the test's folder, where the review fixtures are laid
    out with stub manifests."""

    def setUp(self):
        super().setUp()
        source = lib.safe_yaml((STUDIO_SCENARIOS / "source.yml").read_text(encoding="utf-8"), "source.yml")
        self.prefix = source["prefix"]
        self.root = self.temp / "recorded"
        for name, mods in source["fixtures"].items():
            fixture = self.root / "fx" / name
            for mod in mods:
                manifest = {"format": 2, "id": mod["id"], "name": mod["id"], "version": mod["version"], "api": "1.0"}
                if mod.get("requires"):
                    manifest["requires"] = [{"mod": mod["requires"], "version": "1.0.1"}]
                if mod.get("translation_for"):
                    manifest["translation_for"] = mod["translation_for"]
                (fixture / mod["id"]).mkdir(parents=True)
                (fixture / mod["id"] / "mod.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
            (fixture / "enabled.yml").write_text(
                "format: 1\nenabled: [" + ", ".join(mod["id"] for mod in mods) + "]\n", encoding="utf-8")
        for recorded in sorted(STUDIO_SCENARIOS.iterdir()):
            if recorded.is_dir():
                work = self.root / "work" / recorded.name
                (work / "check_mods").mkdir(parents=True)
                shutil.copyfile(recorded / "check_mods" / "enabled.yml", work / "check_mods" / "enabled.yml")
                (work / "check.yml").write_text((recorded / "check.yml").read_text(encoding="utf-8").replace(
                    self.prefix, str(self.root) + "/"), encoding="utf-8")

    def run_tool(self, recorded, fixture):
        out = self.temp / "out" / recorded
        arguments = ["review_scenarios.py", str(self.root / "work" / recorded / "check.yml"), "--fixture",
                     str(self.root / "fx" / fixture), "--out", str(out)]
        with mock.patch.object(sys, "argv", arguments), redirect_stdout(io.StringIO()):
            self.assertEqual(review_scenarios.main(), 0)
        return [yaml.safe_load((out / name).read_text(encoding="utf-8"))
                for name in ("review_standard.yml", "review_maw.yml")]

    def refusal(self, recorded, fixture):
        with self.assertRaises(SystemExit) as stopped:
            self.run_tool(recorded, fixture)
        return str(stopped.exception)

    @staticmethod
    def on(*mods):
        return [{"console": {"line": "mods", "expect_contains": f"{mod_id} {version}: on, content mod"}}
                for mod_id, version in mods]

    def assert_review(self, scenario, fixture, mods, last_map):
        self.assertEqual(scenario["mods"], {"fixture": str(self.root / "fx" / fixture)})
        steps = scenario["steps"]
        checks = self.on(*mods)
        names = [next(iter(step)) for step in steps]
        # Every reviewed mod checked on after the new game and again after the reload; no other mods line left.
        self.assertEqual(sum(1 for step in steps if step in checks), 2 * len(checks))
        self.assertEqual(sum(1 for step in steps if step.get("console", {}).get("line") == "mods"), 2 * len(checks))
        load = names.index("load_game")
        self.assertLess(names.index("save_game"), load)
        self.assertEqual(steps[load + 2:load + 2 + len(checks)], checks)
        self.assertIn({"assert": {"map": last_map}}, steps[load:])

    def test_standalone_mod(self):
        standard, maw = self.run_tool("standalone", "standalone")
        self.assert_review(standard, "standalone", [("bloodmoon_isle", "1.1.0")], "out09.odm")
        self.assertEqual(standard["steps"][0], {"new_game_flow": {"start_map": "out09.odm"}})
        self.assertEqual(maw["id"], "mods.check.bloodmoon_isle.maw")
        self.assertEqual(maw["steps"][0], {"new_game_flow": {"start_map": "out09.odm", "ruleset": {"id": "maw"}}})
        self.assertEqual(maw["steps"][1], {"setup_shortcut": {"kind": "immortal"}})
        self.assertEqual(maw["steps"][-1], {"assert": {"ruleset": {"id": "maw"}}})
        self.assertEqual(sum(1 for step in maw["steps"] if "save_game" in step), 1)

    def test_mod_with_its_requirement(self):
        standard, maw = self.run_tool("two", "two")
        mods = [("bloodmoon_isle", "1.1.0"), ("fc_trader", "1.0.0")]
        self.assert_review(standard, "two", mods, "out09.odm")
        self.assert_review(maw, "two", mods, "out09.odm")
        self.assertIn({"load_map": {"map": "fc_den.blv"}}, standard["steps"])

    def test_translation_addon_with_its_target(self):
        standard, maw = self.run_tool("addon_target", "addon")
        mods = [("bloodmoon_isle", "1.1.0"), ("bloodmoon_isle_de", "1.0.0")]
        self.assert_review(standard, "addon", mods, "out09.odm")
        self.assert_review(maw, "addon", mods, "out09.odm")
        self.assertIn({"load_map": {"map": "bloodmoon.blv"}}, standard["steps"])

    def test_addon_scenario_without_maps_is_refused(self):
        self.assertIn("pass the scenario of `oymap mod check <fixture>/bloodmoon_isle",
                      self.refusal("addon", "addon"))

    def test_check_of_other_folders_is_refused(self):
        # The standalone check read bloodmoon_isle from another folder than the two-mod review fixture's.
        self.assertIn("not from the review fixture's", self.refusal("standalone", "two"))

    def test_fixture_mod_the_check_did_not_read_is_refused(self):
        extra = self.root / "fx" / "standalone" / "isle_other"
        extra.mkdir()
        (extra / "mod.yml").write_text('format: 2\nid: isle_other\nversion: "1.0.0"\n', encoding="utf-8")
        (self.root / "fx" / "standalone" / "enabled.yml").write_text("format: 1\nenabled: [bloodmoon_isle, "
                                                                      "isle_other]\n", encoding="utf-8")
        self.assertIn("holds isle_other, which the Studio check did not read", self.refusal("standalone", "standalone"))

    def test_obsolete_layout_is_refused(self):
        scenario = self.root / "work" / "standalone" / "check.yml"
        document = yaml.safe_load(scenario.read_text(encoding="utf-8"))
        document["mods"] = {"fixture": str(self.root / "fx" / "standalone"), "enabled": ["bloodmoon_isle"]}
        scenario.write_text(yaml.safe_dump(document), encoding="utf-8")
        self.assertIn("has no fixture and extra", self.refusal("standalone", "standalone"))

    def test_scenario_without_reload_is_refused(self):
        scenario = self.root / "work" / "two" / "check.yml"
        document = yaml.safe_load(scenario.read_text(encoding="utf-8"))
        document["steps"] = [step for step in document["steps"] if "load_game" not in step]
        scenario.write_text(yaml.safe_dump(document), encoding="utf-8")
        self.assertIn("does not save and load again", self.refusal("two", "two"))


class ReviewMountTests(Workspace):
    """tools/review_mount.py: a mod's new maps where `oymap audit --mount` reads them."""

    def test_new_maps_are_mounted_where_their_world_keeps_them(self):
        mod = self.temp / "fixture" / "isle_target"
        (mod / "maps").mkdir(parents=True)
        (mod / "mod.yml").write_text("format: 2\nid: isle_target\n", encoding="utf-8")
        for name in ("targetisle.odm", "targetisle.scene.yml", "targetisle.lua", "targetcave.blv",
                     "targetcave.lighting", "targetisle.model_copies.yml", "out09.yml", "targetisle_extra.scene.yml"):
            (mod / "maps" / name).write_text(name, encoding="utf-8")
        check = self.temp / "check.json"
        check.write_text(json.dumps({"maps": [{"world": "mm7", "file": "targetisle.odm", "kind": "new"},
                                              {"world": "mm7", "file": "targetcave.blv", "kind": "new"},
                                              {"world": "mm7", "file": "out09.odm", "kind": "overlay"}]}),
                         encoding="utf-8")
        mount = self.temp / "mount"
        mount.mkdir()
        output = io.StringIO()
        with mock.patch.object(sys, "argv", ["review_mount.py", str(mod), "--check", str(check), "--mount",
                                             str(mount)]), redirect_stdout(output):
            self.assertEqual(review_mount.main(), 0)
        mounted = sorted(path.relative_to(mount).as_posix() for path in mount.rglob("*") if path.is_file())
        self.assertEqual(mounted, ["worlds/mm7/events/maps/targetisle.lua", "worlds/mm7/maps/targetcave.blv",
                                   "worlds/mm7/maps/targetcave.lighting", "worlds/mm7/maps/targetisle.model_copies.yml",
                                   "worlds/mm7/maps/targetisle.odm",
                                   "worlds/mm7/maps/targetisle.scene.yml"])
        self.assertIn("oymap audit targetcave.blv --world mm7", output.getvalue())

    def test_map_name_with_a_path_is_refused(self):
        with self.assertRaises(SystemExit):
            review_mount.new_maps({"maps": [{"world": "mm7", "file": "../x.blv", "kind": "new"}]})
        with self.assertRaises(SystemExit):
            review_mount.new_maps({"maps": [{"world": "../mm7", "file": "x.blv", "kind": "new"}]})


class RegistryStateTests(unittest.TestCase):
    """The registry as committed: every entry valid, and every review record there approves its release. On a pull
    request a release may still wait for its record (the review adds it after this check passed); on main and in the
    publish job (REGISTRY_REQUIRE_REVIEWS=1, .github/workflows/publish.yml) every release has one or is exempt."""

    def test_every_release_is_reviewed_or_pending(self):
        strict = os.environ.get("REGISTRY_REQUIRE_REVIEWS") == "1"
        self.assertEqual(lib.missing_reviews(lib.load_entries(), allow_pending=not strict), [])

    def test_cook_exemptions_name_pinned_releases(self):
        pinned = {release["sha256"] for entry in lib.load_entries() for release in entry["releases"]}
        self.assertLessEqual(lib.load_cook_exemptions(), pinned)

    def test_listing_schema_has_the_translation_tag(self):
        self.assertIn("translation", lib.load_schema("listing.schema.json")["properties"]["tags"]["items"]["enum"])


if __name__ == "__main__":
    unittest.main()
