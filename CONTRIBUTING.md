# Submitting a mod

Submissions open with the OpenYAMM release that ships the in-game mod browser. Until then the form is open for
trying the flow, and the owner may hold submissions until that release.

## Before you submit

- Make the mod with OpenYAMM's content mod format (`mod.yml` with `format: 2`). The modding guide is in the game's
  repository, [devdocs/modding](https://github.com/pjasicek/openyamm/tree/main/devdocs/modding), published with the
  next OpenYAMM release.
- Add `listing.yml` beside `mod.yml`, with its images in a `listing/` folder: a one-line summary, a description,
  what the mod adds, tags, a preview and a gallery. Its rules are in
  [schema/listing.schema.json](schema/listing.schema.json) and on the website's
  [For modders](https://pjasicek.github.io/openyamm-mods/modders/) page.
- Pack one ZIP with one folder named after the mod's id (or `mod.yml` at the top). It may hold only these file types:
  `yml lua blv odm lighting lamps landshade nav render po png wav glb oytex txt md`. No links, no absolute paths,
  no `..`, no two names that differ only in case; at most 512 MiB packed, 1 GiB unpacked, 256 MiB a file and 4096
  files (the game's own installer limits). Name a licence file `LICENSE.txt` or `LICENSE.md`. OpenYAMM's
  `oymap mod zip <mod folder> --out dist` makes such a ZIP after the game's own checks, with the same bytes every
  time.
- A mod made to teach rather than to play sets `example: true` in its listing: the site and the game mark it as an
  example and list it after the others.
- Put the ZIP on a release of your own GitHub, GitLab or Codeberg repository. Any HTTPS link that returns the ZIP
  itself works; Google Drive and Dropbox links are discouraged (they show a warning page for large files and break
  when you move the file).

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
2. **The automatic check** (the "Registry check" on the pull request) downloads the ZIP again, checks its size and
   SHA-256, unpacks it under the rules above, and reads `mod.yml` (format 2, id, version, api, worlds, requires) and
   `listing.yml` (against the schema; every image a decodable PNG of the right size). It runs nothing from the ZIP.
   It does **not** play the mod: that is the review's job.
3. **The review.** Every few days the registry's owner runs a review of pending mods
   ([REVIEW_AGENT.md](REVIEW_AGENT.md)): it reads the whole mod, every script in full, plays it in OpenYAMM with a
   headless scenario that switches it on and loads its maps, and looks at the listing. It comments a verdict:
   approve, approve after fixes, or reject with reasons.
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
