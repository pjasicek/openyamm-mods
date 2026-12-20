#!/usr/bin/env python3
"""Builds the published site: index.json, allocations.json, stats.json, comments.json, the re-encoded images and the
website.

    python3 tools/build_site.py --state state.json --data <data branch folder> --out public/ \\
        [--cache-out release_cache.json]

A release is read once: its metadata (manifest facts, listing, id ranges, map numbers) is cached by its SHA-256 in
the data branch's release_cache.json. Only a release the cache lacks is downloaded (the mirror first), checked against
its pinned size and SHA-256 and read as CI reads it; one whose download fails then stops the publish, but a cached
historical release is never fetched again. The newest release of each mod gives its listing; its images are
re-encoded to fixed PNG sizes, so neither the game nor a browser ever decodes a modder's own image file. Re-encoded
images already published are fetched from the site and kept when their SHA-256 matches the cache; otherwise the ZIP
is read again. --cache-out writes the updated cache and prints cache_changed=true|false to $GITHUB_OUTPUT.

A translation add-on without listing.yml gets a listing derived from the mod it translates (its preview) and its
languages. allocations.json lists every mod's published id ranges and map numbers, for `oymap mod check` and the pull
request check. The publish fails when a release lacks a passing review record (reviews/, REVIEW_AGENT.md), when the
index passes one of the game's limits (game/mods/ModRegistry.*; from 75 % of a limit it warns), when an address in it
fails the game's own URL rules (registry_lib.client_url_problem), or when a release not in the signed index yet
overlaps another mod's id ranges or map numbers in the whole registry (an overlap among published releases only is a
warning). Each release carries its mod.yml lua_api ({"version", "features"} or null) for the game's mod browser.

index.json is signed by a separate job. When the index's content equals the signed index already published (the
data branch's index.json, ignoring the build time, the likes and the download counts), that signed file and its signature are
reused and no new signature is needed: the daily and comment refreshes then publish without the owner's approval.
Fresh likes and download counts are always in stats.json. Prints needs_signature=true|false to $GITHUB_OUTPUT.
"""
import argparse
import datetime
import hashlib
import html
import json
import os
import shutil
import string
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import registry_lib as lib  # noqa: E402

INDEX_FORMAT = 1
ALLOCATIONS_FORMAT = 1
TEMPLATES = lib.ROOT / "site" / "templates"
STATIC = lib.ROOT / "site" / "static"
# name: (width, height) of every re-encoded image.
PREVIEW_SIZE = (1280, 720)
PREVIEW_THUMB_SIZE = (640, 360)
GALLERY_SIZE = (1600, 900)
GALLERY_THUMB_SIZE = (480, 270)
VOLATILE_KEYS = ("generated", "downloads", "likes")


# Reading the releases

def read_release(entry, release, mirror, images):
    """Downloads a release (mirror first), checks it and returns check_release_zip's result."""
    urls = [mirror["url"], release["url"]] if mirror else [release["url"]]
    problems = []
    for url in urls:
        report = lib.Report(f"{entry['id']} {release['version']}")
        result = lib.check_release(entry["id"], dict(release, url=url), report, images=images)
        if result and report.ok:
            return result
        problems.append(f"{url}: " + "; ".join(report.errors))
    raise lib.RegistryError(f"{entry['id']} {release['version']} cannot be read:\n" + "\n".join(problems))


def reencode(image, size, path):
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    picture = image.convert("RGBA")
    background = Image.new("RGBA", picture.size, (0, 0, 0, 255))
    background.alpha_composite(picture)
    background.convert("RGB").resize(size, Image.LANCZOS).save(path, format="PNG", optimize=True)


def paragraphs(text):
    """Plain text paragraphs: a blank line separates them; a single line break inside one is wrapping."""
    blocks = [" ".join(line.strip() for line in block.splitlines() if line.strip())
              for block in text.replace("\r\n", "\n").split("\n\n")]
    return [block for block in blocks if block]


