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

from cook_check import check_cook

ROOT = Path(__file__).resolve().parent.parent
USER_AGENT = "openyamm-mod-registry (+https://github.com/pjasicek/openyamm-mods)"

ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
VERSION_PATTERN = re.compile(r"^[0-9]+(\.[0-9]+){0,2}$")
API_PATTERN = re.compile(r"^[0-9]+\.[0-9]+$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")

# Caps. A ZIP over these is refused before anything else is read. The file count, the largest file and the unpacked
# total are the game installer's (engine/ModFileRules.h in the OpenYAMM repository), so the registry never lists a ZIP
# the game would refuse.
MAX_ZIP_BYTES = 2 * 1024 * 1024 * 1024
MAX_ENTRIES = 16384
MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_UNPACKED_BYTES = 4 * 1024 * 1024 * 1024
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
# A mod's music tracks (its `music` table): MP3 files directly in assets/music/ (any case), each at most 24 MiB
# (ModFileRules.h ModMusicFolder, ModMusicFileSizeLimit). Paths are relative to the mod's folder.
VIDEO_FOLDER = "assets/videos/"
MAX_VIDEO_BYTES = 64 * 1024 * 1024
MUSIC_FOLDER = "assets/music/"
MAX_MUSIC_BYTES = 24 * 1024 * 1024

# Hosts whose share links usually return an HTML page instead of the file, or break when the owner moves it.
DISCOURAGED_HOSTS = ("drive.google.com", "docs.google.com", "drive.usercontent.google.com", "dropbox.com",
                     "www.dropbox.com", "dl.dropboxusercontent.com", "mega.nz", "onedrive.live.com", "1drv.ms",
                     "mediafire.com", "www.mediafire.com")

WINDOWS_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{n}" for n in range(1, 10)} | {f"lpt{n}" for n in range(1, 10)}
BAD_NAME_CHARACTERS = set('\\:*?"<>|')

PREVIEW_SIZE_RANGE = ((1280, 720), (1920, 1080))
GALLERY_SIZE_RANGE = ((960, 540), (1920, 1080))

# A translation add-on (mod.yml translation_for) holds its manifest and its catalogues; the game's installer
# (ContentModInstaller) refuses anything else. Its listing is optional: listing.yml and its pictures under listing/,
# which the installer keeps beside the mod for the Mods screen and never mounts (docs/plans/MOD_REGISTRY.md,
# "Translation add-ons"). Without one, the registry derives the listing from the target mod and the languages.
LANGUAGE_CATALOGUE = re.compile(r"^languages/([A-Za-z][A-Za-z0-9_-]{0,15})/text/mod\.po$")
ADDON_LISTING_PICTURE = re.compile(r"^listing/[a-z0-9][a-z0-9_-]{0,63}\.png$")
ADDON_FORBIDDEN_KEYS = ("compatible_from", "map_state_revisions", "save_schema", "worlds", "requires", "tables", "maps", "scripts", "idRanges", "bindings",
                        "writes_qbits", "aliases", "lua_api", "settings", "endings", "replaces_events", "defeats",
                        "allow_add_to_save", "allow_remove_from_save", "renumbered")
# mod.yml lua_api (game/content/ContentModManifest.cpp): the mod Lua API version "<major>.<minor>" and the least
# revision of each feature the scripts need.
LUA_FEATURE_PATTERN = re.compile(r"^[a-z0-9_]+$")
ADDON_ENTRY_LIMIT = 512
LANGUAGE_NAMES = {"cs": "Czech", "de": "German", "es": "Spanish", "es-419": "Latin American Spanish", "fr": "French",
                  "it": "Italian", "ko": "Korean", "pl": "Polish", "ru": "Russian", "zh-cn": "Simplified Chinese",
                  "pt": "Portuguese", "pt-br": "Brazilian Portuguese", "uk": "Ukrainian", "hu": "Hungarian",
                  "ja": "Japanese", "nl": "Dutch", "sv": "Swedish", "fi": "Finnish", "tr": "Turkish"}

# The id domains of mod.yml idRanges with the game's spelling (game/content/ContentModManifest.cpp, IdDomains): a
# range is compared with the same lookup of every other mod. MAW's monster_names is placed_monster_names.
ID_DOMAIN_ALIASES = {"monster_names": "placed_monster_names"}
MAX_TABLE_BYTES = 1024 * 1024

