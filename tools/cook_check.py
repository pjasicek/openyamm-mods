"""The cook rules of a content mod's release ZIP, as `oymap mod check` and `oymap mod zip` apply them (OpenYAMM:
openyamm-studio/core/Mods.cpp checkModCook, tools/cook_mod.py, docs/modding/TEXTURES_AND_PROPS.md "Cooking").

A mod ships its cooked textures (.oytex) in two profiles: desktop (BC) under assets/, Android (ETC2, EAC, ASTC) under
cooked/android/assets/. Map faces use textures_x4/ on desktop and textures_x2/ on Android. Other paths match.
Refused: anything else under cooked/, a texture of one profile
without its counterpart in the other (a half cook: neither GPU samples the other's codecs), a texture in the other
profile's place, a pair cooked from different sources or for different uses, a texture a cooked GLB names that the ZIP
lacks, a face atlas manifest without its atlas. Noted, never refused (PNG works everywhere): a GLB with embedded PNG
textures. Pure Python, header reads only.
"""
import json
import struct

HEADER_BYTES = 120
MAGIC = 0x313030584554594F
VERSION = 3
DESKTOP_CODECS = {1: "bc7", 2: "bc4", 3: "bc5", 7: "bc1"}
ANDROID_CODECS = {4: "etc2_rgba", 5: "eac_r", 6: "eac_rg", 8: "etc2_rgb", 9: "astc_4x4"}
OVERLAY = "cooked/android/"
# A GLB's JSON chunk is read whole; a model's is far below this.
MAX_GLB_JSON_BYTES = 16 * 1024 * 1024


def header_fields(data):
    """(codec, semantic, cutoff, levels, source hash, width, height) of a cooked texture, or a problem text."""
    if len(data) < HEADER_BYTES:
        return "truncated"
    fields = struct.unpack("<15Q", data[:HEADER_BYTES])
    if fields[0] != MAGIC:
        return "not a cooked texture"
    if fields[1] != VERSION:
        return f"cooked texture version {fields[1]}, not {VERSION}"
    return fields[2], fields[3], fields[4], fields[7], fields[8], fields[5], fields[6]


def glb_images(data):
    """The images of a GLB's JSON chunk, or None when it is no GLB."""
    if len(data) < 20 or data[:4] != b"glTF":
        return None
    length, kind = struct.unpack("<II", data[12:20])
    if kind != 0x4E4F534A or length > min(len(data) - 20, MAX_GLB_JSON_BYTES):
        return None
    try:
        document = json.loads(data[20:20 + length].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    images = document.get("images", []) if isinstance(document, dict) else []
    return images if isinstance(images, list) else None


def check_cook(read, names, report):
    """`names`: the mod's files relative to its folder; `read(name, max_bytes)` returns a file's bytes (the first
    `max_bytes` at most). Adds refusals to report.errors and notes to report.notes."""
    desktop, android = {}, {}
    for name in names:
        lowered = name.lower()
        if lowered.startswith("cooked/"):
            if not (lowered.startswith(OVERLAY + "assets/") and lowered.endswith(".oytex")):
                report.errors.append(f"{name}: cooked/ holds only cooked/android/assets/**.oytex (the Android "
                                     "overlay)")
                continue
            key = lowered[len(OVERLAY):]
            if key.startswith("assets/textures_x4/"):
                report.errors.append(f"{name}: mobile surfaces belong in assets/textures_x2/")
                continue
            if key.startswith("assets/textures_x2/"):
                key = "assets/textures_x4/" + key.removeprefix("assets/textures_x2/")
            android[key] = name
        elif lowered.startswith("assets/") and lowered.endswith(".oytex"):
            if lowered.startswith("assets/textures_x2/"):
                report.errors.append(f"{name}: desktop surfaces belong in assets/textures_x4/")
                continue
            desktop[lowered] = name

    headers = {}
    for profile, files, codecs in (("desktop", desktop, DESKTOP_CODECS), ("Android", android, ANDROID_CODECS)):
        for key, name in files.items():
            fields = header_fields(read(name, HEADER_BYTES))
            if isinstance(fields, str):
                report.errors.append(f"{name}: {fields}")
            elif fields[0] not in codecs:
                report.errors.append(f"{name}: a texture of the other profile in the {profile} profile's place")
            else:
                headers[(profile, key)] = fields
    for key in sorted(set(desktop) | set(android)):
        if key not in android:
            mobile = key.replace("assets/textures_x4/", "assets/textures_x2/", 1) if key.startswith(
                "assets/textures_x4/") else key
            report.errors.append(f"{desktop[key]}: no Android counterpart in {OVERLAY}{mobile} (a half cook: Android "
                                 "samples no desktop BC texture; tools/cook_mod.py cooks both)")
        elif key not in desktop:
            report.errors.append(f"{android[key]}: no desktop counterpart at {key} (a half cook)")
        else:
            first, second = headers.get(("desktop", key)), headers.get(("Android", key))
            if first and second and key.startswith("assets/textures_x4/"):
                width, height = first[5:]
                if (first[0] != 1 or second[0] != 9 or first[1] != 1
                        or any(n < 8 or n > 8192 or n & (n - 1) for n in (width, height))
                        or (width // 2, height // 2) != second[5:]
                        or first[3] != max(width, height).bit_length() or second[3] != first[3] - 1):
                    report.errors.append(f"{desktop[key]}: expected x4 BC7 and half-size x2 ASTC with full mip chains")
            if first and second and (first[1], first[2], first[4], first[3] > 1) != \
                    (second[1], second[2], second[4], second[3] > 1):
                report.errors.append(f"{desktop[key]}: its Android counterpart was cooked from another source or "
                                     "for another use (a stale cook)")

    lowered_names = {name.lower() for name in names}
    for name in names:
        lowered = name.lower()
        if lowered.startswith("assets/icons_x2/faces_") and lowered.endswith(".yml") and lowered.count("/") == 2:
            if lowered[:-4] + ".oytex" not in desktop:
                report.errors.append(f"{name}: its face atlas {name[:-4]}.oytex is missing")
        if not (lowered.startswith("assets/") and lowered.endswith(".glb")):
            continue
        images = glb_images(read(name, MAX_GLB_JSON_BYTES + 20))
        if images is None:
            report.errors.append(f"{name}: not a glTF binary")
            continue
        embedded = sum(1 for image in images if isinstance(image, dict) and "bufferView" in image)
        for image in images:
            uri = image.get("uri") if isinstance(image, dict) else None
            if not isinstance(uri, str):
                continue
            parts = name.split("/")[:-1] + uri.split("/")
            resolved = []
            for part in parts:
                if part == "..":
                    resolved = resolved[:-1]
                elif part not in ("", "."):
                    resolved.append(part)
            if ":" in uri or "/".join(resolved).lower() not in lowered_names:
                report.errors.append(f"{name}: its texture {uri} is missing")
        if embedded:
            report.notes.append(f"{name}: {embedded} PNG textures in the GLB (works everywhere; cooked it would take a "
                                "quarter to an eighth of the GPU memory: tools/install_model.py --mod)")
