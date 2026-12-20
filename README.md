# OpenYAMM mod registry

The list of reviewed mods for [OpenYAMM](https://github.com/pjasicek/openyamm), and the website and signed
`index.json` built from it: **https://pjasicek.github.io/openyamm-mods/**

**Submissions open with the OpenYAMM release that ships the in-game mod browser.** How to submit:
[CONTRIBUTING.md](CONTRIBUTING.md). The modding guide is in the game's repository,
[devdocs/modding](https://github.com/pjasicek/openyamm/tree/main/devdocs/modding), published with the next release.

## How it works

- `mods/<id>.yml`: one file per mod (id, contact, repository, and each approved release's version, URL, SHA-256 and
  size). Everything else (name, api, worlds, requires, the listing) comes from the ZIP itself.
- A modder submits through the issue form; a bot opens the pull request; CI checks the ZIP; the owner's review agent
  plays the mod ([REVIEW_AGENT.md](REVIEW_AGENT.md)); the owner merges.
- On a merge, CI mirrors the ZIP to a release of this repository (tag `sha256-<hash>`), re-encodes the listing images,
  builds `index.json` and the website, signs `index.json` after the owner approves the `publish` deployment, and
  deploys to GitHub Pages.

| Path | What it is |
|---|---|
| `mods/` | the entries |
| `schema/` | `entry.schema.json` (an entry), `listing.schema.json` (a mod's `listing.yml`, copied from the game's `openyamm-studio/schema/`; CI compares them), `index.schema.json` (the published index) |
| `tools/` | Python 3 (PyYAML, jsonschema, Pillow, `tools/requirements.txt`): the check, the bot, the site build, the signature check |
| `site/` | the website's templates, CSS and JavaScript (no third-party scripts, fonts or trackers) |
| `keys/mod_registry_ed25519.pub` | the public key the game checks `index.json` with (key slot 3) |
| `registry.yml` | settings: site URL, custom domain, discussion category |

## Workflows

| Workflow | When | What |
|---|---|---|
| `check.yml` | pull requests, and started by the bot | downloads each new release, checks size, SHA-256, ZIP safety, `mod.yml`, `listing.yml` and images; job summary. No secrets, read-only. |
| `submission.yml` | an issue with the `submission` label is opened or edited | the bot: form to pull request, check result commented on the issue and the pull request, then starts `check.yml` on the branch |
| `publish.yml` | push to main, daily, on demand | mirror, discussions, index, images, site; signs `index.json` in the `publish` environment (owner's approval; only when the index changed) and deploys to Pages |
| `comments.yml` | discussion events, hourly | `comments.json` (likes and the latest 20 comments per mod, plain text) to the `data` branch; redeploys when it changed |

The `data` branch holds generated files between runs: `comments.json` and the last signed `index.json` with its
`.sig`. A run whose index equals the signed one reuses it, so daily and comment refreshes need no approval.

## The published files

- `index.json` (format 1) and `index.json.sig`: every mod with its listing text, image URLs (re-encoded PNGs: preview
  1280x720 and 640x360, gallery 1600x900 and 480x270), page, discussion, and each release's version, api, worlds,
  requires, save schema, size, SHA-256 and URLs (the mirror first, then the modder's). `likes` and `downloads` are
  the counts at the time of signing. The signature is the updater's format, `{"key": 3, "algorithm": "ed25519", "signature":
  "<base64>"}` over the exact bytes; check it with `python3 tools/verify_index.py index.json index.json.sig`.
- `stats.json`: likes and download counts per mod, fresh (unsigned).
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
