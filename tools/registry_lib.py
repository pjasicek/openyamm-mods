"""Shared code of the registry tools: settings, entries, HTTPS downloads, safe ZIP unpacking and the release check.

Nothing here executes anything from a mod's ZIP. A ZIP is only listed, unpacked with our own writer after every entry
passed the checks below, and its mod.yml, listing.yml and listing images are parsed as data.
"""
import hashlib
import io
import json
import re
import shutil
import stat
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import warnings
import zipfile
from pathlib import Path

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parent.parent
USER_AGENT = "openyamm-mod-registry (+https://github.com/pjasicek/openyamm-mods)"

ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
VERSION_PATTERN = re.compile(r"^[0-9]+(\.[0-9]+){0,2}$")
API_PATTERN = re.compile(r"^[0-9]+\.[0-9]+$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")

# Caps. A ZIP over these is refused before anything else is read. The file count, the largest file and the unpacked
# total are the game installer's (engine/ModFileRules.h in the OpenYAMM repository), so the registry never lists a ZIP
# the game would refuse.
MAX_ZIP_BYTES = 512 * 1024 * 1024
MAX_ENTRIES = 4096
MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_UNPACKED_BYTES = 1024 * 1024 * 1024
MAX_PATH_LENGTH = 200
MAX_MANIFEST_BYTES = 256 * 1024
MAX_LISTING_BYTES = 32 * 1024
MAX_IMAGE_BYTES = 8 * 1024 * 1024

# What a format 2 content mod holds: its manifest, tables, map operations and scene files (yml), event scripts (lua),
# maps (blv, odm) and their companions (lighting, lamps, landshade, nav, render), translations (po), images (png),
# sounds (wav), models (glb), texture containers (oytex) and notes (txt, md): the game's ModFileExtensions. Anything
# else is refused.
ALLOWED_EXTENSIONS = (".yml", ".lua", ".blv", ".odm", ".lighting", ".lamps", ".landshade", ".nav", ".render",
                      ".po", ".png", ".wav", ".glb", ".oytex", ".txt", ".md")

# Hosts whose share links usually return an HTML page instead of the file, or break when the owner moves it.
DISCOURAGED_HOSTS = ("drive.google.com", "docs.google.com", "drive.usercontent.google.com", "dropbox.com",
                     "www.dropbox.com", "dl.dropboxusercontent.com", "mega.nz", "onedrive.live.com", "1drv.ms",
                     "mediafire.com", "www.mediafire.com")

WINDOWS_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{n}" for n in range(1, 10)} | {f"lpt{n}" for n in range(1, 10)}
BAD_NAME_CHARACTERS = set('\\:*?"<>|')

PREVIEW_SIZE_RANGE = ((1280, 720), (1920, 1080))
GALLERY_SIZE_RANGE = ((960, 540), (1920, 1080))


class RegistryError(Exception):
    pass


# Settings and entries

def load_settings():
    return safe_yaml(ROOT.joinpath("registry.yml").read_text(encoding="utf-8"), "registry.yml")


