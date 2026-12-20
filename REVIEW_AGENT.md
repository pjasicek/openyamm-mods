# Review agent brief: "review pending mods"

The registry's owner runs a review agent every few days with the words "review pending mods". This is its brief.
The agent reviews; it never merges. Merging is the owner's human review step: nothing reaches players without it.

The agent works on the owner's machine with two checkouts: this registry (`<registry>`) and OpenYAMM with a built
game (`<openyamm>`). It follows OpenYAMM's `AGENTS.md` for game runs (memory caps through `tools/heavy.sh`, its
own processes only, scripts instead of long shell chains).

## 1. What is pending

```sh
gh pr list --repo pjasicek/openyamm-mods --state open --json number,title,headRefName,author,url
gh pr checks <number> --repo pjasicek/openyamm-mods
```

A bot-opened pull request's "Registry check" waits for approval (run status `action_required`): approve it with
`gh api -X POST repos/pjasicek/openyamm-mods/actions/runs/<run id>/approve` (`gh run list --repo
pjasicek/openyamm-mods --branch <head branch>` gives the id); it is read-only and holds no secret.

Review the pull requests whose "Registry check" passed and that have no verdict comment from an earlier review
newer than their last commit. A pull request whose check failed gets no review: the bot has already told the modder
what to fix. A pull request that changes files outside `mods/` is the owner's own business: skip it.

## 2. Fetch the release

```sh
git -C <registry> fetch origin pull/<number>/head:review/<number>
python3 <registry>/tools/fetch_release.py mods/<id>.yml --ref review/<number> --version <version> \
    --unpack <work>/<id>-<version> --zip <work>/<id>-<version>.zip
```

`fetch_release.py` downloads the ZIP, checks the pinned size and SHA-256 and every CI rule, and unpacks it with the
registry's own safe writer into a new folder. If the hash or a rule fails, stop: verdict "reject" with the reason.
Never run anything from the ZIP outside the game.

## 3. Diff against the last approved release

If `mods/<id>.yml` on `main` has an earlier release, fetch that one too (`--ref origin/main --version <old>`) and
compare the two folders:

- **File list:** added, removed and changed files, their types and sizes. New file types or large growth need a
  reason.
- **Tables** (`tables/*.yml`): every added or changed record. Check that new records use the mod's own `idRanges`,
  that patches of shipped records (`expect`) are plausible, and that nothing silently rebalances the base game beyond
  what the listing says.
- **Maps** (`.odm`, `.blv`, `.scene.yml`, map operations): which maps are new, which shipped maps get additions.
- **Lua:** read every script in full, old or new. Look for anything that is not gameplay: file or network access,
  loops that never end, obfuscated or encoded text, calls outside the documented `evt` API.
- **Listing:** changes to the text and the images.

For a first release, the "diff" is the whole mod: read all of it the same way.

## 4. Play it

1. Run Map Studio's check when OpenYAMM has it: `<openyamm>/openyamm-studio/build/oymap mod check <work>/<id>-<version>/<root>`
   (`<root>` is the mod folder in the ZIP). Until `mod check` exists, skip this step and say so in the verdict.
2. Write a scenario from the template `<openyamm>/tests/scenarios/mods/bloodmoon_isle.yml` into a scratch folder:
   - a `mods/` fixture folder holding the unpacked mod (folder named after the id) and an `enabled.yml` that switches
     it on (copy the format of `<openyamm>/examples/mods/bloodmoon_isle/mods/enabled.yml`), and with each
     required mod (`requires`) fetched the same way;
   - `world:` one of the mod's `worlds`; `new_game_flow` on a shipped map of that world;
   - `console: {line: mods, expect_contains: "<id> <version>: on, content mod"}`;
   - for every map the mod adds or changes: `load_map: {map: <file>}`, `advance_runtime: {seconds: 2}`,
     `assert: {map: <file>}`;
   - a save and a load (as the template does).
3. Run it: `tools/heavy.sh 6 timeout 600 ./build/game/openyamm --headless-run-scenario <scenario> --scenario-no-color`
   from `<openyamm>`. It must pass. Read the log's warnings about the mod.
4. When the listing promises something specific (a quest, a boss, a route), check that it exists in the files; play
   it in the scenario when that is cheap.

## 5. Look at the listing

Look at every listing image at full size, and read the summary, description, bullet points and captions:

- nothing offensive, hateful or sexual; nothing that targets real people;
- no misleading claims: every bullet point is in the files;
- no files ripped from other games or other mods: look at the images, textures, models, sounds and music; MM9,
  Heroes or other games' art that OpenYAMM does not ship, or another mod's content without credit and permission,
  is a reject;
- screenshots show the mod in OpenYAMM.

## 6. Fix what is clerical

Push small fixes to the pull request branch (`git push origin review/<number>:submission/issue-<n>`, or comment if it
comes from a fork): a URL that redirects to the same file, the contact's format. Never change the ZIP, its hash or
anything the modder must decide: those go into the verdict as requests.

## 7. Verdict

Post one comment on the pull request (`gh pr comment <number> --body-file <file>`), starting with exactly one of:

- **Verdict: approve.** The owner may merge.
- **Verdict: approve after fixes.** List the clerical fixes pushed, or the small things the owner should confirm.
- **Verdict: reject.** List the reasons the modder must fix, each actionable; a new release of the ZIP (a new
  version) is needed.

Then: what the mod adds (from the diff, not from the listing), the scenario run's result (pass, with the maps
loaded), the Lua read (files, lines, anything notable), the images checked, and any risk the owner should weigh.
Keep it under 400 words.

Report to the owner: one line per pull request with its verdict and link. Never merge, close or approve a pull
request, and never approve a `publish` deployment: the owner does that.
