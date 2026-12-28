# Submitting a mod

Submissions open with the OpenYAMM release that ships the in-game mod browser. Until then the form is open for
trying the flow, and the owner may hold submissions until that release.

## Before you submit

- Make the mod with OpenYAMM's content mod format (`mod.yml` with `format: 2`). The modding guide is in the game's
  repository, [docs/modding](https://github.com/pjasicek/openyamm/tree/main/docs/modding), published with the
  next OpenYAMM release.
- Add `listing.yml` beside `mod.yml`, with its images in a `listing/` folder: a one-line summary, a description,
  what the mod adds, tags, a preview and a gallery. Its rules are in
  [schema/listing.schema.json](schema/listing.schema.json) and on the website's
  [For modders](https://mods.jasicek.net/modders/) page.
- Pick `idRanges` and map numbers no other mod uses: [allocations.json](https://mods.jasicek.net/allocations.json)
  lists every published mod's ranges per table and its new maps' numbers. The check refuses an overlap with any mod
  in the registry, also one merged but not published yet, and the publish refuses one that a submission merged in
  the meantime would make. Look at the open submissions too: one may claim the numbers you are about to take. A released
  mod that has to leave its block follows
  [When numbers clash](https://github.com/pjasicek/openyamm/blob/main/docs/modding/README.md#when-numbers-clash-or-a-block-is-full),
  so that its players' saves keep loading.
- Ship the textures cooked for both profiles (`tools/cook_mod.py <mod folder>` in OpenYAMM): a half or stale Android
  cook is refused. Raw PNG textures and portrait frames without a face atlas are only noted.
- Scripts call only the mod Lua API: `game/events/ModLuaApi.yml` in the game's repository is the list, and
  `oymap event-functions --mod` prints it. `oymap mod check` reads your scripts against it, and the review reads them
  in full against the same list. When your scripts need a newer Lua API or a feature revision than the content API
  `api` brings, declare it in `mod.yml` `lua_api: {version: "<major>.<minor>", features: {<feature>: <revision>}}`:
  the index carries it with the release, so the game's mod browser offers the release only to games that have it.
- Run `oymap mod check <mod folder> --assets <OpenYAMM>/assets_dev` until it reports no problems: the review runs
  the same check, and `oymap audit` on each new map, and refuses a release that fails either.
- Pack one ZIP with one folder named after the mod's id (or `mod.yml` at the top). It may hold only these file types:
  `yml lua blv odm lighting lamps landshade nav render po png wav glb oytex txt md`, music tracks as `.mp3` directly
  in `assets/music/` (at most 24 MiB each), ending movies as `.ogv` directly in `assets/videos/` (at most 64 MiB each),
  and under `cooked/` only the Android cook's
  `cooked/android/assets/**.oytex` (the game's own rules, `engine/ModFileRules.h`). No links, no absolute paths,
  no `..`, no two names that differ only in case; at most 2 GiB packed, 4 GiB unpacked, 256 MiB a file and 16384
  files (the game's own installer limits; OpenYAMM v3.30 and older install at most 1 GiB unpacked and 4096 files). Name a licence file `LICENSE.txt` or `LICENSE.md`. OpenYAMM's
  `oymap mod zip <mod folder> --out dist` makes such a ZIP after the game's own checks, with the same bytes every
  time.
- A mod made to teach rather than to play sets `example: true` in its listing: the site and the game mark it as an
  example and list it after the others.
- **A translation add-on** (`translation_for: <id>` in `mod.yml`) translates a mod already in the registry. Its ZIP
  holds only `mod.yml`, `languages/<language>/text/mod.po` and optionally `listing.yml` with `listing/<name>.png`,
  at most 512 files, and its `mod.yml` declares no `worlds`, `requires`, `tables`, `maps`, `scripts`, `idRanges`,
  `bindings`, `save_schema`, `writes_qbits`, `aliases` or `lua_api`. Without a listing the registry lists it as
  "<language> translation of <mod>" with the translated mod's preview, and its `description` when that is at least
  20 characters. The review plays it with the mod it translates (both on, maps of that mod loaded, a save and a
  reload) and reads the whole catalogue.
- Put the ZIP on a release of your own GitHub, GitLab or Codeberg repository. Any HTTPS link that returns the ZIP
  itself works; Google Drive and Dropbox links are discouraged (they show a warning page for large files and break
  when you move the file). The link, your repository and the listing's links must be addresses the game reads:
  `https://`, a lower-case host with no port and no user name, no spaces or quotes (escape them as `%20`).

## Submit

Open the [submission form](https://github.com/pjasicek/openyamm-mods/issues/new?template=submit-mod.yml): your
repository, the ZIP's link, the version and id from `mod.yml`, and a contact (public). Tick the box about your rights
to the content. From an OpenYAMM checkout, `python3 tools/mod_submit.py <mod folder>` fills every field in from the
mod and its GitHub release and prints the form's link; the bot also accepts an issue whose title starts
`Submit: ` with the form's sections in its body.

1. **The bot** reads the form within minutes, downloads the ZIP, records its SHA-256 and size, and opens a pull
   request that adds the release to `mods/<id>.yml`. It comments the automatic check on your issue and the pull
   request. If something is wrong, edit the issue (or publish a fixed ZIP and change the link and version); the bot
   runs again and updates the same pull request.
2. **The automatic check** (the "Registry check" on the pull request) is the **package check**: it downloads the
   ZIP again, checks its size and SHA-256, unpacks it under the rules above, and reads `mod.yml` (format 2, id,
   version, api, worlds, requires), `listing.yml` (against the schema; every image a decodable PNG of the right
   size), the cook rules, an add-on's target, and your id ranges and map numbers against `allocations.json`. It runs
   nothing from the ZIP. It does **not** run Map Studio or play the mod: that is the review's job.
3. **The review.** Every few days the registry's owner runs a review of pending mods
   ([REVIEW_AGENT.md](REVIEW_AGENT.md)). It reads the whole mod and every script in full, and looks at the listing.
   It approves a release only with **three recorded results**, all passed:
   - the **package check**, repeated on its own download;
   - the **Studio check**: `oymap mod check` with no problems, with the mods yours requires beside it, and
     `oymap audit` with no errors on each new map;
   - the **gameplay review**: OpenYAMM plays the mod with its requirements under the Standard ruleset and under MAW,
     loading every map it adds or changes, saving and reloading.

   It comments a verdict: approve, changes requested, or reject with reasons. On approve it adds the review record,
   `reviews/<id>/<version>.yml`, to the pull request; the registry publishes no release without one.
4. **The merge** is the owner's. Once merged, the site and the game's mod browser list the mod within minutes, the
   ZIP is mirrored to this repository's releases (so it survives if your link breaks), and a discussion opens for
   its comments.

You may also open the pull request by hand: add your release to `mods/<id>.yml` (format:
[schema/entry.schema.json](schema/entry.schema.json)).

## Updates

An approved release never changes: the registry pins it by its SHA-256, so the same version with other bytes is
refused. To update, publish a **new version** as a new release and submit it with the same form. Every release is
reviewed again; approving version 1 does not approve version 2. The review compares it with the last approved
release.

## Removal

Ask in an issue, or contact the owner. Takedown requests for content that is not the submitter's go to the owner
through an issue; the mirror copy is removed with the entry.
