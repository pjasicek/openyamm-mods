# OpenYAMM mod registry

The list of reviewed mods for [OpenYAMM](https://github.com/pjasicek/openyamm), and the website and signed
`index.json` built from it: **https://mods.jasicek.net/**

**Submissions open with the OpenYAMM release that ships the in-game mod browser.** How to submit:
[CONTRIBUTING.md](CONTRIBUTING.md). The modding guide is in the game's repository,
[docs/modding](https://github.com/pjasicek/openyamm/tree/main/docs/modding), published with the next release.

## How it works

- `mods/<id>.yml`: one file per mod (id, contact, repository, and each approved release's version, URL, SHA-256 and
  size). Everything else (name, api, worlds, requires, the listing) comes from the ZIP itself.
- A modder submits through the issue form; a bot opens the pull request; CI checks the ZIP as data; the owner's
  review agent checks the mod with Map Studio and plays it ([REVIEW_AGENT.md](REVIEW_AGENT.md)); the owner merges.
- **Three recorded results** approve a release, kept in `reviews/<id>/<version>.yml` (written by
  `tools/review_record.py`, schema `schema/review.schema.json`):
  - **package check:** the ZIP as data (size, SHA-256, ZIP safety, `mod.yml`, `listing.yml` and its images, the
    cook rules of `tools/cook_check.py`, an add-on's target, the numbers against every other mod in the registry);
    CI runs it on
    every pull request (`tools/check_pr.py`), the review again on its own download;
  - **Studio check:** `oymap mod check` with no problems on one fixture (the candidate and the releases it needs) and
    `oymap audit` with no errors on each new map;
  - **gameplay review:** the game plays the fixture under Standard and under MAW, each with a save and a reload.

  The record also keeps the game's commit, the `oymap` binary's SHA-256, the mod Lua API revision the scripts were
  read against, the dependencies' versions and the reviewer. The publish build refuses an approved release without a
  matching record whose three results passed; `reviews/exempt.yml` lists the releases merged before records existed
  (Bloodmoon Isle 1.0.0 and 1.0.1) and those approved before the cook rule (1.1.0), and nothing is added to it.
- **Translation add-ons** (`translation_for` in `mod.yml`) hold only `mod.yml`, `languages/<language>/text/mod.po`
  and optionally `listing.yml` with `listing/<name>.png`, at most 512 files, and their target must be in the
  registry. Without a `listing.yml` the registry derives one: "<language> translation of <target>", the target's
  preview, tag `translation`. The index marks their releases with `translation_for` and `languages`.
- On a merge, CI mirrors the ZIP to a release of this repository (tag `sha256-<hash>`), re-encodes the listing images,
  builds `index.json` and the website, signs `index.json` after the owner approves the `publish` deployment, and
  deploys to GitHub Pages.

| Path | What it is |
|---|---|
| `mods/` | the entries |
| `reviews/` | the review records (`<id>/<version>.yml`) and `exempt.yml` |
| `schema/` | `entry.schema.json` (an entry), `listing.schema.json` (a mod's `listing.yml`, copied from the game's `openyamm-studio/schema/`; CI compares them), `index.schema.json` (the published index), `review.schema.json` (a review record) |
| `tools/` | Python 3 (PyYAML, jsonschema, Pillow, `tools/requirements.txt`): the check, the bot, the site build, the signature check, and the review's tools (`fetch_release.py`, `review_fixture.py`, `review_mount.py`, `review_scenarios.py`, `review_record.py`) |
| `tests/` | the tools' tests and their fixtures, no network: `python3 -m unittest discover -s tests` (CI runs them on every pull request) |
| `site/` | the website's templates, CSS and JavaScript (no third-party scripts, fonts or trackers) |
| `keys/mod_registry_ed25519.pub` | the public key the game checks `index.json` with (key slot 3) |
| `registry.yml` | settings: site URL, custom domain, discussion category |

## Workflows

| Workflow | When | What |
|---|---|---|
| `check.yml` | pull requests (for the bot's, after the owner approves the run) | runs the tools' tests (a release may still wait for its review record; a record that is there must match); the package check: downloads each new release, checks size, SHA-256, ZIP safety and the game's file rules, `mod.yml`, `listing.yml` and images, the game's address rules, the cook rules, an add-on's target, overlaps with every other mod (`allocations.json` plus each release in `mods/` it does not list yet), and a review record the pull request carries; job summary. No secrets, read-only. |
| `submission.yml` | an issue with the `submission` label is opened or edited | the bot: form to pull request, the same check's result commented on the issue and the pull request |
| `publish.yml` | push to main, daily, on demand | the tools' tests with every release required to have its review record, and the same gate in `publish_prepare.py` before its first write; mirror, discussions, index, images, `allocations.json`, site (refused when a release has no passing review record, an address fails the game's rules, or a release not signed yet overlaps another mod's numbers); signs `index.json` in the `publish` environment (owner's approval; only when the index changed) and deploys to Pages |
| `comments.yml` | discussion events, hourly | `comments.json` (likes and the latest 20 comments per mod, plain text) to the `data` branch; redeploys when it changed |

The `data` branch holds generated files between runs: `comments.json`, the last signed `index.json` with its
`.sig`, and `release_cache.json`. A run whose index equals the signed one reuses it, so daily and comment refreshes
need no approval.

**The release cache.** An approved ZIP never changes, so `release_cache.json` keeps each release's metadata
(what `mod.yml` declares, the listing, languages, id ranges, map numbers) by its SHA-256. A publish downloads only releases not in the
cache, keeps the newest listing's re-encoded images when their SHA-256 matches the cache, and takes the mirror's
names from it; a cached release whose mirror is missing is a warning, not a failure (cache format 2 since each
release's `lua_api` joined it: a cache of format 1 is read again from the ZIPs once). The build also checks the
game's limits (index 4 MiB, 4096 mods, 256 releases a mod, and the per-mod list limits of
`game/mods/ModRegistry.*`): an error past a limit, a warning from 75 %; and every address in the index against the
game's own URL rules (`registry_lib.client_url_problem`, `parseHttpsUrl` in `game/mods/ModRegistry.cpp`; shared
cases in `tests/fixtures/client_urls.json`), since one address the game refuses makes it refuse the whole index.

## The published files

- `index.json` (format 1) and `index.json.sig`: every mod with its listing text, image URLs (re-encoded PNGs: preview
  1280x720 and 640x360, gallery 1600x900 and 480x270), page, discussion, and each release's version, api, worlds,
  requires (with `below` when the mod sets an upper bound), save schema, `lua_api` (the mod Lua API its scripts
  need: `{"version": "1.0", "features": {"observers": 1}}`, or `null` when `mod.yml` declares none), size, SHA-256
  and URLs (the mirror first, then the modder's). `likes` and `downloads` are
  the counts at the time of signing. The signature is the updater's format, `{"key": 3, "algorithm": "ed25519", "signature":
  "<base64>"}` over the exact bytes; check it with `python3 tools/verify_index.py index.json index.json.sig`.
- `stats.json`: likes and download counts per mod, fresh (unsigned).
- `allocations.json` (format 1, unsigned): per mod, its id ranges per lookup table (`ranges.<lookup>: [[begin,
  end], ...]`, the game's lookup names, MAW's `monster_names` as `placed_monster_names`), the map numbers of its new
  maps and its published releases (every mod is listed, also one without numbers). The package check refuses a
  release whose ranges or map numbers overlap another mod's in the whole registry: this file plus each release in
  `mods/` it does not list yet, read from its ZIP (all of them when the file cannot be read). The publish refuses a
  release not in the signed index yet that overlaps any other (concurrent submissions merged one after the other);
  an overlap among published releases only is a warning, and one the owner accepted (`accepted_overlaps` in
  `reviews/exempt.yml`) is left out. Modders read it before choosing `idRanges`.
- `comments.json`: per mod, its discussion, its likes and the latest 20 comments as plain text with author, date
  and link.
- `mods/<id>/`: a page per mod; `submit/`, `modders/`.

## Likes, downloads and comments

Popularity is likes and downloads; there is no rating service.

- **Likes** are the thumbs-up reactions on the opening post of each mod's discussion in this repository. Players like
  a mod on GitHub or on the mod's page through [giscus](https://giscus.app) (the discussion embedded with its
  reactions bar). `publish.yml` and `comments.yml` read them with GraphQL.
- **Downloads** are the release asset counts: the mirror's plus the modder's own when it is a GitHub release.
- `index.json` carries both as of its signing; `stats.json` carries fresh ones (daily, and whenever likes or
  comments change). Sorting on the site: most liked, newest, most downloaded, name.
- **Comments** are the discussion's comments: shown on the mod's page by giscus, and as plain text in
  `comments.json` (for the game, and for the page until giscus is installed).

## Privacy

Checking for mods contacts GitHub. The site loads nothing from other hosts, except a mod page's comments section,
which loads giscus from giscus.app; it sets no cookies of its own.

## Custom domain

The site moves to `mods.jasicek.net` in three steps:

1. DNS: `mods.jasicek.net CNAME pjasicek.github.io`.
2. `gh api -X PUT repos/pjasicek/openyamm-mods/pages -f cname=mods.jasicek.net`, then, once GitHub has issued the
   certificate, `gh api -X PUT repos/pjasicek/openyamm-mods/pages -F https_enforced=true`.
3. In `registry.yml`: `custom_domain: mods.jasicek.net` and `site_url: https://mods.jasicek.net/`; push. The next
   publish re-signs `index.json` with the new URLs (approve the deployment).

## Owner's setup (done once)

- Pages: built by Actions. Discussions on, with a category named `Mods` (Settings, Discussions; GitHub's API cannot
  create one: until it exists, discussions open in `General` and move to `Mods` on the next publish).
- Actions: workflow permissions read-only by default, "Allow GitHub Actions to create and approve pull requests" on
  (the bot opens pull requests).
- Environment `publish`: required reviewer the owner, deployment branch `main` only, secret `MOD_REGISTRY_KEY` (the
  PEM private key; its public half is `keys/mod_registry_ed25519.pub`).
- Label `submission` (the issue form applies it).
- The [giscus GitHub App](https://github.com/apps/giscus), installed on this repository only (mod pages' comments
  and likes). Until it is installed, the pages show `comments.json` and a link to the discussion.
