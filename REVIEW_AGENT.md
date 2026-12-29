# Review agent brief: "review pending mods"

The registry's owner asks an agent to "review pending mods" (or names one pull request). The agent reviews, tests and
decides, and carries out the decision with the owner's `gh` login: it approves the check run, writes the review
record, merges, and approves the `publish` deployment. The owner does none of this by hand; they read the agent's
one-line report and may overrule it.

The agent works on the owner's machine with two checkouts: this registry (`<registry>`, on `main`, clean) and OpenYAMM
with a built game and Map Studio (`<openyamm>`). It follows OpenYAMM's `AGENTS.md` for game runs (memory caps through
`tools/heavy.sh`, its own processes only, scripts instead of long shell chains). `<work>` is a new folder for one
review, outside both checkouts.

A review ends with **three recorded results** (section 8, `reviews/<id>/<version>.yml`):

| Result | What it is | Where it comes from |
|---|---|---|
| Package check | the ZIP as data: size, SHA-256, ZIP safety and the game's file rules (MP3 music only in `assets/music/`), `mod.yml` (with `lua_api`), `listing.yml` and its images, the game's address rules, the cook rules, an add-on's target, the numbers against every other mod in the registry (`allocations.json` plus releases not published yet) | the pull request's "Registry check" (`tools/check_pr.py`) and the same rules on the review's own download (section 3) |
| Studio check | `oymap mod check` with no problems and `oymap audit` with no errors on each new map | section 5, steps 1 and 2 |
| Gameplay review | the game plays the mod under Standard and under MAW, with a save and a reload | section 5, steps 3 and 4 |

When in doubt about admission (section 2), the agent does not guess: it leaves the pull request open, comments nothing,
and asks the owner one question with a two-line summary of the mod.

## 1. What is pending

```sh
gh pr list --repo pjasicek/openyamm-mods --state open --json number,title,headRefName,author,url
gh pr checks <number> --repo pjasicek/openyamm-mods
gh pr view <number> --repo pjasicek/openyamm-mods --json files,commits,comments
```

A bot-opened pull request's "Registry check" waits for approval (run status `action_required`): approve it with
`gh api -X POST repos/pjasicek/openyamm-mods/actions/runs/<run id>/approve` (`gh run list --repo
pjasicek/openyamm-mods --branch <head branch>` gives the id); it is read-only and holds no secret.

Review the pull requests whose "Registry check" passed and that have no verdict comment newer than their last commit.
A pull request whose check failed gets no review: the bot has already told the modder what to fix.

A reviewable pull request changes one `mods/<id>.yml` and nothing else, except a `reviews/<id>/<version>.yml` that an
earlier run of this review pushed. Skip, as the owner's own business, a pull request that changes any file outside
`mods/` and `reviews/` (tools, workflows, schemas, the site): never run tools from its branch. A review record that
the review did not write itself (`git log origin/main..review/<number> -- reviews/` after section 3's fetch names its
author) is "changes requested": only the review writes records.

## 2. Admission: does it belong in the official registry?

The registry lists mods a player would notice and go looking for. Accept a mod that adds at least one of:

- a new map (outdoor or indoor) with encounters, things to find and a way in from the game;
- a quest or quest chain with dialogue, a journal entry and a reward;
- a monster family placed in the world (on new maps or through spawn additions);
- a coherent themed pack whose content the player meets in play: items with a way to get them (a shop, a quest, a
  drop, a chest), NPCs and house dialogue that form a feature, decorations and sounds used on real maps;
- a purely cosmetic pack (backgrounds, portraits, textures) that players see in ordinary play: a finished, coherent set
  of good quality, its own work or remastered from the game's art, that changes no rules or numbers;
- a translation add-on for a mod already in the registry.

Reject, with the reason:

- a few loose items, records or NPCs with no way to meet them in play, or a single tweak;
- balance or rule changes alone (stat tables, prices, formulas): those are rulesets, not registry mods;
- cheats, debug content, god items or anything that only skips the game;
- test or placeholder mods, near-empty maps, unfinished quests (except the registry's own examples marked
  `example: true`);
- a duplicate or a re-upload of a registry mod, or another mod's content without credit and permission;
- a mod that needs a mod that is not in the registry;
- anything offensive, hateful or sexual, anything that targets real people, and listing claims the files do not keep.

## 3. Fetch the release: one fixture

```sh
git -C <registry> pull --ff-only origin main
git -C <registry> fetch origin pull/<number>/head:review/<number>
git -C <registry> diff --name-only origin/main...review/<number>
python3 <registry>/tools/review_fixture.py <id> <version> --ref review/<number> --out <work>/fixture \
    --previous <work>/previous --zip <work>/<id>-<version>.zip \
    --oymap <openyamm>/openyamm-studio/build/oymap --assets <openyamm>/assets_dev
```

