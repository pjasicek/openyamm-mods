"""The few GitHub API calls the registry makes, through the gh command line tool (GH_TOKEN in the workflow)."""
import json
import subprocess


class GitHubError(Exception):
    pass


def gh(*args, input_text=None):
    result = subprocess.run(["gh", *args], capture_output=True, text=True, input=input_text)
    if result.returncode != 0:
        raise GitHubError(f"gh {' '.join(args[:3])}: {result.stderr.strip()[:500]}")
    return result.stdout


def rest(path, method="GET", fields=None):
    args = ["api", "-X", method, path]
    for key, value in (fields or {}).items():
        args += ["-f", f"{key}={value}"]
    output = gh(*args)
    return json.loads(output) if output.strip() else None


def rest_or_none(path):
    """GET path, or None when it is not found."""
    result = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    if result.returncode != 0:
        if "HTTP 404" in result.stderr or "Not Found" in result.stderr:
            return None
        raise GitHubError(f"gh api {path}: {result.stderr.strip()[:500]}")
    return json.loads(result.stdout)


def graphql(query, **variables):
    args = ["api", "graphql", "-f", f"query={query}"]
    for key, value in variables.items():
        if value is None:
            continue
        flag = "-F" if isinstance(value, (int, bool)) else "-f"
        args += [flag, f"{key}={json.dumps(value) if isinstance(value, bool) else value}"]
    document = json.loads(gh(*args))
    if document.get("errors"):
        raise GitHubError(f"GraphQL: {document['errors']}")
    return document["data"]