class NoAliasLoader(yaml.SafeLoader):
    """SafeLoader without anchors and aliases: a modder's YAML cannot expand into a billion nodes."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()
            raise yaml.composer.ComposerError(None, None, "aliases (*name) are not allowed", event.start_mark)
        return super().compose_node(parent, index)


def safe_yaml(text, what):
    try:
        return yaml.load(text, Loader=NoAliasLoader)
    except yaml.YAMLError as error:
        raise RegistryError(f"{what} is not valid YAML: {error}") from None


def load_schema(name):
    return json.loads(ROOT.joinpath("schema", name).read_text(encoding="utf-8"))


def schema_errors(document, schema):
    """Readable messages for every schema violation, sorted by where they are."""
    validator = jsonschema.Draft202012Validator(schema)
    messages = []
    for error in sorted(validator.iter_errors(document), key=lambda e: [str(p) for p in e.absolute_path]):
        where = "/".join(str(part) for part in error.absolute_path) or "(top)"
        message = error.message
        if len(message) > 300:
            message = message[:300] + "..."
        messages.append(f"{where}: {message}")
    return messages


def version_key(version):
    return tuple(int(part) for part in version.split("."))


def entry_path(mod_id):
    return ROOT / "mods" / f"{mod_id}.yml"


def load_entry_text(text, what):
    entry = safe_yaml(text, what)
    errors = schema_errors(entry, load_schema("entry.schema.json"))
    if errors:
        raise RegistryError(f"{what} does not match schema/entry.schema.json:\n" + "\n".join(errors))
    versions = [release["version"] for release in entry["releases"]]
    if len(set(versions)) != len(versions):
        raise RegistryError(f"{what} lists a version twice")
    hashes = [release["sha256"] for release in entry["releases"]]
    if len(set(hashes)) != len(hashes):
        raise RegistryError(f"{what} lists the same ZIP (sha256) twice")
    return entry


def load_entries():
    entries = []
    for path in sorted(ROOT.joinpath("mods").glob("*.yml")):
        entry = load_entry_text(path.read_text(encoding="utf-8"), f"mods/{path.name}")
        if entry["id"] != path.stem:
            raise RegistryError(f"mods/{path.name} holds id {entry['id']}; the file must be named after its id")
        entries.append(entry)
    return entries


def dump_entry(entry):
    """The canonical text of mods/<id>.yml."""
    lines = [f"id: {entry['id']}", f"contact: {json.dumps(entry['contact'], ensure_ascii=False)}"]
    if entry.get("repository"):
        lines.append(f"repository: {entry['repository']}")
    lines.append("releases:")
    for release in sorted(entry["releases"], key=lambda r: version_key(r["version"])):
        lines.append(f"  - version: \"{release['version']}\"")
        lines.append(f"    url: {release['url']}")
        lines.append(f"    sha256: {release['sha256']}")
        lines.append(f"    size: {release['size']}")
    return "\n".join(lines) + "\n"


# Downloads

class HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 6

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise RegistryError(f"the download redirects to a URL that is not HTTPS: {newurl[:200]}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def https_opener():
    return urllib.request.build_opener(HttpsOnlyRedirects())


def require_https(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise RegistryError(f"not an HTTPS URL: {url[:200]}")
    return parts


def download(url, destination, max_bytes=MAX_ZIP_BYTES):
    """Downloads url to destination over HTTPS only. Returns (sha256, size, final_url)."""
    require_https(url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/zip, */*"})
    digest = hashlib.sha256()
    size = 0
    try:
        with https_opener().open(request, timeout=60) as response, open(destination, "wb") as stream:
            final_url = response.geturl()
            require_https(final_url)
            declared = response.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                raise RegistryError(f"the file is {int(declared)} bytes; the cap is {max_bytes}")
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise RegistryError(f"the file is over the cap of {max_bytes} bytes")
                digest.update(chunk)
                stream.write(chunk)
    except urllib.error.HTTPError as error:
        raise RegistryError(f"downloading {url[:200]} failed: HTTP {error.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise RegistryError(f"downloading {url[:200]} failed: {error}") from None
    return digest.hexdigest(), size, final_url


def host_warnings(url):
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host in DISCOURAGED_HOSTS:
        return [f"{host} links are discouraged: they show an interstitial page for large files and break when the "
                "owner moves the file. A GitHub, GitLab or Codeberg release asset is stable."]
    return []


# ZIP safety

def path_problem(name):
    """Why a ZIP entry name is refused, or None."""
    if not name or len(name) > MAX_PATH_LENGTH:
        return "an empty or over-long path"
    if any(ord(character) < 32 or ord(character) == 127 for character in name):
        return "a control character in the path"
    if any(character in BAD_NAME_CHARACTERS for character in name):
        return "a backslash, colon or another character Windows refuses"
    if name.startswith("/"):
        return "an absolute path"
    parts = name.rstrip("/").split("/")
    for part in parts:
        if part in ("", ".", ".."):
            return "an empty, '.' or '..' path component"
        if part.endswith((" ", ".")):
            return "a path component that ends in a space or a dot"
        if part.split(".")[0].lower() in WINDOWS_RESERVED:
            return "a name Windows reserves (CON, NUL, COM1...)"
    return None


class ModZip:
    """A checked ZIP: every entry name is safe, no links, sizes within the caps, file types allowed."""

    def __init__(self, path):
        self.path = Path(path)
        self.files = {}  # name -> ZipInfo
        self.errors = []
        self._check()

    def _check(self):
        try:
            archive = zipfile.ZipFile(self.path)
        except (zipfile.BadZipFile, OSError) as error:
            self.errors.append(f"not a ZIP file: {error}")
            return
        self.archive = archive
        infos = archive.infolist()
        if len(infos) > MAX_ENTRIES:
            self.errors.append(f"{len(infos)} entries; the cap is {MAX_ENTRIES}")
            return
        seen = {}
        total = 0
        for info in infos:
            name = info.filename
            problem = path_problem(name)
            if problem:
                self.errors.append(f"{name[:120]!r}: {problem}")
                continue
            if info.flag_bits & 0x1:
                self.errors.append(f"{name}: encrypted")
                continue
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                self.errors.append(f"{name}: compression method {info.compress_type} (use deflate or store)")
                continue
            mode = info.external_attr >> 16
            is_dir = name.endswith("/")
            if stat.S_ISLNK(mode):
                self.errors.append(f"{name}: a symbolic link")
                continue
            if mode and stat.S_IFMT(mode) and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                self.errors.append(f"{name}: not a regular file")
                continue
            clean = name.rstrip("/")
            key = clean.casefold()
            if key in seen:
                if not (is_dir and seen[key] == "dir"):
                    self.errors.append(f"{name}: a second entry with the same name (names are compared ignoring "
                                       "case)")
                continue
            seen[key] = "dir" if is_dir else "file"
            if is_dir:
                continue
            if not clean.lower().endswith(ALLOWED_EXTENSIONS):
                self.errors.append(f"{name}: file type not allowed (allowed: {', '.join(ALLOWED_EXTENSIONS)})")
                continue
            if info.file_size > MAX_FILE_BYTES:
                self.errors.append(f"{name}: {info.file_size} bytes; the cap per file is {MAX_FILE_BYTES}")
                continue
            total += info.file_size
            self.files[clean] = info
        for name in self.files:
            parts = name.split("/")
            for depth in range(1, len(parts)):
                if seen.get("/".join(parts[:depth]).casefold()) == "file":
                    self.errors.append(f"{name}: lies under a path that is also a file")
                    break
        if total > MAX_UNPACKED_BYTES:
            self.errors.append(f"{total} bytes unpacked; the cap is {MAX_UNPACKED_BYTES}")

    def read(self, name, max_bytes):
        info = self.files[name]
        if info.file_size > max_bytes:
            raise RegistryError(f"{name} is {info.file_size} bytes; the cap is {max_bytes}")
        with self.archive.open(info) as stream:
            data = stream.read(max_bytes + 1)
        if len(data) != info.file_size:
            raise RegistryError(f"{name}: its size does not match the ZIP's directory")
        return data

    def unpack(self, destination):
        """Unpacks every checked file under destination with our own writer (never extractall). The ZIP's CRCs are
        verified on the way."""
        destination = Path(destination).resolve()
        for name, info in self.files.items():
            target = destination.joinpath(*name.split("/"))
            if destination not in target.resolve().parents:
                raise RegistryError(f"{name} would unpack outside the folder")
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with self.archive.open(info) as source, open(target, "xb") as stream:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > info.file_size:
                        raise RegistryError(f"{name}: more data than the ZIP's directory says")
                    stream.write(chunk)
            if written != info.file_size:
                raise RegistryError(f"{name}: less data than the ZIP's directory says")

    def close(self):
        if hasattr(self, "archive"):
            self.archive.close()


def find_mod_root(names):
    """The folder prefix ('' or '<folder>/') of the one mod.yml at the top or one folder down, or an error."""
    candidates = sorted(name for name in names if name == "mod.yml" or (name.count("/") == 1
                                                                          and name.endswith("/mod.yml")))
    if not candidates:
        return None, "no mod.yml at the top of the ZIP or in its one folder"
    if len(candidates) > 1:
        return None, "more than one mod.yml at the top level: " + ", ".join(candidates)
    prefix = candidates[0][: -len("mod.yml")]
    outside = [name for name in names if not name.startswith(prefix)]
    if outside:
        return None, f"files outside the mod's folder {prefix}: " + ", ".join(sorted(outside)[:5])
    return prefix, None


# The release check

class Report:
    def __init__(self, title):
        self.title = title
        self.errors = []
        self.warnings = []
        self.notes = []

    @property
    def ok(self):
        return not self.errors

    def markdown(self):
        mark = "passed" if self.ok else "FAILED"
        lines = [f"### {self.title}: {mark}", ""]
        for heading, items in (("Errors", self.errors), ("Warnings", self.warnings), ("Notes", self.notes)):
            if items:
                lines.append(f"**{heading}**")
                lines.append("")
                lines.extend(f"- {markdown_escape(item)}" for item in items)
                lines.append("")
        return "\n".join(lines)


def markdown_escape(text):
    text = str(text).replace("\r", " ").replace("\n", " ")
    return re.sub(r"([\\`*_{}\[\]<>|#@!])", r"\\\1", text)


def check_manifest(manifest, mod_id, version, report):
    if not isinstance(manifest, dict):
        report.errors.append("mod.yml is not a mapping")
        return
    if manifest.get("format") != 2:
        report.errors.append("mod.yml: format must be 2 (a content mod)")
    if manifest.get("id") != mod_id:
        report.errors.append(f"mod.yml: id is {manifest.get('id')!r}; the registry entry is {mod_id!r}")
    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip():
        report.errors.append("mod.yml: name is missing")
    elif len(name) > 60:
        report.warnings.append(f"mod.yml: name is {len(name)} characters; cards show about 60")
    if manifest.get("version") != version:
        found = manifest.get("version")
        hint = " (quote it in mod.yml)" if isinstance(found, (int, float)) else ""
        report.errors.append(f"mod.yml: version is {found!r}; the release is {version!r}{hint}")
    api = manifest.get("api")
    if not isinstance(api, str) or not API_PATTERN.match(api):
        report.errors.append(f"mod.yml: api must be \"<major>.<minor>\" in quotes, found {api!r}")
    worlds = manifest.get("worlds", [])
    if not isinstance(worlds, list) or not all(isinstance(w, str) and ID_PATTERN.match(w) for w in worlds):
        report.errors.append("mod.yml: worlds must be a list of world ids")
    elif not worlds:
        report.warnings.append("mod.yml: worlds is empty; the browser cannot tell which worlds the mod needs")
    requires = manifest.get("requires", [])
    if not isinstance(requires, list) or not all(
            isinstance(r, dict) and isinstance(r.get("mod"), str) and ID_PATTERN.match(r["mod"])
            and isinstance(r.get("version"), str) and VERSION_PATTERN.match(r["version"]) for r in requires):
        report.errors.append("mod.yml: requires must be a list of {mod: <id>, version: \"<version>\"}")
    save_schema = manifest.get("save_schema")
    if "translation_for" not in manifest and not (isinstance(save_schema, int) and save_schema >= 1):
        report.errors.append("mod.yml: save_schema must be a whole number of 1 or more")


def image_problem(data, size_range, what):
    """Checks a listing image: PNG, decodable, 16:9 and within size_range. Returns (problem, image)."""
    from PIL import Image
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return f"{what} is not a PNG file", None
    Image.MAX_IMAGE_PIXELS = 3840 * 2160
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data), formats=["PNG"])
            width, height = image.size
            (min_w, min_h), (max_w, max_h) = size_range
            if not (min_w <= width <= max_w and min_h <= height <= max_h):
                return (f"{what} is {width}x{height}; it must be from {min_w}x{min_h} to {max_w}x{max_h}"), None
            if abs(width / height - 16 / 9) > 0.01:
                return f"{what} is {width}x{height}, not 16:9", None
            image.load()
    except Exception as error:  # Pillow raises many types for a broken file
        return f"{what} cannot be decoded: {error}", None
    return None, image


def check_listing(modzip, prefix, report, images):
    """Checks listing.yml and its images; fills images {path: PIL image} for the re-encode."""
    name = prefix + "listing.yml"
    if name not in modzip.files:
        report.errors.append("listing.yml is missing beside mod.yml (the registry shows the mod from it)")
        return None
    try:
        listing = safe_yaml(modzip.read(name, MAX_LISTING_BYTES).decode("utf-8"), "listing.yml")
    except (RegistryError, UnicodeDecodeError) as error:
        report.errors.append(f"listing.yml: {error}")
        return None
    errors = schema_errors(listing, load_schema("listing.schema.json"))
    if errors:
        report.errors.extend(f"listing.yml {message}" for message in errors)
        return None
    referenced = [("preview", listing["preview"], PREVIEW_SIZE_RANGE)]
    referenced += [(f"gallery image {index + 1}", item["image"], GALLERY_SIZE_RANGE)
                   for index, item in enumerate(listing.get("gallery", []))]
    for what, path, size_range in referenced:
        if path in images:
            continue
        if prefix + path not in modzip.files:
            report.errors.append(f"listing.yml: {what} {path} is not in the ZIP")
            continue
        try:
            data = modzip.read(prefix + path, MAX_IMAGE_BYTES)
        except RegistryError as error:
            report.errors.append(str(error))
            continue
        problem, image = image_problem(data, size_range, f"{what} {path}")
        if problem:
            report.errors.append(problem)
        else:
            images[path] = image
    used = {path for _, path, _ in referenced}
    unused = sorted(n[len(prefix):] for n in modzip.files
                    if n.startswith(prefix + "listing/") and n[len(prefix):] not in used)
    if unused:
        report.warnings.append("listing/ holds images the listing does not use: " + ", ".join(unused[:8]))
    return listing


def check_release_zip(zip_path, mod_id, version, report, unpack_to=None, images=None):
    """Checks a downloaded release ZIP. Returns {"manifest", "listing", "prefix", "files"} or None."""
    images = {} if images is None else images
    modzip = ModZip(zip_path)
    try:
        if modzip.errors:
            report.errors.extend(f"ZIP: {error}" for error in modzip.errors[:40])
            if len(modzip.errors) > 40:
                report.errors.append(f"ZIP: {len(modzip.errors) - 40} more problems")
            return None
        prefix, problem = find_mod_root(list(modzip.files))
        if problem:
            report.errors.append(f"ZIP: {problem}")
            return None
        if prefix and prefix != mod_id + "/":
            report.errors.append(f"ZIP: the mod's folder is {prefix!r}; it must be named after the id, {mod_id}/")
        report.notes.append(f"{len(modzip.files)} files, {sum(i.file_size for i in modzip.files.values())} bytes "
                            f"unpacked, mod folder {prefix or '(top of the ZIP)'}")
        try:
            manifest = safe_yaml(modzip.read(prefix + "mod.yml", MAX_MANIFEST_BYTES).decode("utf-8"), "mod.yml")
        except (RegistryError, UnicodeDecodeError) as error:
            report.errors.append(f"mod.yml: {error}")
            return None
        check_manifest(manifest, mod_id, version, report)
        listing = check_listing(modzip, prefix, report, images)
        if unpack_to is not None and report.ok:
            modzip.unpack(unpack_to)
        return {"manifest": manifest, "listing": listing, "prefix": prefix,
                "files": {name[len(prefix):]: info.file_size for name, info in modzip.files.items()}}
    finally:
        modzip.close()


def check_release(mod_id, release, report, unpack_to=None, images=None, keep_zip=None):
    """Downloads one release of an entry and checks it. Returns check_release_zip's result or None."""
    if not SHA256_PATTERN.match(release.get("sha256", "")):
        report.errors.append("sha256 must be 64 lower-case hex digits")
        return None
    report.warnings.extend(host_warnings(release["url"]))
    workdir = Path(tempfile.mkdtemp(prefix="oyreg-"))
    try:
        zip_path = workdir / "release.zip"
        try:
            sha256, size, final_url = download(release["url"], zip_path)
        except RegistryError as error:
            report.errors.append(str(error))
            return None
        if final_url != release["url"]:
            report.notes.append(f"the URL redirects to {urllib.parse.urlsplit(final_url).hostname}")
        if size != release["size"]:
            report.errors.append(f"size: the file is {size} bytes; the entry says {release['size']}")
        if sha256 != release["sha256"]:
            report.errors.append(f"sha256: the file's is {sha256}; the entry says {release['sha256']}")
        if not report.ok:
            return None
        with open(zip_path, "rb") as stream:
            magic = stream.read(4)
        if magic not in (b"PK\x03\x04", b"PK\x05\x06"):
            report.errors.append("the URL does not return the ZIP itself (an HTML page or another file?)")
            return None
        result = check_release_zip(zip_path, mod_id, release["version"], report, unpack_to, images)
        if keep_zip is not None and result is not None:
            shutil.copyfile(zip_path, keep_zip)
        return result
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def write_summary(markdown):
    """Appends to the GitHub job summary when there is one."""
    import os
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(markdown + "\n")