def file_sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Builder:
    """Builds the mods of the index, reading each release from the cache when it can."""

    def __init__(self, settings, state, cache, out):
        self.settings = settings
        self.site = settings["site_url"]
        self.state = state
        self.cache = cache  # {sha256: release metadata}
        self.used = {}      # the cache entries of this build's releases
        self.out = out
        self.log = []
        self.built = {}     # mod id -> its index object

    def mirror(self, mod_id, version):
        return ((self.state["mods"].get(mod_id) or {}).get("releases") or {}).get(version)

    def metadata(self, entry, release, images=None):
        """A release's metadata: from the cache, else read from its ZIP (images collects its listing pictures)."""
        cached = self.used.get(release["sha256"]) or self.cache.get(release["sha256"])
        if cached is not None and images is None and cached.get("version") == release["version"]:
            self.used[release["sha256"]] = cached
            return cached
        images = {} if images is None else images
        result = read_release(entry, release, self.mirror(entry["id"], release["version"]), images)
        meta = lib.release_metadata(release, result)
        if cached is not None and cached.get("images"):
            meta["images"] = cached["images"]
        self.used[release["sha256"]] = meta
        self.log.append(f"read {entry['id']} {release['version']} from its ZIP")
        return meta

    def published_images(self, mod_id, version, hashes):
        """The re-encoded images of this release already on the site, written into out/ when every SHA-256 matches
        the cache. False when one is missing or differs."""
        folder = self.out / "images" / mod_id / version
        fetched = []
        workdir = Path(tempfile.mkdtemp(prefix="oyreg-images-"))
        try:
            for name, sha256 in sorted(hashes.items()):
                path = workdir / name
                try:
                    digest, _size, _url = lib.download(f"{self.site}images/{mod_id}/{version}/{name}", path,
                                                       max_bytes=lib.MAX_IMAGE_BYTES)
                except lib.RegistryError:
                    return False
                if digest != sha256:
                    return False
                fetched.append(path)
            folder.mkdir(parents=True, exist_ok=True)
            for path in fetched:
                shutil.copyfile(path, folder / path.name)
            return True
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def listing_images(self, entry, release, meta):
        """Writes the newest release's re-encoded images into out/images/<id>/<version>/."""
        mod_id, version = entry["id"], release["version"]
        listing = meta["listing"]
        names = ["preview.png", "preview-thumb.png"]
        names += [f"gallery-{n}{suffix}.png" for n in range(1, len(listing.get("gallery", [])) + 1)
                  for suffix in ("", "-thumb")]
        hashes = meta.get("images") or {}
        if sorted(hashes) == sorted(names) and self.published_images(mod_id, version, hashes):
            return
        images = {}
        meta = self.metadata(entry, release, images)
        folder = self.out / "images" / mod_id / version
        reencode(images[listing["preview"]], PREVIEW_SIZE, folder / "preview.png")
        reencode(images[listing["preview"]], PREVIEW_THUMB_SIZE, folder / "preview-thumb.png")
        for number, item in enumerate(listing.get("gallery", []), start=1):
            reencode(images[item["image"]], GALLERY_SIZE, folder / f"gallery-{number}.png")
            reencode(images[item["image"]], GALLERY_THUMB_SIZE, folder / f"gallery-{number}-thumb.png")
        meta["images"] = {name: file_sha256(folder / name) for name in names}

    def derived_listing(self, entry, release, meta):
        """The listing of a translation add-on without listing.yml: its target's preview, its languages."""
        target = self.built.get(meta["translation_for"])
        if target is None:
            raise lib.RegistryError(f"{entry['id']} translates {meta['translation_for']}, which is not in the "
                                    "registry")
        languages = [lib.language_name(code) for code in meta["languages"]]
        language_text = ", ".join(languages[:-1]) + " and " + languages[-1] if len(languages) > 1 else languages[0]
        description = meta["description"].strip()
        if len(description) < 20:
            description = (f"{language_text} text for {target['name']}. Install {target['name']} too: the "
                           "translation is on whenever it is, in the game's language setting.")
        folder = self.out / "images" / entry["id"] / release["version"]
        folder.mkdir(parents=True, exist_ok=True)
        target_folder = self.out / target["preview"]["url"][len(self.site):]
        shutil.copyfile(target_folder, folder / "preview.png")
        shutil.copyfile(self.out / target["preview"]["thumb"][len(self.site):], folder / "preview-thumb.png")
        return {"summary": f"{language_text} translation of {target['name']}"[:120],
                "description": description,
                "adds": [f"{language} text for {target['name']}"[:100] for language in languages][:12],
                "tags": ["translation"], "preview": None, "gallery": [],
                "links": {"source": entry["repository"]} if entry.get("repository") else {}}

    def build_mod(self, entry):
        mod_id = entry["id"]
        site = self.site
        mod_state = self.state["mods"].get(mod_id)
        releases = sorted(entry["releases"], key=lambda r: lib.version_key(r["version"]), reverse=True)
        records = []
        metas = []
        for release in releases:
            meta = self.metadata(entry, release)
            metas.append(meta)
            mirror = self.mirror(mod_id, release["version"])
            record = {
                "version": release["version"],
                "api": meta["api"],
                "worlds": meta["worlds"],
                "requires": meta["requires"],
                "save_schema": meta["save_schema"],
                "lua_api": meta.get("lua_api"),
                "size": release["size"],
                "sha256": release["sha256"],
                "urls": ([mirror["url"]] if mirror else []) + [release["url"]],
                "published": mirror["published"] if mirror else None,
            }
            if meta.get("translation_for"):
                record["translation_for"] = meta["translation_for"]
                record["languages"] = meta["languages"]
            records.append(record)
        newest, newest_meta = releases[0], metas[0]
        if newest_meta["listing"] is not None:
            self.listing_images(entry, newest, newest_meta)
            newest_meta = self.used[newest["sha256"]]
            listing = newest_meta["listing"]
        else:
            listing = self.derived_listing(entry, newest, newest_meta)
        folder = f"images/{mod_id}/{newest['version']}/"
        gallery = [{"url": f"{site}{folder}gallery-{number}.png", "thumb": f"{site}{folder}gallery-{number}-thumb.png",
                    "width": GALLERY_SIZE[0], "height": GALLERY_SIZE[1], "caption": item["caption"]}
                   for number, item in enumerate(listing.get("gallery", []), start=1)]
        downloads = sum(r["downloads"] for r in (mod_state or {}).get("releases", {}).values())
        discussion = (mod_state or {}).get("discussion") or {}
        mod = {
            "id": mod_id,
            "name": newest_meta["name"],
            "author": newest_meta["author"],
            "summary": listing["summary"],
            "example": bool(listing.get("example", False)),
            "description": "\n\n".join(paragraphs(listing["description"])),
            "adds": listing.get("adds", []),
            "tags": listing["tags"],
            "links": listing.get("links", {}),
            "preview": {"url": f"{site}{folder}preview.png", "thumb": f"{site}{folder}preview-thumb.png",
                        "width": PREVIEW_SIZE[0], "height": PREVIEW_SIZE[1]},
            "gallery": gallery,
            "page": f"{site}mods/{mod_id}/",
            "discussion": discussion.get("url"),
            "discussion_number": discussion.get("number"),
            "updated": records[0]["published"],
            "likes": discussion.get("likes", 0),
            "downloads": downloads,
            "releases": records,
        }
        if newest_meta.get("translation_for"):
            mod["translation_for"] = newest_meta["translation_for"]
        self.built[mod_id] = mod
        return mod, metas

    def build_all(self, entries):
        """Every mod, the mods an add-on translates before the add-on. Returns (mods, {id: [metadata]})."""
        def is_addon(entry):
            newest = max(entry["releases"], key=lambda r: lib.version_key(r["version"]))
            return bool(self.metadata(entry, newest).get("translation_for"))
        ordered = sorted(entries, key=lambda entry: (is_addon(entry), entry["id"]))
        built = [self.build_mod(entry) for entry in ordered]
        order = {entry["id"]: index for index, entry in enumerate(entries)}
        built.sort(key=lambda item: order[item[0]["id"]])
        return [mod for mod, _ in built], {mod["id"]: metas for mod, metas in built}


