"""The code layer's encryption (design 10 section 5): AES-256-GCM, one shot, with the role, version and platform as associated data."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .archive import MAX_CODE_LAYER_BYTES

MAGIC = b"FCL1"
NONCE_BYTES = 12
TAG_BYTES = 16


class CodeLayerError(ValueError):
    """The code layer cannot be encrypted or decrypted."""


def new_key() -> bytes:
    """A fresh 32-byte content key: one per bundle version."""
    return os.urandom(32)


def derive_code_key(master: bytes, role: str, version: str) -> bytes:
    """The content key of one bundle version, derived from a master secret (HMAC-SHA256 over the role and version).

    Both platform builds of a version derive the same key without sharing anything, and a different role or version gives an unrelated key.
    """
    if len(master) < 32:
        raise CodeLayerError("the master secret for code keys is at least 32 bytes")
    return hmac.new(master, f"FCL1-key|{role}|{version}".encode("ascii"), hashlib.sha256).digest()


def key_to_text(key: bytes) -> str:
    return base64.b64encode(key).decode("ascii")


def key_from_text(text: str) -> bytes:
    key = base64.b64decode(text.strip(), validate=True)
    if len(key) != 32:
        raise CodeLayerError("a content key is 32 bytes")
    return key


def associated_data(role: str, version: str, platform: str) -> bytes:
    return f"FCL1|{role}|{version}|{platform}".encode("ascii")


def encrypt_code_layer(plain_file: Path, out_file: Path, key: bytes, role: str, version: str, platform: str) -> None:
    """``plain_file`` (the tar.gz of the compiled code) -> ``out_file`` = ``FCL1 | nonce | tag | ciphertext``."""
    if len(key) != 32:
        raise CodeLayerError("a content key is 32 bytes")
    plain = Path(plain_file).read_bytes()
    if len(plain) > MAX_CODE_LAYER_BYTES:
        raise CodeLayerError("the code layer is larger than 256 MiB; it is encrypted in one piece")
    nonce = os.urandom(NONCE_BYTES)
    sealed = AESGCM(key).encrypt(nonce, plain, associated_data(role, version, platform))  # ciphertext followed by the tag
    ciphertext, tag = sealed[:-TAG_BYTES], sealed[-TAG_BYTES:]
    Path(out_file).write_bytes(MAGIC + nonce + tag + ciphertext)


def decrypt_code_layer(encrypted_file: Path, key: bytes, role: str, version: str, platform: str) -> bytes:
    """The reference reader of the format (the connector's reader is written from the same page): tests use it to prove what was written can be read."""
    data = Path(encrypted_file).read_bytes()
    if len(data) < len(MAGIC) + NONCE_BYTES + TAG_BYTES or data[: len(MAGIC)] != MAGIC:
        raise CodeLayerError("not a code layer")
    nonce = data[4 : 4 + NONCE_BYTES]
    tag = data[4 + NONCE_BYTES : 4 + NONCE_BYTES + TAG_BYTES]
    ciphertext = data[4 + NONCE_BYTES + TAG_BYTES :]
    try:
        return AESGCM(key).decrypt(nonce, ciphertext + tag, associated_data(role, version, platform))
    except InvalidTag as exc:
        raise CodeLayerError("the code layer does not decrypt with this key, role, version and platform") from exc
