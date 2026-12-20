#!/usr/bin/env python3
"""The publish job's first step, the only one that writes to GitHub: mirrors every approved ZIP, reads download
counts and opens each mod's discussion.

    python3 tools/publish_prepare.py --state state.json [--data <data branch folder>]

Before anything is written it refuses a release without a passing review record (registry_lib.require_reviews, the
same gate tools/build_site.py applies again).

- Mirror: every release in mods/*.yml is attached to a release of this repository tagged sha256-<hash>, as
  <id>-<version>.zip. Idempotent: an existing mirror is kept; a missing one is downloaded from the modder's URL,
  checked against the pinned size and SHA-256, and uploaded. A release in the data branch's release_cache.json
  (published before) whose mirror is gone and whose original cannot be fetched is a warning, not a failed publish.
- Names: a mod's name comes from the cache; only a release the cache lacks is downloaded for it.
- Download counts: the mirror's asset count plus the modder's asset count when that URL is a GitHub release.
- Discussions and likes: one discussion per mod, its likes the thumbs-up reactions on its opening post, found by
  the marker <!-- openyamm-mod: <id> --> in its body, in the category of
  registry.yml (moved there once the category exists).

It never decodes an image or executes anything from a ZIP: it reads only mod.yml's name, as data. Writes state.json
for tools/build_site.py.
"""
import argparse
import json
import re
import shutil
import sys
import tempfile
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_api as api  # noqa: E402
import registry_lib as lib  # noqa: E402

