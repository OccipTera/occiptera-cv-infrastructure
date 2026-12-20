"""The reviewed list of bundle signing public keys the pipeline accepts (``trusted_keys.json``, next to this file).

The pipeline's sign job derives the public key from the secret ``BUNDLE_SIGNING_KEY`` and refuses to sign unless it is listed here, and the publish and
pin jobs verify the manifest against these keys, not against a value derived from the secret (which would only check the key against itself).
Changing the file is a pull request the owner reviews; it should hold the same keys the released connector embeds.

    python -m scripts.bundle.trusted_keys spki       # a key's base64 SPKI (--id to pick one), for --public-key
    python -m scripts.bundle.trusted_keys check-key  # reads BUNDLE_SIGNING_KEY from the environment and fails unless its public key is listed
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import sys
from pathlib import Path

DEFAULT_FILE = Path(__file__).with_name("trusted_keys.json")
_HEX64 = re.compile(r"[a-f0-9]{64}")


class TrustedKeyError(Exception):
    """The key list is unusable, or a key is not on it."""


def fingerprint(spki: bytes) -> str:
    return hashlib.sha256(spki).hexdigest()


def load(path: Path = DEFAULT_FILE) -> list[dict[str, str]]:
    """The listed keys; each entry's fingerprint must match its key, and an empty or placeholder list is an error (fail closed)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TrustedKeyError(f"cannot read {path}: {exc}") from exc
    keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(keys, list) or not keys:
        raise TrustedKeyError("no trusted bundle signing key is listed: add the public key in a reviewed pull request")
    out: list[dict[str, str]] = []
    for entry in keys:
        spki_text = str(entry.get("spki", "")) if isinstance(entry, dict) else ""
        try:
            spki = base64.b64decode(spki_text, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise TrustedKeyError(f"key {entry.get('id') if isinstance(entry, dict) else '?'}: not base64 (a placeholder?)") from exc
        if len(spki) != 91 or spki[:2] != b"\x30\x59":
            raise TrustedKeyError("a listed key is not a P-256 SubjectPublicKeyInfo")
        stated = str(entry.get("sha256", ""))
        if not _HEX64.fullmatch(stated) or stated != fingerprint(spki):
            raise TrustedKeyError(f"key {entry.get('id')}: its sha256 does not match the key")
        out.append({"id": str(entry.get("id", "")), "spki": spki_text, "sha256": stated})
    return out


def spki_of_private_pem(pem: bytes) -> bytes:
    from cryptography.hazmat.primitives import serialization

    key = serialization.load_pem_private_key(pem, password=None)
    return key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def require_listed(spki: bytes, keys: list[dict[str, str]]) -> dict[str, str]:
    for entry in keys:
        if base64.b64decode(entry["spki"]) == spki:
            return entry
    raise TrustedKeyError(f"the signing key (sha256 {fingerprint(spki)}) is not in trusted_keys.json: refusing to sign")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["spki", "check-key"])
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE)
    parser.add_argument("--id", default="", help="for spki: the key with this id (default: the first key)")
    args = parser.parse_args(argv)
    try:
        keys = load(args.file)
        if args.command == "spki":
            chosen = [k for k in keys if k["id"] == args.id] if args.id else keys[:1]
            if not chosen:
                raise TrustedKeyError(f"no trusted key with the id {args.id!r}")
            print(chosen[0]["spki"])
        else:
            entry = require_listed(spki_of_private_pem(os.environ.get("BUNDLE_SIGNING_KEY", "").encode("utf-8")), keys)
            print(f"signing key {entry['id']} (sha256 {entry['sha256']}) is trusted")
    except (TrustedKeyError, ValueError) as exc:
        print(f"trusted keys: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