# The game's limits on index.json (game/mods/ModRegistry.h and .cpp): an index over one of them is refused whole.
CLIENT_INDEX_BYTES = 4 * 1024 * 1024
CLIENT_MODS = 4096
CLIENT_RELEASES_PER_MOD = 256
CLIENT_WORLDS = 16
CLIENT_REQUIRES = 32
CLIENT_URLS = 8
CLIENT_GALLERY = 16
CLIENT_ADDS = 32
CLIENT_TAGS = 32
LIMIT_WARNING_SHARE = 0.75

# Review records: one file per reviewed release (REVIEW_AGENT.md, "Record the review").
REVIEWS = ROOT / "reviews"
REVIEW_EXEMPT = REVIEWS / "exempt.yml"


class RegistryError(Exception):
    pass


# Settings and entries

def load_settings():
    return safe_yaml(ROOT.joinpath("registry.yml").read_text(encoding="utf-8"), "registry.yml")


class NoAliasLoader(yaml.SafeLoader):
    """SafeLoader without anchors and aliases: a modder's YAML cannot expand into a billion nodes."""

    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise yaml.constructor.ConstructorError(None, None, "duplicate mapping key", node.start_mark)
        return result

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


def padded_version_key(version):
    """version_key with missing parts as 0, so that 1.2 equals 1.2.0."""
    parts = [int(part) for part in version.split(".")]
    return tuple(parts + [0] * (3 - len(parts)))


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
    # Both reach index.json (a release's download, the listing's source link): the game's own address rules.
    addresses = [(f"release {release['version']}: url", release["url"]) for release in entry["releases"]]
    if entry.get("repository"):
        addresses.append(("repository", entry["repository"]))
    for where, url in addresses:
        problem = client_url_problem(url)
        if problem:
            raise RegistryError(f"{what}: {where} is an address the game refuses: {problem}")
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


CLIENT_URL_LIMIT = 2048
CLIENT_URL_FORBIDDEN = set('\\"<>`{}|^')
CLIENT_HOST_CHARACTERS = set("abcdefghijklmnopqrstuvwxyz0123456789.-")


def client_url_problem(url):
    """Why the game's index reader refuses an address (game/mods/ModRegistry.cpp parseHttpsUrl), or None. The game
    refuses the whole index for one bad release, site, page or picture address, and drops a bad listing link: only
    https://, at most 2048 bytes of printable ASCII without \\ " < > ` { } | ^, and a host (up to the first / ? or #)
    of lower-case letters, digits, dots and hyphens: no port, no user, no upper case."""
    if not isinstance(url, str):
        return "not a text"
    scheme = "https://"
    if not url.startswith(scheme):
        return "it does not start with https://"
    if len(url) > CLIENT_URL_LIMIT:
        return f"it is {len(url)} characters; the game reads at most {CLIENT_URL_LIMIT}"
    for character in url:
        if ord(character) <= 0x20 or ord(character) >= 0x7f or character in CLIENT_URL_FORBIDDEN:
            return f"it holds {character!r} (only printable ASCII without \\ \" < > ` {{ }} | ^; escape it as %XX)"
    rest = url[len(scheme):]
    ends = [index for index in (rest.find(mark) for mark in "/?#") if index >= 0]
    host = rest[:min(ends)] if ends else rest
    if not host or len(host) > 253:
        return "its host is empty or longer than 253 characters"
    if host[0] in ".-" or host[-1] == "." or ".." in host or not set(host) <= CLIENT_HOST_CHARACTERS:
        return (f"its host {host!r} is not lower-case letters, digits, dots and hyphens (no port, no user name, no "
                "upper case)")
    return None


def index_url_problems(index):
    """Every address of a built index.json the game's reader would refuse or drop."""
    problems = []

    def check(where, url):
        problem = client_url_problem(url)
        if problem:
            problems.append(f"{where} {str(url)[:200]}: {problem}")

    check("site", index.get("site"))
    for key in ("submit", "comments", "stats"):
        check(f"info.{key}", index.get("info", {}).get(key))
    for mod in index.get("mods", []):
        mod_id = mod.get("id")
        check(f"{mod_id}: page", mod.get("page"))
        for key in ("url", "thumb"):
            check(f"{mod_id}: preview.{key}", (mod.get("preview") or {}).get(key))
        for number, picture in enumerate(mod.get("gallery", []), start=1):
            for key in ("url", "thumb"):
                check(f"{mod_id}: gallery {number} {key}", picture.get(key))
        for kind, url in (mod.get("links") or {}).items():
            check(f"{mod_id}: links.{kind}", url)
        for release in mod.get("releases", []):
            for url in release.get("urls", []):
                check(f"{mod_id} {release.get('version')}: download", url)
    return problems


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


def ascii_lower(text):
    """Lower case of ASCII letters only, as the game's std::tolower on the path's bytes."""
    return "".join(character.lower() if "A" <= character <= "Z" else character for character in text)