GITHUB_ASSET = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/releases/download/([^/]+)/([^/?#]+)$")
MARKER = re.compile(r"<!-- openyamm-mod: ([a-z][a-z0-9_]{0,47}) -->")


def mirror_tag(release):
    return f"sha256-{release['sha256']}"


def asset_name(mod_id, release):
    return f"{mod_id}-{release['version']}.zip"


def fetch_checked(url, release, destination):
    sha256, size, _ = lib.download(url, destination)
    if (sha256, size) != (release["sha256"], release["size"]):
        raise lib.RegistryError(f"{url} no longer returns the approved file (sha256 {sha256}, {size} bytes)")


def ensure_mirror(repository, mod_id, release, workdir, log):
    tag = mirror_tag(release)
    name = asset_name(mod_id, release)
    found = api.rest_or_none(f"repos/{repository}/releases/tags/{tag}")
    asset = next((a for a in (found or {}).get("assets", []) if a["name"] == name), None)
    if asset is None:
        path = workdir / name
        fetch_checked(release["url"], release, path)
        if found is None:
            api.gh("release", "create", tag, str(path), "--repo", repository, "--latest=false",
                   "--title", f"{mod_id} {release['version']}",
                   "--notes", f"Mirror of {mod_id} {release['version']}, approved in mods/{mod_id}.yml.\n\n"
                              f"SHA-256 {release['sha256']}, {release['size']} bytes. Original: {release['url']}")
            log.append(f"mirrored {name} as release {tag}")
        else:
            api.gh("release", "upload", tag, str(path), "--repo", repository)
            log.append(f"uploaded {name} to the existing release {tag}")
        path.unlink()
        found = api.rest(f"repos/{repository}/releases/tags/{tag}")
        asset = next(a for a in found["assets"] if a["name"] == name)
    if asset["size"] != release["size"]:
        raise lib.RegistryError(f"the mirror {tag}/{name} is {asset['size']} bytes; the entry says {release['size']}")
    return {"url": asset["browser_download_url"], "downloads": asset["download_count"],
            "published": found["created_at"]}


def original_downloads(url):
    match = GITHUB_ASSET.match(url)
    if not match:
        return 0
    owner, repo, tag, name = match.groups()
    found = api.rest_or_none(f"repos/{owner}/{repo}/releases/tags/{urllib.parse.unquote(tag)}")
    asset = next((a for a in (found or {}).get("assets", []) if a["name"] == urllib.parse.unquote(name)), None)
    return asset["download_count"] if asset else 0


def mod_name(mod_id, release, mirror_url, workdir):
    path = workdir / "name.zip"
    fetch_checked(mirror_url, release, path)
    modzip = lib.ModZip(path)
    try:
        if modzip.errors:
            raise lib.RegistryError(f"{mod_id} {release['version']}: {modzip.errors[0]}")
        prefix, problem = lib.find_mod_root(list(modzip.files))
        if problem:
            raise lib.RegistryError(f"{mod_id} {release['version']}: {problem}")
        manifest = lib.safe_yaml(modzip.read(prefix + "mod.yml", lib.MAX_MANIFEST_BYTES).decode("utf-8"), "mod.yml")
        return str(manifest.get("name") or mod_id)
    finally:
        modzip.close()
        path.unlink()


DISCUSSIONS_QUERY = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    id
    discussionCategories(first: 50) { nodes { id name } }
    discussions(first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { id number url title body category { id name } reactions(content: THUMBS_UP) { totalCount } }
    }
  }
}"""

CREATE_DISCUSSION = """
mutation($repositoryId: ID!, $categoryId: ID!, $title: String!, $body: String!) {
  createDiscussion(input: {repositoryId: $repositoryId, categoryId: $categoryId, title: $title, body: $body}) {
    discussion { id url number }
  }
}"""

MOVE_DISCUSSION = """
mutation($discussionId: ID!, $categoryId: ID!) {
  updateDiscussion(input: {discussionId: $discussionId, categoryId: $categoryId}) { discussion { id } }
}"""


def ensure_discussions(repository, settings, names, log, warnings):
    owner, name = repository.split("/")
    discussions = {}
    after = None
    while True:
        data = api.graphql(DISCUSSIONS_QUERY, owner=owner, name=name, after=after)["repository"]
        for node in data["discussions"]["nodes"]:
            match = MARKER.search(node["body"] or "")
            if match and match.group(1) not in discussions:
                discussions[match.group(1)] = node
        if not data["discussions"]["pageInfo"]["hasNextPage"]:
            break
        after = data["discussions"]["pageInfo"]["endCursor"]
    categories = {node["name"]: node["id"] for node in data["discussionCategories"]["nodes"]}
    wanted = settings["discussion_category"]
    category = categories.get(wanted)
    if category is None:
        warnings.append(f"the discussion category {wanted!r} does not exist yet: create it in the repository's "
                        f"Discussions (open-ended discussion format); until then new discussions go to "
                        f"{settings['discussion_category_until_created']!r}")
        category = categories.get(settings["discussion_category_until_created"])
    found = {}
    for mod_id, title in sorted(names.items()):
        node = discussions.get(mod_id)
        if node is None:
            if category is None:
                warnings.append(f"no discussion category to open {mod_id}'s discussion in")
                continue
            body = (f"Comments on **{title}** (`{mod_id}`): {settings['site_url']}mods/{mod_id}/\n\n"
                    "Like the mod with a \U0001F44D on this post: the likes are counted on the website and in the "
                    "game's mod browser. The latest comments here are shown on the mod's page and, as plain text, in "
                    "the game. Bug reports are welcome; please be kind.\n\n"
                    f"<!-- openyamm-mod: {mod_id} -->")
            try:
                created = api.graphql(CREATE_DISCUSSION, repositoryId=data["id"], categoryId=category, title=title,
                                      body=body)
            except api.GitHubError as error:
                # An announcement-format category takes new discussions from maintainers only, not this job's token.
                warnings.append(f"could not open {mod_id}'s discussion ({error}); the category must use the "
                                f"open-ended discussion format")
                continue
            discussion = created["createDiscussion"]["discussion"]
            found[mod_id] = {"url": discussion["url"], "number": discussion["number"], "likes": 0}
            log.append(f"opened the discussion of {mod_id}: {discussion['url']}")
            continue
        found[mod_id] = {"url": node["url"], "number": node["number"], "likes": node["reactions"]["totalCount"]}
        if categories.get(wanted) and node["category"]["id"] != categories[wanted]:
            try:
                api.graphql(MOVE_DISCUSSION, discussionId=node["id"], categoryId=categories[wanted])
                log.append(f"moved the discussion of {mod_id} to {wanted}")
            except api.GitHubError as error:
                warnings.append(f"could not move {mod_id}'s discussion to {wanted} ({error}); the category must use "
                                f"the open-ended discussion format")
    return data["id"], found


def giscus_installed(repository, discussions, warnings):
    """Whether giscus answers for this repository, i.e. its GitHub App is installed: until then the mod pages show
    comments.json and a link instead of a giscus error."""
    if not discussions:
        return False
    number = next(iter(discussions.values()))["number"]
    url = f"https://giscus.app/api/discussions?repo={urllib.parse.quote(repository)}&number={number}"
    request = lib.urllib.request.Request(url, headers={"User-Agent": lib.USER_AGENT})
    try:
        with lib.https_opener().open(request, timeout=30) as response:
            return response.status == 200
    except Exception as error:  # an HTTP error (403 when not installed) or an outage
        warnings.append(f"giscus does not answer for {repository} ({error}); install https://github.com/apps/giscus "
                        "on the repository to embed comments and likes")
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state", required=True, help="where to write state.json")
    parser.add_argument("--data", help="the data branch's files: its release_cache.json saves downloads")
    args = parser.parse_args()

    settings = lib.load_settings()
    repository = settings["repository"]
    entries = lib.load_entries()
    # The review gate comes before the first public write: no mirror or discussion for an unreviewed release.
    lib.require_reviews(entries)
    cache = lib.load_release_cache(Path(args.data)) if args.data else {}
    log, warnings = [], []
    state = {"mods": {}}
    names = {}
    workdir = Path(tempfile.mkdtemp(prefix="oyreg-prepare-"))
    try:
        for entry in entries:
            mod_state = {"releases": {}}
            for release in entry["releases"]:
                try:
                    mirror = ensure_mirror(repository, entry["id"], release, workdir, log)
                except lib.RegistryError as error:
                    # A release read and published before keeps its listing; only a new one must be mirrored now.
                    if release["sha256"] not in cache:
                        raise
                    warnings.append(f"{entry['id']} {release['version']}: no mirror and the original cannot be "
                                    f"fetched ({error}); it stays listed with its original URL")
                    continue
                mirror["downloads"] += original_downloads(release["url"])
                mod_state["releases"][release["version"]] = mirror
            newest = max(entry["releases"], key=lambda r: lib.version_key(r["version"]))
            cached = cache.get(newest["sha256"])
            if cached and cached.get("name"):
                names[entry["id"]] = cached["name"]
            else:
                url = (mod_state["releases"].get(newest["version"]) or {}).get("url", newest["url"])
                names[entry["id"]] = mod_name(entry["id"], newest, url, workdir)
            state["mods"][entry["id"]] = mod_state
        repository_id, discussions = ensure_discussions(repository, settings, names, log, warnings)
        state["repository_id"] = repository_id
        state["giscus"] = giscus_installed(repository, discussions, warnings)
        for mod_id, discussion in discussions.items():
            state["mods"][mod_id]["discussion"] = discussion
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    Path(args.state).write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    summary = ["## Mirror and discussions", ""] + [f"- {line}" for line in log or ["nothing to change"]]
    summary += [f"- Warning: {line}" for line in warnings]
    text = "\n".join(summary)
    print(text)
    lib.write_summary(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
