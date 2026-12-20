# Review agent brief: "review pending mods"

The registry's owner asks an agent to "review pending mods" (or names one pull request). The agent reviews, tests and
decides, and carries out the decision with the owner's `gh` login: it approves the check run, merges, and approves the
`publish` deployment. The owner does none of this by hand; they read the agent's one-line report and may overrule it.

The agent works on the owner's machine with two checkouts: this registry (`<registry>`) and OpenYAMM with a built
game and Map Studio (`<openyamm>`). It follows OpenYAMM's `AGENTS.md` for game runs (memory caps through
`tools/heavy.sh`, its own processes only, scripts instead of long shell chains).

When in doubt about admission (section 2), the agent does not guess: it leaves the pull request open, comments nothing,
and asks the owner one question with a two-line summary of the mod.

## 1. What is pending

```sh
gh pr list --repo pjasicek/openyamm-mods --state open --json number,title,headRefName,author,url
gh pr checks <number> --repo pjasicek/openyamm-mods
```

A bot-opened pull request's "Registry check" waits for approval (run status `action_required`): approve it with
`gh api -X POST repos/pjasicek/openyamm-mods/actions/runs/<run id>/approve` (`gh run list --repo
pjasicek/openyamm-mods --branch <head branch>` gives the id); it is read-only and holds no secret.

Review the pull requests whose "Registry check" passed and that have no verdict comment newer than their last commit.
A pull request whose check failed gets no review: the bot has already told the modder what to fix. A pull request
that changes files outside `mods/` is the owner's own business: skip it.

## 2. Admission: does it belong in the official registry?

The registry lists mods a player would notice and go looking for. Accept a mod that adds at least one of:

- a new map (outdoor or indoor) with encounters, things to find and a way in from the game;
- a quest or quest chain with dialogue, a journal entry and a reward;
- a monster family placed in the world (on new maps or through spawn additions);
- a coherent themed pack whose content the player meets in play: items with a way to get them (a shop, a quest, a
  drop, a chest), NPCs and house dialogue that form a feature, decorations and sounds used on real maps;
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

## 3. Fetch the release

```sh
git -C <registry> fetch origin pull/<number>/head:review/<number>
python3 <registry>/tools/fetch_release.py mods/<id>.yml --ref review/<number> --version <version> \
    --unpack <work>/<id>-<version> --zip <work>/<id>-<version>.zip
```

`fetch_release.py` downloads the ZIP, checks the pinned size and SHA-256 and every CI rule, and unpacks it with the
registry's own safe writer into a new folder. If the hash or a rule fails, stop: verdict "reject" with the reason.
Never run anything from the ZIP outside the game.

## 4. Security read

If `mods/<id>.yml` on `main` has an earlier release, fetch that one too (`--ref origin/main --version <old>`) and
diff the two folders; for a first release the whole mod is the diff.

- **Files:** only the types and sizes the game allows (the check enforces them; a near-limit size needs a reason).
  New file types or large growth in an update need a reason.
- **Lua:** read every script in full, old and new. Reject file or network access attempts, `load`-like tricks,
  encoded or obfuscated text, very long string blobs, loops that cannot end, and calls outside the documented
  `evt` API (`<openyamm>/devdocs/plans/MOD_LUA_API.md`, `oymap event-functions`). The game sandboxes scripts and caps
  their run time; an attempt to get around that is a reject even if it fails.
- **Tables:** new records stay in the mod's own `idRanges`; patches of shipped records (`expect`) match what the
  listing says and do not quietly rebalance the base game.
- **Binary files** (maps, models, textures, sounds, images): the game's hardened readers take them, but look at each
  model and texture once (render or game screenshot) for content that does not match the listing.

## 5. Test it

1. `<openyamm>/openyamm-studio/build/oymap mod check <work>/<id>-<version>/<root> --assets <openyamm>/assets_dev
   --mods <registry mods folder> --json` must report no problems (`<root>` is the mod folder in the ZIP; the mods
   folder holds every other registry mod, to catch conflicts).
2. `oymap audit <map> --world <w> --assets <openyamm>/assets_dev --mount <staged mount> --strict --reach --dressing`
   on each map the mod adds (`oymap mod stage` gives the mount): no errors.
3. A scenario from `<openyamm>/tests/scenarios/mods/check_template.yml` (`oymap mod check --scenario` writes it):
   the mod is on, every map it adds or changes loads, a save and a load. Add the quest's start and hand-in when that
   is cheap. Run it with `tools/heavy.sh 6 timeout 600 ./build/game/openyamm --headless-run-scenario <scenario>
   --scenario-no-color` from `<openyamm>`. It must pass; read the log's warnings about the mod.
4. The same scenario under the MAW ruleset (see `<openyamm>/tests/scenarios/README.md`, "Mods"): it must pass too.
   Read `mod check`'s MAW lines: items, artifacts, relics and maps marked "derived" are fine, but a strong item
   (an artifact, a relic, a quest reward) should carry its own MAW entry; ask for one in the verdict if it does not.
5. A desktop tour (`<openyamm>/tools/run_game.py --isolated review_<id> --mods <fixture mods folder>`, HUD off) with
   screenshots of each new map's arrival and two or three spots the listing names. Look at them yourself.

## 6. Look at the listing

Every listing image at full size; the summary, description, bullet points and captions: plain, honest, every bullet
in the files, screenshots taken in OpenYAMM, nothing ripped from other games (MM9, Heroes or other games' art that
OpenYAMM does not ship is a reject).

## 7. Fix what is clerical

Push small fixes to the pull request branch (`git push origin review/<number>:submission/issue-<n>`, or comment if it
comes from a fork): a URL that redirects to the same file, a tag, a contact's format. Never change the ZIP, its hash or
anything the modder must decide: those go into the verdict as requests.

## 8. Decide and carry it out

Post one comment on the pull request (`gh pr comment <number> --body-file <file>`), under 300 words, starting with
exactly one of:

- **Verdict: approve.** Then what the mod adds (from the files), the test results, the Lua read, the images checked.
- **Verdict: changes requested.** Each item actionable; a new release (a new version) is needed for anything in the ZIP.
- **Verdict: reject.** The admission or security reason. Close the pull request (`gh pr close <number>`) and the
  submission issue.

On approve, carry it out:

```sh
gh pr merge <number> --repo pjasicek/openyamm-mods --squash --delete-branch
# the merge starts Publish; wait for its sign job to ask for the publish environment, then approve it:
gh run list --repo pjasicek/openyamm-mods --workflow publish.yml --limit 1 --json databaseId,status
gh api repos/pjasicek/openyamm-mods/actions/runs/<run id>/pending_deployments \
    --jq '.[].environment.id'
gh api -X POST repos/pjasicek/openyamm-mods/actions/runs/<run id>/pending_deployments \
    -F 'environment_ids[]=<environment id>' -f state=approved -f comment='Approved after review of #<number>'
```

Approve only the run started by your own merge (its head commit is the merge commit). Then check the result:
`https://mods.jasicek.net/index.json` lists the new version, the mod's page loads, and the mirror ZIP's SHA-256
matches the entry.

## 9. Report to the owner

One line per pull request: mod, version, verdict, the reason in a few words, link. Then anything you asked or left
open. Keep the work folder until the owner has read the report.