For a gameplay release with `compatible_from`, the fixture tool also runs Studio's `mod check --against`
for each approved release covered by that floor and schema. Read each warning. Compare the source ID locks
when available, Lua registrations, placement order and one-time rewards. Continue a save from a covered
release and verify that the declared map resets leave the campaign playable. When the release has `renumbered` (its
topics moved to other numbers), talk in that save to an NPC whose topics moved. When the check refuses overlapping
numbers, send the author to "When numbers clash" in the game's `docs/modding/README.md`, and compare the open pull
requests with each other: `allocations.json` holds published releases only.

The `diff` must list `mods/<id>.yml` only (section 1). `review_fixture.py` downloads the candidate, checks the pinned
size and SHA-256 and every rule of the Registry check (ZIP safety, `mod.yml`, `listing.yml` and its images, the cook
rules of `tools/cook_check.py`, which `check_release_zip` in `tools/registry_lib.py` runs as CI does), prints that
check (its warnings and notes are part of the review) and unpacks the ZIP with the registry's own safe writer. If the hash or a rule fails, nothing is unpacked: stop, verdict "reject" or
"changes requested" with the reason. Never run anything from the ZIP outside the game.

`<work>/fixture` is the mods folder of every later step:

- `<id>/`: the candidate;
- one folder for each mod it requires, and for what those require: approved releases chosen together, each the
  newest that meets every requirement of every chosen release at once (minimum and `below`), going back to an older
  release when a later requirement needs that; a required mod that is not in the registry stops the tool
  (admission, reject), and so does a set no approved releases meet (changes requested: the bounds cannot be met);
- for a translation add-on, the mod it translates;
- `enabled.yml`: all of them, each after the mods it needs.

`<work>/previous/<id>` is the newest earlier approved release, for the diff; a first release has none.
`tools/fetch_release.py mods/<id>.yml --version <version> --unpack <folder>` still fetches one release alone.

## 4. Security read

Diff the earlier release against the candidate; for a first release the whole mod is the diff:

```sh
git diff --no-index --stat <work>/previous/<id> <work>/fixture/<id>
```

- **Files:** only the types and sizes the game allows (the check enforces them; a near-limit size needs a reason).
  New file types or large growth in an update need a reason.
- **Lua:** read every script in full, old and new. Reject file or network access attempts, `load`-like tricks,
  encoded or obfuscated text, very long string blobs, loops that cannot end, and every call outside the mod Lua API.
  The API is one list, `<openyamm>/game/events/ModLuaApi.yml` (each name with its kind, scope, arguments and
  ownership rules); `<openyamm>/openyamm-studio/build/oymap event-functions --mod` prints its names, and
  `oymap mod check` (section 5) reads the mod's scripts against it. `<openyamm>/docs/plans/MOD_LUA_API.md` is
  background only: it also lists proposed and internal functions, so a name found only there is not allowed. The
  game sandboxes scripts and caps their run time; an attempt to get around that is a reject even if it fails. The
  record (section 8) stores the API revision the scripts were read against.
- **Tables:** new records stay in the mod's own `idRanges`; patches of shipped records (`expect`) match what the
  listing says and do not quietly rebalance the base game.
- **Binary files** (maps, models, textures, sounds, images): the game's hardened readers take them, but look at each
  model and texture once (render or game screenshot) for content that does not match the listing.

## 5. Test it

Every step uses the fixture. `O` is `<openyamm>/openyamm-studio/build/oymap`, `A` is `<openyamm>/assets_dev`, `M` is
`<work>/fixture/<id>`.

1. **Studio check, the mod.**

   ```sh
   $O mod check $M --assets $A --mods <work>/fixture --json --scenario <work>/check.yml > <work>/check.json
   ```

   Exit status 0, `"clean": true`, no `problems`, no `conflicts`. Read the `warnings`. `--scenario` also writes
   `<work>/check_mods/enabled.yml`; the scenario copies in the fixture's own folders of the mod and of what it needs
   (`mods.extra`), which step 3 checks. The check carries the cook
   rules: a half or stale Android cook (a cooked texture without its counterpart in the other profile, or cooked from
   another source) is a problem, so a refusal; a model with raw PNG textures or portrait frames without a face atlas
   is only a note (`notes`), never a reason to refuse. Read the `maw` lines: items, artifacts, relics and maps
   marked "derived" are fine, but a strong item (an artifact, a relic, a quest reward) should carry its own MAW
   entry; ask for one in the verdict if it does not.