def allocations_document(metadata_by_mod, now):
    return {"format": ALLOCATIONS_FORMAT, "generated": now,
            "description": "Every mod's id ranges (mod.yml idRanges, per lookup, from every published release) and "
                           "the map numbers its new maps take (map_stats). The game refuses two mods whose ranges "
                           "of one lookup overlap: choose numbers outside all of these.",
            "mods": lib.build_allocations(metadata_by_mod)}


# index.json and its signature

def fingerprint(index):
    def strip(value):
        if isinstance(value, dict):
            return {k: strip(v) for k, v in value.items() if k not in VOLATILE_KEYS}
        if isinstance(value, list):
            return [strip(v) for v in value]
        return value
    return hashlib.sha256(json.dumps(strip(index), sort_keys=True).encode()).hexdigest()


def published_releases(signed_index):
    """The SHA-256 of every release in the signed index already published (the data branch's index.json); an empty
    set when there is none."""
    try:
        previous = json.loads(signed_index.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(previous, dict):
        return set()
    return {release.get("sha256") for mod in (previous.get("mods") or []) if isinstance(mod, dict)
            for release in (mod.get("releases") or []) if isinstance(release, dict)}


def index_bytes(index):
    return (json.dumps(index, indent=1, ensure_ascii=False) + "\n").encode("utf-8")


# The website

# The Content-Security-Policy of every page: nothing from other hosts. A mod page with comments also allows giscus
# (its script and its frame, which loads the discussion from GitHub), the one third-party script on the site.
CSP = ("default-src 'self'; img-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; "
       "frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
CSP_GISCUS = ("default-src 'self'; img-src 'self'; style-src 'self' 'unsafe-inline'; "
              "script-src 'self' https://giscus.app; connect-src 'self'; frame-src https://giscus.app; "
              "object-src 'none'; base-uri 'none'; form-action 'none'")


def page(settings, root, title, description, content, body_class="", giscus=False):
    template = string.Template(TEMPLATES.joinpath("base.html").read_text(encoding="utf-8"))
    return template.substitute(
        title=html.escape(title), description=html.escape(description), root=root, content=content,
        csp=CSP_GISCUS if giscus else CSP, body_class=body_class,
        privacy=html.escape(settings["privacy"]), repository=html.escape(settings["repository"]),
        game_url=html.escape(settings["game_url"]))


def fragment(name, **values):
    return string.Template(TEMPLATES.joinpath(name).read_text(encoding="utf-8")).substitute(**values)


def e(text):
    return html.escape(str(text), quote=True)


def worlds_text(worlds):
    return ", ".join(w.upper() for w in worlds) or "any"


def relative(site, url, root):
    """A URL on this site written relative to the page, so the site works under any domain."""
    return root + url[len(site):] if url.startswith(site) else url


def stat_line(mod):
    return (f'<span class="likes" title="Likes: thumbs up on the mod\'s discussion">\U0001F44D '
            f'<span data-stat="likes">{mod["likes"]}</span></span>'
            f'<span><span data-stat="downloads">{mod["downloads"]}</span> downloads</span>')


EXAMPLE_BADGE = ('<span class="badge example" title="Made to show how content mods are built, not a full '
                 'adventure">Example</span>')


def front_page(settings, index):
    site = settings["site_url"]
    cards = []
    # Example mods come after the real ones, whatever the sort (app.js keeps that order).
    for mod in sorted(index["mods"], key=lambda m: m.get("example", False)):
        newest = mod["releases"][0]
        search = " ".join([mod["name"], mod["author"], mod["summary"], " ".join(mod["tags"]), mod["id"]]).lower()
        example = mod.get("example", False)
        cards.append(f"""
<article class="card" data-mod="{e(mod['id'])}" data-name="{e(mod['name'].lower())}" data-search="{e(search)}"
  data-tags="{e(' '.join(mod['tags']))}" data-updated="{e(mod['updated'] or '')}" data-downloads="{mod['downloads']}"
  data-likes="{mod['likes']}" data-example="{'1' if example else '0'}">
  <a class="thumb" href="mods/{e(mod['id'])}/"><img src="{e(relative(site, mod['preview']['thumb'], ''))}" alt=""
    width="640" height="360" loading="lazy"></a>
  <div class="body">
    <h3><a href="mods/{e(mod['id'])}/">{e(mod['name'])}</a>{' ' + EXAMPLE_BADGE if example else ''}</h3>
    <div class="by">by {e(mod['author'] or 'unknown')} &middot; version {e(newest['version'])}</div>
    <p class="summary">{e(mod['summary'])}</p>
    <div class="meta">{stat_line(mod)}</div>
    <div class="meta"><span>{e(worlds_text(newest['worlds']))}</span><span>API {e(newest['api'])}</span></div>
  </div>
</article>""")
    used = sorted({tag for mod in index["mods"] for tag in mod["tags"]})
    tag_buttons = ['<button class="tag" type="button" data-tag="" aria-pressed="true">all</button>']
    tag_buttons += [f'<button class="tag" type="button" data-tag="{e(t)}" aria-pressed="false">{e(t)}</button>'
                    for t in used]
    content = f"""
<section class="hero">
  <h1>Mods for OpenYAMM</h1>
  <p>New maps, quests, items and more for Might and Magic VI, VII and VIII in OpenYAMM. Every release is reviewed
  before it is listed. Install a mod from the game's Mods screen, or by hand.</p>
  <p class="notice">Submissions open with the OpenYAMM release that ships the in-game mod browser.
  <a href="submit/">How to submit a mod</a>.</p>
</section>
<div class="controls">
  <input id="search" type="search" placeholder="Search mods" aria-label="Search mods" autocomplete="off">
  <select id="sort" aria-label="Sort">
    <option value="liked">Most liked</option>
    <option value="newest">Newest</option>
    <option value="downloads">Most downloaded</option>
    <option value="name">Name</option>
  </select>
</div>
<div class="tags" role="group" aria-label="Filter by tag">{''.join(tag_buttons)}</div>
<p class="count" id="count">{len(cards)} mods</p>
<div class="cards">{''.join(cards)}
</div>
<p class="empty" id="empty" hidden>No mod matches.</p>"""
    return page(settings, "", "OpenYAMM Mods", "Reviewed mods for OpenYAMM: maps, quests, items and more.",
                content, "front")


def requirement_text(requirement):
    """A requirement as the game applies it: at or above its version and, with `below`, under that one."""
    if requirement.get("below"):
        return f"{requirement['mod']} {requirement['version']} or newer, below {requirement['below']}"
    return f"{requirement['mod']} {requirement['version']} or newer"


def size_text(size):
    return f"{size / (1024 * 1024):.1f} MiB" if size >= 1024 * 1024 else f"{max(1, size // 1024)} KiB"


def giscus_block(settings, mod, repository_id, giscus_on):
    """The mod's discussion embedded with giscus (comments and the reactions bar), mapped by discussion number."""
    if not (repository_id and mod.get("discussion_number")) or not giscus_on:
        return ""
    return f"""
<div class="giscus-wrap"><script src="https://giscus.app/client.js" data-repo="{e(settings['repository'])}"
  data-repo-id="{e(repository_id)}" data-mapping="number" data-term="{mod['discussion_number']}"
  data-strict="1" data-reactions-enabled="1" data-emit-metadata="0" data-input-position="top" data-theme="dark"
  data-lang="en" data-loading="lazy" crossorigin="anonymous" async></script></div>
<p class="hint">Comments and likes are loaded from giscus.app and GitHub; posting needs a GitHub account.</p>"""


def mod_page(settings, mod, comments, repository_id, giscus_on):
    site = settings["site_url"]
    root = "../../"
    newest = mod["releases"][0]
    description = "".join(f"<p>{e(p)}</p>" for p in mod["description"].split("\n\n"))
    adds = "".join(f"<li>{e(item)}</li>" for item in mod["adds"])
    gallery = "".join(f"""
<figure><a class="shot" href="{e(relative(site, shot['url'], root))}" data-caption="{e(shot['caption'])}">
  <img src="{e(relative(site, shot['thumb'], root))}" alt="{e(shot['caption'])}" width="480" height="270"
    loading="lazy"></a><figcaption>{e(shot['caption'])}</figcaption></figure>""" for shot in mod["gallery"])
    links = "".join(f'<li><a href="{e(url)}" rel="nofollow noopener">{e(kind.capitalize())}</a></li>'
                    for kind, url in mod["links"].items())
    requires = ", ".join(requirement_text(r) for r in newest["requires"]) or "nothing"
    if newest.get("translation_for"):
        target = newest["translation_for"]
        requires = (f'<a href="{root}mods/{e(target)}/">{e(target)}</a> (a translation of it: '
                    f'{e(", ".join(lib.language_name(code) for code in newest.get("languages", [])))})')
    else:
        requires = e(requires)
    versions = "".join(f"""
<tr><td>{e(r['version'])}</td><td>{e(r['api'])}</td><td>{e(worlds_text(r['worlds']))}</td><td>{size_text(r['size'])}</td>
<td>{e((r['published'] or '')[:10])}</td><td><code>{e(r['sha256'])}</code></td>
<td>{' &middot; '.join(f'<a href="{e(url)}" rel="nofollow">{"mirror" if n == 0 and len(r["urls"]) > 1 else "original"}</a>'
                      for n, url in enumerate(r['urls']))}</td></tr>""" for r in mod["releases"])
    mod_comments = (comments.get("mods") or {}).get(mod["id"], {}).get("comments", [])
    if mod_comments:
        comment_items = "".join(f"""
<li class="comment"><header><strong>{e(c['author'])}</strong><time datetime="{e(c['date'])}">{e(c['date'][:10])}</time>
<a href="{e(c['url'])}" rel="nofollow noopener">link</a></header><p>{e(c['text'])}</p></li>""" for c in mod_comments)
        comment_block = f'<ol class="comments">{comment_items}</ol>'
    else:
        comment_block = '<p class="hint">No comments yet.</p>'
    discussion = mod.get("discussion")
    comment_link = (f'<p><a class="button" href="{e(discussion)}" rel="noopener">Like or comment on GitHub</a>'
                    '</p>' if discussion else "")
    giscus = giscus_block(settings, mod, repository_id, giscus_on)
    content = f"""
<div class="crumbs"><a href="{root}">Mods</a> &rsaquo; {e(mod['name'])}</div>
<h1>{e(mod['name'])}{' ' + EXAMPLE_BADGE if mod.get('example') else ''}</h1>
{'<p class="notice">An example mod: small, made to show how content mods are built.</p>' if mod.get('example') else ''}
<div class="mod-head" data-mod="{e(mod['id'])}">
  <img class="preview" src="{e(relative(site, mod['preview']['url'], root))}" alt="" width="1280" height="720">
  <div class="side">
    <p class="summary">{e(mod['summary'])}</p>
    <div class="meta">{stat_line(mod)}</div>
    <dl class="facts">
      <dt>Author</dt><dd>{e(mod['author'] or 'unknown')}</dd>
      <dt>Version</dt><dd>{e(newest['version'])}{' (' + e(newest['published'][:10]) + ')' if newest['published'] else ''}</dd>
      <dt>Worlds</dt><dd>{e(worlds_text(newest['worlds']))}</dd>
      <dt>Content API</dt><dd>{e(newest['api'])}: a game with content API {e(newest['api'])} to {e(newest['api'].split('.')[0])}.x</dd>
      <dt>Requires</dt><dd>{requires}</dd>
      <dt>Size</dt><dd>{size_text(newest['size'])}</dd>
      <dt>Tags</dt><dd>{' '.join(f'<a class="tag" href="{root}?tag={e(t)}">{e(t)}</a>' for t in mod['tags'])}</dd>
    </dl>
    <p><a class="button" href="{e(newest['urls'][0])}" rel="nofollow">Download {e(newest['version'])}</a></p>
    <p class="hint">Install it from the game's Mods screen, or unpack the ZIP into your OpenYAMM <code>mods</code>
    folder and switch it on there. SHA-256 <code>{e(newest['sha256'][:16])}&hellip;</code></p>
  </div>
</div>
<h2>About</h2>
<div class="description">{description}</div>
{f'<h2>What it adds</h2><ul class="adds">{adds}</ul>' if adds else ''}
{f'<h2>Screenshots</h2><div class="gallery">{gallery}</div>' if gallery else ''}
{f'<h2>Links</h2><ul>{links}</ul>' if links else ''}
<h2>Versions</h2>
<div class="table-wrap"><table>
<thead><tr><th>Version</th><th>API</th><th>Worlds</th><th>Size</th><th>Listed</th><th>SHA-256</th><th>Download</th></tr></thead>
<tbody>{versions}</tbody></table></div>
<h2>Comments</h2>
{comment_link}
{giscus or comment_block}"""
    return page(settings, root, f"{mod['name']} - OpenYAMM Mods", mod["summary"], content, "mod",
                giscus=bool(giscus))


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state", required=True, help="state.json from tools/publish_prepare.py")
    parser.add_argument("--data", required=True, help="the data branch's files (may be empty)")
    parser.add_argument("--out", required=True, help="a new folder for the site")
    parser.add_argument("--cache-out", help=f"write the updated {lib.RELEASE_CACHE_NAME} here")
    args = parser.parse_args()

    settings = lib.load_settings()
    site = settings["site_url"]
    state = json.loads(Path(args.state).read_text(encoding="utf-8"))
    data = Path(args.data)
    out = Path(args.out)

    entries = lib.load_entries()
    lib.require_reviews(entries)

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    cache = lib.load_release_cache(data)
    builder = Builder(settings, state, cache, out)
    mods, metadata_by_mod = builder.build_all(entries)
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    index = {
        "format": INDEX_FORMAT,
        "name": "OpenYAMM mod registry",
        "generated": now,
        "site": site,
        "info": {
            "privacy": settings["privacy"],
            "submit": f"https://github.com/{settings['repository']}/issues/new?template=submit-mod.yml",
            "comments": f"{site}comments.json",
            "stats": f"{site}stats.json",
        },
        "mods": mods,
    }

    problems = lib.schema_errors(index, lib.load_schema("index.schema.json"))
    if problems:
        raise lib.RegistryError("index.json does not match schema/index.schema.json:\n" + "\n".join(problems))
    limit_errors, limit_warnings = lib.index_limit_problems(index, len(index_bytes(index)))
    if limit_errors:
        raise lib.RegistryError("index.json passes the game's limits (game/mods/ModRegistry.*); the game would refuse "
                                "the whole index:\n" + "\n".join(limit_errors))
    url_problems = lib.index_url_problems(index)
    if url_problems:
        raise lib.RegistryError("index.json holds addresses the game's reader refuses (game/mods/ModRegistry.cpp "
                                "parseHttpsUrl); it would refuse the whole index:\n" + "\n".join(url_problems))

    signed_index = data / "index.json"
    signed_sig = data / "index.json.sig"
    new_overlaps, overlaps = lib.registry_conflicts(metadata_by_mod, published_releases(signed_index))
    if new_overlaps:
        raise lib.RegistryError("releases whose numbers overlap another mod's (the game refuses the two mods "
                                "together; tools/check_pr.py refuses them before a merge):\n" + "\n".join(new_overlaps))
    allocations = allocations_document(metadata_by_mod, now)
    write(out / "allocations.json", json.dumps(allocations, indent=1) + "\n")

    needs_signature = True
    if signed_index.is_file() and signed_sig.is_file():
        try:
            previous = json.loads(signed_index.read_text(encoding="utf-8"))
        except ValueError:
            previous = None
        if previous is not None and fingerprint(previous) == fingerprint(index):
            shutil.copyfile(signed_index, out / "index.json")
            shutil.copyfile(signed_sig, out / "index.json.sig")
            needs_signature = False
    if needs_signature:
        (out / "index.json").write_bytes(index_bytes(index))

    stats = {"format": 1, "generated": now,
             "mods": {mod["id"]: {"likes": mod["likes"], "downloads": mod["downloads"]} for mod in mods}}
    write(out / "stats.json", json.dumps(stats, indent=1) + "\n")
    comments_path = data / "comments.json"
    comments = (json.loads(comments_path.read_text(encoding="utf-8")) if comments_path.is_file()
                else {"format": 1, "mods": {}})
    write(out / "comments.json", json.dumps(comments, indent=1, ensure_ascii=False) + "\n")

    tags = load_tags()
    write(out / "index.html", front_page(settings, index))
    for mod in mods:
        write(out / "mods" / mod["id"] / "index.html", mod_page(settings, mod, comments, state.get("repository_id"),
                                                                    state.get("giscus", False)))
    write(out / "submit" / "index.html",
          page(settings, "../", "Submit a mod - OpenYAMM Mods", "How to submit a mod to the OpenYAMM registry.",
               fragment("submit.html", root="../", repository=e(settings["repository"]))))
    write(out / "modders" / "index.html",
          page(settings, "../", "For modders - OpenYAMM Mods", "Making and publishing OpenYAMM mods.",
               fragment("modders.html", root="../", repository=e(settings["repository"]),
                        modding_docs_url=e(settings["modding_docs_url"]), tags=e(", ".join(tags)),
                        extensions=e(", ".join(lib.ALLOWED_EXTENSIONS)),
                        max_zip_mib=lib.MAX_ZIP_BYTES // (1024 * 1024),
                        max_unpacked_gib=lib.MAX_UNPACKED_BYTES // (1024 ** 3), max_entries=lib.MAX_ENTRIES)))
    # GitHub Pages serves 404.html at any depth, so its links start at the site's absolute path.
    site_path = "/" + site.split("/", 3)[3]
    write(out / "404.html", page(settings, site_path, "Not found - OpenYAMM Mods", "Not found",
                                 '<section class="page narrow"><h1>Not found</h1><p>This page does not exist. '
                                 f'<a href="{e(site_path)}">All mods</a>.</p></section>'))
    shutil.copytree(STATIC, out / "static")
    shutil.copyfile(lib.ROOT / "keys" / "mod_registry_ed25519.pub", out / "mod_registry_ed25519.pub")
    if settings.get("custom_domain"):
        write(out / "CNAME", settings["custom_domain"] + "\n")

    cache_changed = lib.release_cache_document(builder.used) != lib.release_cache_document(cache)
    if args.cache_out:
        write(Path(args.cache_out),
              json.dumps(lib.release_cache_document(builder.used), indent=1, ensure_ascii=False) + "\n")

    print(f"built {len(mods)} mods into {out}; needs_signature={str(needs_signature).lower()}; "
          f"cache_changed={str(cache_changed).lower()}")
    for line in builder.log + [f"warning: {w}" for w in limit_warnings + overlaps]:
        print(line)
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"needs_signature={str(needs_signature).lower()}\n")
            stream.write(f"cache_changed={str(cache_changed).lower()}\n")
    summary = [f"## Site\n\n{len(mods)} mods. index.json "
               + ("changed: it waits for the owner's signature." if needs_signature
                  else "is unchanged: the signed copy is reused."),
               "", f"Releases read from their ZIP: {len(builder.log)}; the others came from the cache."]
    summary += [f"- Warning: {line}" for line in limit_warnings]
    summary += [f"- Warning, overlapping numbers (the game refuses these two mods together): {line}"
                for line in overlaps]
    lib.write_summary("\n".join(summary))
    return 0


def load_tags():
    schema = lib.load_schema("listing.schema.json")
    return schema["properties"]["tags"]["items"]["enum"]


if __name__ == "__main__":
    sys.exit(main())
