"""Upload one built bundle to a deployed environment's private ``compute-bundles`` container, from this machine.

    python -m scripts.bundle.publish_hosted --bundle-dir D:/b/bundle --role tracking --version 0.0.4 --platform win-x64 \
        --account cvfdevequjckql --public-key <base64 SPKI of the release key>

It signs in as YOU (``az login``; your account needs "Storage Blob Data Contributor" on the container), the same layout and rules the pipeline's publish
step uses (design 10 section 1): layers first, then the key, the signature and last the manifest; a layer or key that is already stored is skipped, and a
manifest that is already stored stops the upload (a published version is never re-made; use a new version). Before anything is sent it checks that the
manifest's signature verifies against ``--public-key`` and that every layer file matches its digest, so a bundle the connector would refuse is never
uploaded. It prints the ``bundles.yaml`` entry the API needs at the end.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path
from typing import Any

from .archive import sha256_file
from .manifest import manifest_sha256, verify_manifest

CONTAINER = "compute-bundles"


class PublishError(Exception):
    """The bundle is not fit to upload, or it is already published."""


def check_bundle(bundle_dir: Path, role: str, version: str, platform: str, public_key_spki: bytes) -> tuple[bytes, dict[str, Any]]:
    """The manifest bytes and its content, after the signature and every layer's digest and size have been checked."""
    base = bundle_dir / role / version
    manifest_path = base / platform / "manifest.json"
    signature_path = base / platform / "manifest.sig"
    key_path = base / "code.key"
    for path in (manifest_path, signature_path, key_path):
        if not path.is_file():
            raise PublishError(f"{path} is missing: build the bundle first")
    manifest = manifest_path.read_bytes()
    if not verify_manifest(manifest, signature_path.read_bytes(), public_key_spki):
        raise PublishError("the manifest's signature does not verify against the public key given: it was signed with another key, "
                           "and a connector would refuse this bundle")
    content = json.loads(manifest)
    for layer in content["layers"]:
        path = bundle_dir / "layers" / layer["sha256"]
        if not path.is_file():
            raise PublishError(f"layer {layer['name']} ({layer['sha256'][:12]}) is missing")
        if path.stat().st_size != layer["sizeBytes"] or sha256_file(path) != layer["sha256"]:
            raise PublishError(f"layer {layer['name']} does not match its digest or size")
    return manifest, content


def publish(container: Any, bundle_dir: Path, role: str, version: str, platform: str, public_key_spki: bytes, log=print) -> dict[str, str]:
    """Upload in the safe order. ``container`` is an Azure container client (or a double with the same methods)."""
    manifest, content = check_bundle(bundle_dir, role, version, platform, public_key_spki)
    base = f"{role}/{version}"
    manifest_name = f"{base}/{platform}/manifest.json"
    if container.get_blob_client(manifest_name).exists():
        raise PublishError(f"{manifest_name} is already published; a published version is not re-made (build a new version)")

    def put(name: str, path: Path, *, skip_if_present: bool) -> None:
        blob = container.get_blob_client(name)
        if skip_if_present and blob.exists():
            log(f"already stored: {name}")
            return
        with path.open("rb") as handle:
            blob.upload_blob(handle, overwrite=False, max_concurrency=4)
        log(f"uploaded: {name}")

    for layer in content["layers"]:
        put(f"layers/{layer['sha256']}", bundle_dir / "layers" / layer["sha256"], skip_if_present=True)
    put(f"{base}/code.key", bundle_dir / base / "code.key", skip_if_present=True)
    put(f"{base}/{platform}/manifest.sig", bundle_dir / base / platform / "manifest.sig", skip_if_present=False)
    put(manifest_name, bundle_dir / base / platform / "manifest.json", skip_if_present=False)
    return {"role": role, "version": version, "manifestSha256": manifest_sha256(manifest), "platform": platform}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bundle-dir", required=True, type=Path, help="the `bundle` folder build_local wrote")
    parser.add_argument("--role", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--platform", default="win-x64")
    parser.add_argument("--account", required=True, help="the storage account name of the environment (the STORAGE_ACCOUNT variable)")
    parser.add_argument("--public-key", required=True, help="base64 of the release public key (SubjectPublicKeyInfo)")
    args = parser.parse_args(argv)

    try:
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import BlobServiceClient
    except ImportError:
        print("this needs azure-identity and azure-storage-blob (pip install azure-identity azure-storage-blob)", file=sys.stderr)
        return 2
    try:
        public_key = base64.b64decode(args.public_key, validate=True)
        service = BlobServiceClient(f"https://{args.account}.blob.core.windows.net", credential=DefaultAzureCredential())
        entry = publish(service.get_container_client(CONTAINER), args.bundle_dir.resolve(), args.role, args.version, args.platform, public_key)
    except PublishError as exc:
        print(f"not published: {exc}", file=sys.stderr)
        return 1

    print()
    print(f"Published {entry['role']} {entry['version']} ({entry['platform']}).")
    print("The API's bundles.yaml entry (foundry_api/compute/bundles.yaml, under `bundles:`):")
    print(f"  {entry['role']}: {{ version: \"{entry['version']}\", manifestSha256: \"{entry['manifestSha256']}\", platforms: [\"{entry['platform']}\"] }}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