def is_allowed_mod_file(path):
    """Whether a path inside a mod's folder names a file the game installs (ModFileRules.h isAllowedModFile): an
    allowed extension (the last one, any case); under cooked/ only cooked/android/assets/**.oytex; an .mp3 only
    directly in assets/music/ and an .ogv only directly in assets/videos/."""
    slash = path.rfind("/")
    dot = path.rfind(".")
    if dot < 0 or (slash >= 0 and dot < slash) or dot + 1 == len(path):
        return False
    lowered = ascii_lower(path)
    if lowered.startswith("cooked/"):
        return lowered.startswith("cooked/android/assets/") and lowered.endswith(".oytex")
    extension = lowered[dot:]
    if extension == ".ogv":
        return lowered.startswith(VIDEO_FOLDER) and "/" not in lowered[len(VIDEO_FOLDER):]
    if extension == ".mp3":
        return lowered.startswith(MUSIC_FOLDER) and "/" not in lowered[len(MUSIC_FOLDER):]
    return extension in ALLOWED_EXTENSIONS


def mod_file_size_limit(path):
    """The largest a file at this path inside a mod may be (ModFileRules.h modFileSizeLimit)."""
    if ascii_lower(path).endswith(".ogv"):
        return MAX_VIDEO_BYTES
    return MAX_MUSIC_BYTES if ascii_lower(path).endswith(".mp3") else MAX_FILE_BYTES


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
        candidates = {}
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
            if not is_dir:
                candidates[clean] = info
        # The game's file rules read paths inside the mod's folder: below the ZIP's one top folder when it has one.
        prefix, _problem = find_mod_root(list(candidates))
        prefix = prefix or ""
        for clean, info in candidates.items():
            inside = clean[len(prefix):] if clean.startswith(prefix) else clean
            if not is_allowed_mod_file(inside):
                self.errors.append(f"{clean}: file type or place not allowed (allowed: "
                                   f"{', '.join(ALLOWED_EXTENSIONS)}; .mp3 only directly in {MUSIC_FOLDER}; "
                                   f".ogv only directly in {VIDEO_FOLDER}; under "
                                   "cooked/ only cooked/android/assets/**.oytex)")
                continue
            limit = mod_file_size_limit(inside)
            if info.file_size > limit:
                self.errors.append(f"{clean}: {info.file_size} bytes; the cap for this file is {limit}")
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

    def head(self, name, max_bytes):
        """The first `max_bytes` of a file at most."""
        with self.archive.open(self.files[name]) as stream:
            return stream.read(max_bytes)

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


def save_compatibility_problems(manifest):
    if not {"compatible_from", "map_state_revisions"}.intersection(manifest):
        return []
    problems = []
    if not re.fullmatch(r"1\.[0-9]+", str(manifest.get("api"))) or not str(manifest["api"]).split(".")[1].strip("0"):
        problems.append("mod.yml: save compatibility requires api 1.1")
    if "compatible_from" in manifest:
        def parts(value):
            if isinstance(value, str) and VERSION_PATTERN.fullmatch(value):
                numbers = [int(n) for n in value.split(".") if len(n) <= 10]
                if len(numbers) == len(value.split(".")) and max(numbers) <= 4294967295:
                    return numbers + [0] * (3 - len(numbers))
            return []

        floor = parts(manifest["compatible_from"])
        if not floor or floor >= parts(manifest.get("version")):
            problems.append("mod.yml: compatible_from must be an earlier quoted dotted version")
    revisions = manifest.get("map_state_revisions", {})
    targets = set()
    for section, key in (("maps", "file"), ("scripts", "map")):
        entries = manifest.get(section)
        if isinstance(entries, list):
            targets.update(row[key].lower() for row in entries
                           if isinstance(row, dict) and isinstance(row.get(key), str) and row[key])
    if not isinstance(revisions, dict) or any(
            name not in targets or type(value) is not int or not 1 <= value <= 4294967295
            for name, value in revisions.items()):
        problems.append("mod.yml: map_state_revisions needs declared map filenames and positive revisions")
    return problems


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
    if is_translation_addon(manifest):
        target = manifest.get("translation_for")
        if not isinstance(target, str) or not ID_PATTERN.match(target):
            report.errors.append(f"mod.yml: translation_for must be the id of the mod it translates, found {target!r}")
        elif target == mod_id:
            report.errors.append("mod.yml: translation_for names the mod itself")
        declared = [key for key in ADDON_FORBIDDEN_KEYS if key in manifest]
        if declared:
            report.errors.append("mod.yml: a translation add-on (translation_for) cannot declare "
                                 + ", ".join(declared))
        return
    worlds = manifest.get("worlds", [])
    if not isinstance(worlds, list) or not all(isinstance(w, str) and ID_PATTERN.match(w) for w in worlds):
        report.errors.append("mod.yml: worlds must be a list of world ids")
    elif not worlds:
        report.warnings.append("mod.yml: worlds is empty; the browser cannot tell which worlds the mod needs")
    requires = manifest.get("requires", [])
    if not isinstance(requires, list) or not all(
            isinstance(r, dict) and isinstance(r.get("mod"), str) and ID_PATTERN.match(r["mod"])
            and isinstance(r.get("version"), str) and VERSION_PATTERN.match(r["version"]) for r in requires):
        report.errors.append("mod.yml: requires must be a list of {mod: <id>, version: \"<version>\"} with an "
                             "optional below: \"<version>\"")
    else:
        for requirement in requires:
            below = requirement.get("below")
            if below is None:
                continue
            # The game's rule: an upper bound is a version above the lowest one (ContentModManifest, EF-B).
            if not isinstance(below, str) or not VERSION_PATTERN.match(below) \
                    or padded_version_key(below) <= padded_version_key(requirement["version"]):
                report.errors.append(f"mod.yml: requires {requirement['mod']}: below must be a version above "
                                     f"{requirement['version']}")
    report.errors.extend(save_compatibility_problems(manifest))
    save_schema = manifest.get("save_schema")
    if not (isinstance(save_schema, int) and save_schema >= 1):
        report.errors.append("mod.yml: save_schema must be a whole number of 1 or more")
    if "lua_api" in manifest and lua_api_of(manifest) is None:
        report.errors.append("mod.yml: lua_api needs version: \"<major>.<minor>\" (the mod Lua API its scripts were "
                             "written for) and may list features: {<feature>: <revision from 1>}")