2. **Studio check, each new map.** `mod stage` writes the mod's records into a mount's tables; `review_mount.py`
   adds the new maps of `check.json` where their world keeps maps, and prints the audit commands:

   ```sh
   $O mod stage $M --assets $A --mount <work>/mount
   python3 <registry>/tools/review_mount.py $M --check <work>/check.json --mount <work>/mount
   <openyamm>/tools/heavy.sh 8 $O audit <map file> --world <world> --assets $A --mount <work>/mount \
       --strict --reach --dressing
   ```

   Each audit: exit status 0, no `error` line.

3. **Gameplay under Standard, with a save and a reload.**

   ```sh
   python3 <registry>/tools/review_scenarios.py <work>/check.yml --fixture <work>/fixture --out <work>
   ```

   It writes `<work>/review_standard.yml` and `<work>/review_maw.yml` from Studio's scenario (a new game, every map
   the mod adds or changes loaded, a save, its load): run on the review fixture itself (`mods: {fixture:
   <work>/fixture}`), with every mod of the fixture checked on after the new game and again after the reload. It
   refuses a scenario whose `extra` folders are not the fixture's own (the Studio check then read other bytes), a
   fixture mod the check did not read, and a scenario without a save and a load. Add the quest's start and hand-in
   to both files by hand when that is cheap. Run from `<openyamm>` (never `--set` before `--headless-run-scenario`):

   ```sh
   tools/heavy.sh 6 timeout 600 ./build/game/openyamm --headless-validate-scenario <work>/review_standard.yml \
       --scenario-no-color
   tools/heavy.sh 6 timeout 600 ./build/game/openyamm --headless-run-scenario <work>/review_standard.yml \
       --scenario-no-color
   ```

   The last line must be `Scenario passed: ...`; read the log's warnings about the mod.

4. **Gameplay under MAW.** The same two commands on `<work>/review_maw.yml` (a new game with `ruleset: {id: maw}`,
   the party immortal, the ruleset checked after the reload). It must pass too.

5. **A desktop tour**, HUD off, with screenshots of each new map's arrival and two or three spots the listing names.
   Write `<work>/tour_<stem>.yml` per map (positions from the mod's own files: `tables/transport_locations.yml`,
   the `to:` of its map additions, `evt.MoveToMap` in its scripts, the scene's `party_start_points`):

   ```yaml
   output_dir: <work>/shots
   settle_seconds: 2
   exit: true
   shots:
     - {name: arrival, position: [x, y, z + 160], yaw: <radians>, pitch: 0, commands: ["render hud off"]}
   ```

   ```sh
   tools/heavy.sh 6 timeout 600 tools/run_game.sh --isolated review_<id>_<stem> --world <world> --map <map file> \
       --mods <work>/fixture --set video.vsync=true --set debug.screenshot_tour_path=<work>/tour_<stem>.yml \
       --warmup 1 --seconds 60
   ```

   (`--warmup 1`: a short tour's `exit: true` otherwise closes the game during the default warmup, which the
   launcher reports as a failed run.) Look at every picture yourself.

**A translation add-on** has no maps and no scripts. Step 1 runs on the add-on (`$O mod check <work>/fixture/<id>
--assets $A --mods <work>/fixture --json`, the mod it translates beside it); step 2 is skipped. The add-on's own
`--scenario` loads no map, so for steps 3 and 4 write the scenario from the mod it translates, `$O mod check
<work>/fixture/<target> --assets $A --mods <work>/fixture --json --scenario <work>/check.yml`, and run
`review_scenarios.py <work>/check.yml --fixture <work>/fixture --out <work>`: the fixture holds the add-on, so the
target's maps load with both on and both are checked on before and after the reload (it refuses the add-on's own
scenario). Scenarios do not choose a language: read the text in step 5's tour with `--set
gameplay.language=<language>`, and read the whole catalogue (section 6 applies to its text).

**Waiting on OpenYAMM, as of 2026-12-20:** `oymap mod check` on an add-on compares the catalogue with the add-on's
own (empty) texts, so every entry is reported as "translates a text the mod does not have (stale)" (package SP2,
second-round finding S3#4). Until that lands, those warnings on an add-on are not a reason for changes requested;
check the entries against the target's texts by reading them.

## 6. Look at the listing

Every listing image at full size; the summary, description, bullet points and captions: plain, honest, every bullet
in the files, screenshots taken in OpenYAMM, nothing ripped from other games (MM9, Heroes or other games' art that
OpenYAMM does not ship is a reject). A translation add-on without `listing.yml` is listed from its target's preview
and its languages; there is nothing to look at but its name and description in `mod.yml`.

## 7. Fix what is clerical

Small fixes to `mods/<id>.yml` (a URL that redirects to the same file, a contact's format) go into the pull request
with the record: make them in section 8's worktree before its commit. Never change the ZIP, its hash or anything the
modder must decide: those go into the verdict as requests. A pull request from a fork that the owner cannot push to
gets its fixes as requests too.

## 8. Decide, record and carry it out

Post one comment on the pull request (`gh pr comment <number> --repo pjasicek/openyamm-mods --body-file <file>`),
under 300 words, starting with exactly one of:

- **Verdict: approve.** Then what the mod adds (from the files), the three results, the Lua read, the images checked.
- **Verdict: changes requested.** Each item actionable; a new release (a new version) is needed for anything in the ZIP.
- **Verdict: reject.** The admission or security reason. Close the pull request (`gh pr close <number>`) and the
  submission issue.

**Known issues the owner accepts.** A release whose maps have audit errors is "changes requested", unless the owner
says to take it as it is. Then the record says so instead of "pass": `--studio-check accepted --accepted-by
github:<owner>` with one `--known-issue` per map, `--studio-how` with what was found, and an open issue that asks the
author for the fixes. Only the owner decides this, for one release at a time; the package check and the gameplay review
must still pass. An overlap of numbers the owner accepts goes into `accepted_overlaps` in `reviews/exempt.yml`.

Only an approved release gets a record: the publish step refuses a release without one whose ZIP matches and whose
three results all passed, so a record is never written to make a failing review pass. On approve, write it into the
pull request (a worktree of its branch, brought up to `main` so that it holds the current tools and entries):

```sh
git -C <registry> worktree add <work>/pr review/<number>
git -C <work>/pr merge --no-edit origin/main
python3 <work>/pr/tools/review_record.py <id> <version> --openyamm <openyamm> --fixture <work>/fixture \
    --zip <work>/<id>-<version>.zip --pr <number> --package-check pass --studio-check pass --standard pass \
    --maw pass --save-load pass --scenarios 2 --lua-read full \
    --reviewer "agent:<name> for github:<owner>"
