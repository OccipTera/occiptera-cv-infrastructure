"""The signed manifest (design 10 sections 2 and 3).

The manifest is written once as bytes and those exact bytes are signed: ECDSA over P-256 with SHA-256, signature in DER. A reader must verify the
signature over the bytes it was given before it parses them, so nothing here ever re-serialises a manifest after signing.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from .cuda_drivers import min_driver

PLATFORMS = ("win-x64", "linux-x64")
LAYER_KINDS = ("base", "role", "code")
_ROLE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_VERSION = re.compile(r"^[0-9]+(\.[0-9]+){0,3}$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MODULE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")


class ManifestError(ValueError):
    """The manifest would be one the connector refuses."""


@dataclass(frozen=True)
class Layer:
    name: str
    kind: str
    sha256: str
    size_bytes: int


def build_manifest(
    *, role: str, version: str, platform: str, entry_module: str, layers: list[Layer], cuda_version: str,
    compute_capabilities: list[str], min_connector_version: str, kinds: list[str],
) -> bytes:
    """The manifest bytes, checked against the rules the connector applies. Keys are sorted so the same inputs give the same bytes."""
    if not _ROLE.fullmatch(role):
        raise ManifestError("role: lowercase letters, digits, dash or underscore")
    if not _VERSION.fullmatch(version) or not _VERSION.fullmatch(min_connector_version):
        raise ManifestError("version: dotted numbers")
    if platform not in PLATFORMS:
        raise ManifestError(f"platform: one of {PLATFORMS}")
    if not _MODULE.fullmatch(entry_module):
        raise ManifestError("entryModule: a dotted Python module name")
    if not 1 <= len(layers) <= 16:
        raise ManifestError("layers: between 1 and 16")
    names: set[str] = set()
    for layer in layers:
        if not _NAME.fullmatch(layer.name) or layer.name.lower() in names:
            raise ManifestError(f"layer {layer.name!r}: an unsafe or repeated name")
        names.add(layer.name.lower())
        if layer.kind not in LAYER_KINDS or not re.fullmatch(r"[a-f0-9]{64}", layer.sha256) or layer.size_bytes <= 0:
            raise ManifestError(f"layer {layer.name!r}: malformed")
    if sum(1 for layer in layers if layer.kind == "code") != 1:
        raise ManifestError("a bundle carries exactly one code layer")
    if not compute_capabilities or not kinds:
        raise ManifestError("computeCapabilities and kinds cannot be empty")
    document = {
        "role": role,
        "version": version,
        "platform": platform,
        "entryModule": entry_module,
        "layers": [
            {"name": layer.name, "kind": layer.kind, "sha256": layer.sha256, "sizeBytes": layer.size_bytes} for layer in layers
        ],
        "cudaVersion": cuda_version,
        "minDriver": min_driver(cuda_version, platform),
        "computeCapabilities": sorted(compute_capabilities, key=lambda c: tuple(int(p) for p in c.split("."))),
        "minConnectorVersion": min_connector_version,
        "kinds": sorted(kinds),
    }
    return json.dumps(document, sort_keys=True, indent=2, ensure_ascii=True).encode("utf-8")


def manifest_sha256(manifest: bytes) -> str:
    return hashlib.sha256(manifest).hexdigest()


def sign_manifest(manifest: bytes, private_key_pem: bytes) -> bytes:
    """The DER signature over exactly ``manifest``."""
    key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ManifestError("the signing key must be an ECDSA P-256 key")
    return key.sign(manifest, ec.ECDSA(hashes.SHA256()))


def verify_manifest(manifest: bytes, signature: bytes, public_key_spki: bytes) -> bool:
    """What the connector does: verify the signature over the bytes with a trusted public key (SubjectPublicKeyInfo, DER)."""
    key = serialization.load_der_public_key(public_key_spki)
    if not isinstance(key, ec.EllipticCurvePublicKey):
        return False
    try:
        key.verify(signature, manifest, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        return False
    return True


def generate_key_pair() -> tuple[bytes, bytes]:
    """``(private key PEM, public key SPKI DER)``: for the owner's one-time key ceremony and for tests."""
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    )
    public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return private, public