def lua_api_of(manifest):
    """mod.yml lua_api as the index carries it, {"version": "1.0", "features": {"observers": 1}}, or None when the
    mod declares none or declares it in a form the game refuses."""
    declared = manifest.get("lua_api") if isinstance(manifest, dict) else None
    if not isinstance(declared, dict) or not set(declared) <= {"version", "features"}:
        return None
    version = declared.get("version")
    if not isinstance(version, str) or not API_PATTERN.match(version):
        return None
    features = declared.get("features", {})
    if not isinstance(features, dict):
        return None
    clean = {}
    for name, revision in features.items():
        if not isinstance(name, str) or not LUA_FEATURE_PATTERN.match(name) or isinstance(revision, bool) \
                or not isinstance(revision, int) or revision < 1:
            return None
        clean[name] = revision
    return {"version": version, "features": dict(sorted(clean.items()))}


def is_translation_addon(manifest):
    return isinstance(manifest, dict) and "translation_for" in manifest


def addon_file_problems(names):
    """The files a translation add-on may not hold (names relative to the mod's folder): anything but mod.yml, its
    catalogues and its optional listing, as the game's installer reads an add-on."""
    problems = []
    if len(names) > ADDON_ENTRY_LIMIT:
        problems.append(f"a translation add-on holds at most {ADDON_ENTRY_LIMIT} files; this one {len(names)}")
    for name in sorted(names):
        if name in ("mod.yml", "listing.yml") or LANGUAGE_CATALOGUE.match(name) or ADDON_LISTING_PICTURE.match(name):
            continue
        problems.append(f"{name}: a translation add-on holds only mod.yml, languages/<language>/text/mod.po and "
                        "its listing (listing.yml, listing/<name>.png)")
    if not any(LANGUAGE_CATALOGUE.match(name) for name in names):
        problems.append("a translation add-on needs a catalogue at languages/<language>/text/mod.po")
    return problems


def catalogue_languages(names):
    return sorted({match.group(1) for match in (LANGUAGE_CATALOGUE.match(name) for name in names) if match})


def language_name(code):
    return LANGUAGE_NAMES.get(code.lower(), code)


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
    for kind, url in sorted((listing.get("links") or {}).items()):
        problem = client_url_problem(url)
        if problem:
            report.errors.append(f"listing.yml links.{kind}: the game drops this address: {problem}")
    referenced =[("preview", listing["preview"], PREVIEW_SIZE_RANGE)]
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