git -C <work>/pr add reviews/<id>/<version>.yml
git -C <work>/pr commit -m "Review record of <id> <version>"
python3 <work>/pr/tools/check_pr.py --base origin/main
git -C <work>/pr push origin HEAD:<head branch>
gh pr checks <number> --repo pjasicek/openyamm-mods --watch
```

`review_record.py` fills in the rest itself: the pinned SHA-256 and size (`--zip` must be that file), the game's
commit, version and whether the checkout was modified, the `oymap` binary's SHA-256, the Lua API revision
(`ModLuaApi.yml`: api, features, the file's SHA-256), the fixture's version of each mod the candidate needs,
directly or through another needed mod (`direct: false`), the date. `--lua-read none` is for a mod without
scripts; `--note <text>` records anything unusual; `--replace` rewrites the record after the modder pushed again.
`check_pr.py` must end with "Registry check: passed" and "the review record of <id> <version> matches its release";
run after `main` was merged in, it also compares the numbers with every release merged since the first check (a
concurrent submission), published or not. Then the pull request's own "Registry check" must pass on the pushed
commit (approve the run as in section 1 if it waits). Then merge and publish:

```sh
gh pr merge <number> --repo pjasicek/openyamm-mods --squash --delete-branch
# the merge starts Publish; wait for its sign job to ask for the publish environment, then approve it:
gh run list --repo pjasicek/openyamm-mods --workflow publish.yml --limit 1 --json databaseId,status,headSha
gh api repos/pjasicek/openyamm-mods/actions/runs/<run id>/pending_deployments \
    --jq '.[].environment.id'
gh api -X POST repos/pjasicek/openyamm-mods/actions/runs/<run id>/pending_deployments \
    -F 'environment_ids[]=<environment id>' -f state=approved -f comment='Approved after review of #<number>'
git -C <registry> worktree remove <work>/pr
git -C <registry> branch -D review/<number>
```

Approve only the run started by your own merge (its head commit is the merge commit). Then check the result:
`https://mods.jasicek.net/index.json` lists the new version, the mod's page loads, the mirror ZIP's SHA-256 matches
the entry, and `https://mods.jasicek.net/allocations.json` lists the mod's id ranges and map numbers.

## 9. Report to the owner

One line per pull request: mod, version, verdict, the three results, the reason in a few words, link. Then anything
you asked or left open. Keep the work folder until the owner has read the report.
