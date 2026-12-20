#!/usr/bin/env python3
"""Writes comments.json: the likes and the latest comments of every mod's discussion, as plain text.

    python3 tools/build_comments.py --out comments.json

A mod's discussion is the one whose body holds <!-- openyamm-mod: <id> --> (opened by publish.yml). Per mod: its
likes (thumbs-up reactions on the opening post; a change redeploys the site with fresh numbers), the latest 20 comments and replies, oldest first, each with its author, date, text (GitHub's plain-text rendering, at
most 1500 characters) and link. Comments hidden by a moderator are left out. The game shows these read-only: no
images, no links followed. The file has no time stamp, so it changes only when a comment does.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_api as api  # noqa: E402
import registry_lib as lib  # noqa: E402
from publish_prepare import MARKER  # noqa: E402

LATEST = 20
MAX_TEXT = 1500

QUERY = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    discussions(first: 25, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes {
        url body
        reactions(content: THUMBS_UP) { totalCount }
        comments(last: 20) {
          totalCount
          nodes {
            author { login } createdAt bodyText url isMinimized
            replies(last: 10) { nodes { author { login } createdAt bodyText url isMinimized } }
          }
        }
      }
    }
  }
}"""


def comment_record(node):
    text = node["bodyText"].strip()
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT - 1].rstrip() + "\u2026"
    return {"author": (node.get("author") or {}).get("login") or "ghost", "date": node["createdAt"], "text": text,
            "url": node["url"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    owner, name = lib.load_settings()["repository"].split("/")
    known = {entry["id"] for entry in lib.load_entries()}
    mods = {}
    after = None
    while True:
        data = api.graphql(QUERY, owner=owner, name=name, after=after)["repository"]["discussions"]
        for discussion in data["nodes"]:
            match = MARKER.search(discussion["body"] or "")
            if not match or match.group(1) not in known or match.group(1) in mods:
                continue
            records = []
            for comment in discussion["comments"]["nodes"]:
                if not comment["isMinimized"]:
                    records.append(comment_record(comment))
                records.extend(comment_record(reply) for reply in comment["replies"]["nodes"]
                               if not reply["isMinimized"])
            records.sort(key=lambda record: record["date"])
            mods[match.group(1)] = {"discussion": discussion["url"], "likes": discussion["reactions"]["totalCount"],
                                    "count": discussion["comments"]["totalCount"], "comments": records[-LATEST:]}
        if not data["pageInfo"]["hasNextPage"]:
            break
        after = data["pageInfo"]["endCursor"]
    document = {"format": 1, "mods": dict(sorted(mods.items()))}
    Path(args.out).write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"comments of {len(mods)} mods, {sum(len(m['comments']) for m in mods.values())} shown")
    return 0


if __name__ == "__main__":
    sys.exit(main())