def check_release_zip(zip_path, mod_id, version, report, unpack_to=None, images=None, before_cook_rule=False):
    """Checks a downloaded release ZIP. Returns {"manifest", "listing", "prefix", "files"} or None.
    before_cook_rule: the release was approved before the cook rule (reviews/exempt.yml), so what that rule refuses
    is a warning."""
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
        names = [name[len(prefix):] for name in modzip.files]
        map_numbers = []
        if is_translation_addon(manifest):
            report.errors.extend(addon_file_problems(names))
            if prefix + "listing.yml" in modzip.files:
                listing = check_listing(modzip, prefix, report, images)
            else:
                listing = None
                report.notes.append("translation add-on without listing.yml: the registry derives its listing from "
                                    f"{manifest.get('translation_for')} and its languages")
        else:
            listing = check_listing(modzip, prefix, report, images)
            map_numbers = read_map_numbers(modzip, prefix, manifest, report)
            # Its cooked textures, both profiles (OpenYAMM's `oymap mod check`, tools/cook_check.py).
            cook = Report("cook") if before_cook_rule else report
            check_cook(lambda name, size: modzip.head(prefix + name, size), names, cook)
            if before_cook_rule:
                report.notes.extend(cook.notes)
                if cook.errors:
                    report.warnings.append(f"approved before the cook rule (reviews/exempt.yml): {len(cook.errors)} "
                                           f"cook refusals are not enforced, the first: {cook.errors[0]}")
        if unpack_to is not None and report.ok:
            modzip.unpack(unpack_to)
        return {"manifest": manifest, "listing": listing, "prefix": prefix,
                "files": {name[len(prefix):]: info.file_size for name, info in modzip.files.items()},
                "languages": catalogue_languages(names), "map_numbers": map_numbers}
    finally:
        modzip.close()


def read_map_numbers(modzip, prefix, manifest, report):
    """The map_stats numbers a mod's new maps take: the number of each row its map_stats table files add."""
    numbers = set()
    tables = manifest.get("tables") if isinstance(manifest, dict) else None
    for table in tables if isinstance(tables, list) else []:
        if not isinstance(table, dict) or table.get("table") != "map_stats":
            continue
        for key in ("append", "override"):
            path = table.get(key)
            if not isinstance(path, str) or prefix + path not in modzip.files:
                continue
            try:
                rows = safe_yaml(modzip.read(prefix + path, MAX_TABLE_BYTES).decode("utf-8"), path)
            except (RegistryError, UnicodeDecodeError) as error:
                report.warnings.append(f"{path}: its map numbers cannot be read for the allocation list ({error})")
                continue
            for row in rows if isinstance(rows, list) else []:
                number = row.get("number") if isinstance(row, dict) else None
                if isinstance(number, int) and not isinstance(number, bool) and number > 0:
                    numbers.add(number)
    return sorted(numbers)


# Release metadata: what the index, the site and the allocation list need from a ZIP, cached by its SHA-256 so that a
# publish downloads only releases it has not read before.

def id_ranges(manifest):
    """mod.yml idRanges as {canonical domain: [begin, end]}; malformed ranges are left out (the game refuses them)."""
    ranges = {}
    declared = manifest.get("idRanges") if isinstance(manifest, dict) else None
    for domain, value in (declared.items() if isinstance(declared, dict) else []):
        if not isinstance(value, dict):
            continue
        begin, end = value.get("begin"), value.get("end")
        if isinstance(begin, int) and isinstance(end, int) and 0 < begin <= end:
            ranges[ID_DOMAIN_ALIASES.get(str(domain), str(domain))] = [begin, end]
    return ranges


def release_metadata(release, result):
    """The cached facts of one release, from check_release_zip's result (a release that passed its check; a malformed
    manifest gives empty facts)."""
    manifest = result["manifest"] if isinstance(result["manifest"], dict) else {}
    addon = is_translation_addon(manifest)
    worlds = manifest.get("worlds", [])
    requires = manifest.get("requires", [])
    return {
        "version": release["version"],
        "sha256": release["sha256"],
        "size": release["size"],
        "name": str(manifest.get("name") or ""),
        "author": str(manifest.get("author", "")),
        "description": str(manifest.get("description", "")),
        "api": manifest.get("api"),
        "worlds": [] if addon or not isinstance(worlds, list) else [str(world) for world in worlds],
        "requires": [] if addon or not isinstance(requires, list) else
        [dict({"mod": r["mod"], "version": r["version"]}, **({"below": r["below"]} if "below" in r else {}))
         for r in requires if isinstance(r, dict) and "mod" in r and "version" in r],
        "save_schema": None if addon else manifest.get("save_schema"),
        "lua_api": None if addon else lua_api_of(manifest),
        "translation_for": manifest.get("translation_for") if addon else None,
        "languages": result.get("languages", []),
        "id_ranges": {} if addon else id_ranges(manifest),
        "map_numbers": result.get("map_numbers", []),
        "listing": result.get("listing"),
    }


