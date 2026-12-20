#!/usr/bin/env python3
"""Checks index.json against index.json.sig and keys/mod_registry_ed25519.pub, as the game does.

    python3 tools/verify_index.py index.json index.json.sig [--key keys/mod_registry_ed25519.pub] [--slot 3]

The signature file is the updater's format ({"key": <slot>, "algorithm": "ed25519", "signature": <base64>}) over
the exact bytes of index.json, so the game checks it with verifyManifestSignature and the registry's key slot.
Ed25519 verification follows RFC 8032 in plain Python: no package beyond the standard library is needed.
"""
import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path

P = 2 ** 255 - 19
Q = 2 ** 252 + 27742317777372353535851937790883648493
D = -121665 * pow(121666, P - 2, P) % P
SQRT_M1 = pow(2, (P - 1) // 4, P)


def recover_x(y, sign):
    xx = (y * y - 1) * pow(D * y * y + 1, P - 2, P) % P
    x = pow(xx, (P + 3) // 8, P)
    if (x * x - xx) % P:
        x = x * SQRT_M1 % P
    if (x * x - xx) % P:
        return None
    if x == 0 and sign:
        return None
    if x & 1 != sign:
        x = P - x
    return x


def point_add(a, b):
    x1, y1, z1, t1 = a
    x2, y2, z2, t2 = b
    pa = (y1 - x1) * (y2 - x2) % P
    pb = (y1 + x1) * (y2 + x2) % P
    pc = 2 * t1 * t2 * D % P
    pd = 2 * z1 * z2 % P
    e, f, g, h = pb - pa, pd - pc, pd + pc, pb + pa
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def point_mul(scalar, point):
    result = (0, 1, 1, 0)
    while scalar:
        if scalar & 1:
            result = point_add(result, point)
        point = point_add(point, point)
        scalar >>= 1
    return result


def decode_point(data):
    if len(data) != 32:
        return None
    y = int.from_bytes(data, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    if y >= P:
        return None
    x = recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % P)


def points_equal(a, b):
    return (a[0] * b[2] - b[0] * a[2]) % P == 0 and (a[1] * b[2] - b[1] * a[2]) % P == 0


BASE_Y = 4 * pow(5, P - 2, P) % P
BASE = (recover_x(BASE_Y, 0), BASE_Y, 1, recover_x(BASE_Y, 0) * BASE_Y % P)


def ed25519_verify(public_key, message, signature):
    if len(public_key) != 32 or len(signature) != 64:
        return False
    a = decode_point(public_key)
    r = decode_point(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if a is None or r is None or s >= Q:
        return False
    h = int.from_bytes(hashlib.sha512(signature[:32] + public_key + message).digest(), "little") % Q
    return points_equal(point_mul(s, BASE), point_add(r, point_mul(h, a)))


def verify(index_bytes, signature_bytes, public_key_hex, slot):
    """Returns None when the signature verifies, otherwise the reason."""
    try:
        document = json.loads(signature_bytes)
        if document.get("algorithm") != "ed25519":
            return "unsupported signature algorithm"
        if document.get("key") != slot:
            return f"signed with key slot {document.get('key')}, expected {slot}"
        signature = base64.b64decode(document["signature"], validate=True)
    except (ValueError, KeyError, TypeError) as error:
        return f"malformed signature file: {error}"
    if not ed25519_verify(bytes.fromhex(public_key_hex.strip()), index_bytes, signature):
        return "the signature is invalid"
    return None


def main():
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("index")
    parser.add_argument("signature")
    parser.add_argument("--key", default=str(root / "keys" / "mod_registry_ed25519.pub"))
    parser.add_argument("--slot", type=int, default=3)
    args = parser.parse_args()
    problem = verify(Path(args.index).read_bytes(), Path(args.signature).read_bytes(),
                     Path(args.key).read_text(encoding="utf-8"), args.slot)
    if problem:
        print(f"{args.index}: {problem}")
        return 1
    print(f"{args.index}: the signature verifies (key slot {args.slot})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