RELEASE_CACHE_NAME = "release_cache.json"
# 2: each release's lua_api. A cache of another format is read again from the ZIPs once.
RELEASE_CACHE_FORMAT = 2


def load_release_cache(folder):
    """{sha256: release metadata} from the data branch's release_cache.json in folder; {} when absent or unreadable
    (a publish then reads every release again)."""
    path = Path(folder) / RELEASE_CACHE_NAME
    if not path.is_file():
        return {}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    if not isinstance(document, dict) or document.get("format") != RELEASE_CACHE_FORMAT:
        return {}
    return {sha256: meta for sha256, meta in (document.get("releases") or {}).items()
            if isinstance(meta, dict) and meta.get("sha256") == sha256}


def release_cache_document(releases):
    return {"format": RELEASE_CACHE_FORMAT, "releases": {sha256: releases[sha256] for sha256 in sorted(releases)}}


# The allocation list: every mod's published id ranges and map numbers (allocations.json on the site).

def build_allocations(metadata_by_mod):
    """{mod id: [release metadata...]} -> the allocation list's "mods" object."""
    mods = {}
    for mod_id, releases in sorted(metadata_by_mod.items()):
        ranges = {}
        maps = set()
        for meta in releases:
            for domain, span in meta.get("id_ranges", {}).items():
                if span not in ranges.setdefault(domain, []):
                    ranges[domain].append(span)
            maps.update(meta.get("map_numbers", []))
        # Every mod, with or without numbers: `releases` tells the pull request check which releases it covers.
        mods[mod_id] ={"ranges": {domain: sorted(spans) for domain, spans in sorted(ranges.items())},
                        "maps": sorted(maps),
                        "releases": [meta["version"] for meta in sorted(releases,
                                                                         key=lambda m: version_key(m["version"]))]}
    return mods


def load_accepted_overlaps():
    """{(id, id, lookup): [(begin, end), ...]} of the overlaps the owner accepts (reviews/exempt.yml,
    accepted_overlaps), with the two ids in order."""
    if not REVIEW_EXEMPT.is_file():
        return {}
    document = safe_yaml(REVIEW_EXEMPT.read_text(encoding="utf-8"), "reviews/exempt.yml") or {}
    accepted = {}
    for item in document.get("accepted_overlaps", []):
        for domain, (begin, end) in item["ranges"].items():
            accepted.setdefault((*sorted(item["mods"]), domain), []).append((begin, end))
    return accepted


def allocation_conflicts(mod_id, meta, allocations):
    """Why a release of mod_id would collide with another mod's published numbers: the game refuses two mods whose
    ranges of one lookup overlap, unused parts included. An overlap that lies wholly inside one the owner accepted
    is left out."""
    problems = []
    accepted = load_accepted_overlaps()
    own_ranges = meta.get("id_ranges", {})
    own_maps = set(meta.get("map_numbers", []))
    own_map_range = own_ranges.get("maps")
    for other_id, other in sorted((allocations or {}).items()):
        if other_id == mod_id:
            continue
        for domain, (begin, end) in sorted(own_ranges.items()):
            for other_begin, other_end in other.get("ranges", {}).get(domain, []):
                if begin <= other_end and other_begin <= end:
                    shared = max(begin, other_begin), min(end, other_end)
                    if any(first <= shared[0] and shared[1] <= last
                           for first, last in accepted.get((*sorted((mod_id, other_id)), domain), [])):
                        continue
                    problems.append(f"idRanges.{domain} {begin}-{end} overlaps {other_id}'s "
                                    f"{other_begin}-{other_end}: choose numbers outside every other mod's range "
                                    "(allocations.json and the registry's mods/)")
        other_maps = set(other.get("maps", []))
        taken = sorted(own_maps & other_maps)
        if taken:
            problems.append(f"map numbers {', '.join(map(str, taken))} are {other_id}'s map numbers")
        for other_begin, other_end in other.get("ranges", {}).get("maps", []):
            inside = sorted(n for n in own_maps - other_maps if other_begin <= n <= other_end)
            if inside:
                problems.append(f"map numbers {', '.join(map(str, inside))} lie in {other_id}'s maps range "
                                f"{other_begin}-{other_end}")
        if own_map_range:
            inside = sorted(n for n in other_maps if own_map_range[0] <= n <= own_map_range[1]
                            and n not in own_maps)
            if inside:
                problems.append(f"idRanges.maps {own_map_range[0]}-{own_map_range[1]} holds {other_id}'s map numbers "
                                f"{', '.join(map(str, inside))}")
    return problems


def merge_allocations(first, second):
    """Two allocation lists' "mods" objects as one: every range, map number and release of either."""
    merged = {}
    for mod_id in sorted(set(first) | set(second)):
        ranges, maps, releases = {}, set(), set()
        for source in (first.get(mod_id) or {}, second.get(mod_id) or {}):
            for domain, spans in (source.get("ranges") or {}).items():
                for span in spans:
                    if list(span) not in ranges.setdefault(domain, []):
                        ranges[domain].append(list(span))
            maps.update(source.get("maps") or [])
            releases.update(source.get("releases") or [])
        merged[mod_id] = {"ranges": {domain: sorted(spans) for domain, spans in sorted(ranges.items())},
                          "maps": sorted(maps), "releases": sorted(releases, key=version_key)}
    return merged


def registry_conflicts(metadata_by_mod, published):
    """(new, old) overlaps of the whole proposed registry ({mod id: [release metadata]}). `published` is the SHA-256
    of every release already in the signed index: an overlap that only published releases make is old (a warning:
    it is out there already); every other one, a new release against anything or a published release against a new
    one, is new and blocks the publish."""
    everything = build_allocations(metadata_by_mod)
    before = build_allocations({mod_id: [meta for meta in metas if meta["sha256"] in published]
                                for mod_id, metas in metadata_by_mod.items()})
    new, old = [], []
    for mod_id, metas in sorted(metadata_by_mod.items()):
        for meta in metas:
            problems = allocation_conflicts(mod_id, meta, everything)
            known = set(allocation_conflicts(mod_id, meta, before)) if meta["sha256"] in published else set()
            for problem in problems:
                (old if problem in known else new).append(f"{mod_id} {meta['version']}: {problem}")
    return new, old


def fetch_json(url, max_bytes):
    """A JSON document over HTTPS, or None when the server says it does not exist (404)."""
    require_https(url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with https_opener().open(request, timeout=30) as response:
            data = response.read(max_bytes + 1)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise RegistryError(f"{url}: HTTP {error.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise RegistryError(f"{url}: {error}") from None
    if len(data) > max_bytes:
        raise RegistryError(f"{url} is over {max_bytes} bytes")
    try:
        return json.loads(data)
    except ValueError as error:
        raise RegistryError(f"{url} is not JSON: {error}") from None


def published_allocations(report):
    """The live site's allocations.json "mods", or None (with a warning) when it cannot be read."""
    url = load_settings()["site_url"] + "allocations.json"
    try:
        document = fetch_json(url, CLIENT_INDEX_BYTES)
    except RegistryError as error:
        report.warnings.append(f"allocation list: {error}; every release in mods/ is read from its ZIP instead")
        return None
    if document is None:
        report.notes.append("allocation list: not published yet; every release in mods/ is read from its ZIP instead")
        return None
    mods = document.get("mods") if isinstance(document, dict) else None
    if not isinstance(mods, dict):
        report.warnings.append("allocation list: allocations.json has no mods object; every release in mods/ is read "
                               "from its ZIP instead")
        return None
    return mods


def check_registry_fit(mod_id, meta, report, registry_ids, allocations):
    """The checks of a release against the rest of the registry: an add-on's target is listed, and the release's
    numbers are clear of every other mod's published ones."""
    target = meta.get("translation_for")
    if target and target not in registry_ids:
        report.errors.append(f"a translation add-on for {target}, which is not in the registry: the mod it translates "
                             "is listed first")
    if allocations is not None:
        report.errors.extend(allocation_conflicts(mod_id, meta, allocations))


# The game's client limits on the published index

def index_limit_problems(index, size):
    """(errors, warnings) of an index against the game's limits: an error past a limit, a warning from 75 %."""
    errors, warnings_ = [], []

    def measure(what, value, limit):
        if value > limit:
            errors.append(f"{what} is {value}; the game refuses an index over {limit}")
        elif value >= limit * LIMIT_WARNING_SHARE:
            warnings_.append(f"{what} is {value}, {100 * value // limit} % of the game's limit {limit}: plan the "
                             "split (older releases in a separate file) before it is reached")

    measure("index.json's size in bytes", size, CLIENT_INDEX_BYTES)
    measure("the number of mods", len(index["mods"]), CLIENT_MODS)
    for mod in index["mods"]:
        measure(f"{mod['id']}: the number of releases", len(mod["releases"]), CLIENT_RELEASES_PER_MOD)
        for what, value, limit in (("gallery pictures", len(mod["gallery"]), CLIENT_GALLERY),
                                   ("bullet points", len(mod["adds"]), CLIENT_ADDS),
                                   ("tags", len(mod["tags"]), CLIENT_TAGS)):
            if value > limit:
                errors.append(f"{mod['id']}: {value} {what}; the game refuses more than {limit}")
        for release in mod["releases"]:
            for what, value, limit in (("worlds", len(release["worlds"]), CLIENT_WORLDS),
                                       ("requirements", len(release["requires"]), CLIENT_REQUIRES),
                                       ("URLs", len(release["urls"]), CLIENT_URLS)):
                if value > limit:
                    errors.append(f"{mod['id']} {release['version']}: {value} {what}; the game refuses more than "
                                  f"{limit}")
    return errors, warnings_


# Review records

def review_path(mod_id, version):
    return REVIEWS / mod_id / f"{version}.yml"


def load_review_exemptions():
    """{(id, version): sha256} of the releases merged before review records were required."""
    if not REVIEW_EXEMPT.is_file():
        return {}
    document = safe_yaml(REVIEW_EXEMPT.read_text(encoding="utf-8"), "reviews/exempt.yml") or {}
    exempt = {}
    for item in document.get("releases", []):
        exempt[(item["mod"], str(item["version"]))] = item["sha256"]
    return exempt


def load_cook_exemptions():
    """The SHA-256 of every release approved before the cook rule (reviews/exempt.yml, before_cook_rule): its ZIP
    never changes, so the publish build and a review's fixture still read it."""
    if not REVIEW_EXEMPT.is_file():
        return set()
    document = safe_yaml(REVIEW_EXEMPT.read_text(encoding="utf-8"), "reviews/exempt.yml") or {}
    return {item["sha256"] for item in document.get("before_cook_rule", [])}


def review_record_problems(mod_id, release, text):
    """Why a review record does not approve this release; [] when it does."""
    what = f"reviews/{mod_id}/{release['version']}.yml"
    try:
        record = safe_yaml(text, what)
    except RegistryError as error:
        return [str(error)]
    problems = [f"{what} {message}" for message in schema_errors(record, load_schema("review.schema.json"))]
    if problems:
        return problems
    if record["mod"] != mod_id or record["version"] != release["version"]:
        problems.append(f"{what} records {record['mod']} {record['version']}")
    if record["sha256"] != release["sha256"] or record["size"] != release["size"]:
        problems.append(f"{what} records another ZIP (sha256 {record['sha256'][:12]}...) than the entry's")
    results = record["results"]
    # "accepted": the owner takes a release whose maps have audit errors, listed in the record as known issues.
    failed = [name for name, approving in (("package_check", ("pass",)), ("studio_check", ("pass", "accepted")))
              if results[name]["result"] not in approving]
    failed += [f"gameplay.{name}" for name in ("standard", "maw", "save_load") if results["gameplay"][name] != "pass"]
    if failed:
        problems.append(f"{what}: not every result passed ({', '.join(failed)})")
    return problems


def missing_reviews(entries, allow_pending=False):
    """Every release without a review record that approves it, except the exempt ones: the publish step refuses
    them. allow_pending (a pull request before its review): a release without a record file is pending, not a
    problem; a record that is there must still approve its release."""
    exempt = load_review_exemptions()
    problems = []
    for entry in entries:
        for release in entry["releases"]:
            key = (entry["id"], release["version"])
            if key in exempt:
                if exempt[key] != release["sha256"]:
                    problems.append(f"{entry['id']} {release['version']}: reviews/exempt.yml names another ZIP")
                continue
            path = review_path(*key)
            if not path.is_file():
                if not allow_pending:
                    problems.append(f"{entry['id']} {release['version']}: no review record (reviews/{entry['id']}/"
                                    f"{release['version']}.yml, written with tools/review_record.py before the "
                                    "merge)")
                continue
            problems.extend(review_record_problems(entry["id"], release, path.read_text(encoding="utf-8")))
    return problems


def require_reviews(entries):
    """The publish gate: every release reviewed (or exempt), else a RegistryError naming each one. Runs before the
    first public write (tools/publish_prepare.py) and again before the index is built (tools/build_site.py)."""
    unreviewed = missing_reviews(entries)
    if unreviewed:
        raise RegistryError("a release without a passing review record cannot be published (REVIEW_AGENT.md, "
                            "section 8):\n" + "\n".join(unreviewed))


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
        result = check_release_zip(zip_path, mod_id, release["version"], report, unpack_to, images,
                                   before_cook_rule=release["sha256"] in load_cook_exemptions())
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
