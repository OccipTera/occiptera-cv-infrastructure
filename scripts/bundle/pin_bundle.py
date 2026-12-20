"""The pin pull request of publish-bundle.yml (task #319): after a bundle is published, pin its version and manifest digest in the API's
``foundry_api/compute/bundles.yaml``. The API serves a bundle only when its pin names the version and the SHA-256 of the manifest's bytes.

    python -m scripts.bundle.pin_bundle fetch  --account A --role R --version V --platform P --out DIR   # manifest.json and manifest.sig from the private container
    python -m scripts.bundle.pin_bundle verify --dir DIR --role R --version V --platform P                # signature against trusted_keys.json; prints the digest
    python -m scripts.bundle.pin_bundle apply  --file bundles.yaml --role R --version V --digest H --platform P

``apply`` edits the one role's block of the file as text: only that block's ``version`` and ``manifestSha256`` lines (and a platform added to its
``platforms`` list), every other line, comment and the spacing stay as they are. It refuses a version that is not strictly newer than the pinned one.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from .manifest import manifest_sha256, verify_manifest
from .trusted_keys import TrustedKeyError, load as load_trusted

_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_ROLE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_PLATFORM = re.compile(r"^(win|linux)-x64$")
CONTAINER = "compute-bundles"


class PinError(Exception):
    """The pin cannot be made, or the bundle in the container is not one to pin."""


def _version_key(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def apply_pin(text: str, *, role: str, version: str, digest: str, platform: str) -> str:
    """``text`` (the bundles.yaml) with the block of ``role`` pinned to ``version`` and ``digest``. Nothing else is touched."""
    if not _ROLE.fullmatch(role) or not _VERSION.fullmatch(version) or not _DIGEST.fullmatch(digest) or not _PLATFORM.fullmatch(platform):
        raise PinError("role, version, a 64-character lowercase hex digest and platform must each be well formed")
    lines = text.splitlines(keepends=True)
    in_bundles = False
    start = None
    for number, line in enumerate(lines):
        if re.match(r"^bundles:\s*(#.*)?$", line):
            in_bundles = True
        elif in_bundles and re.match(rf"^  {re.escape(role)}:\s*(#.*)?$", line):
            if start is not None:
                raise PinError(f"the role {role} appears twice")
            start = number
    if start is None:
        raise PinError(f"bundles.yaml has no block for the role {role}")
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or lines[end].lstrip().startswith("#") or lines[end].startswith("    ")):
        end += 1
    block = range(start + 1, end)
    found: dict[str, int] = {}
    for number in block:
        match = re.match(r"^    (version|manifestSha256|platforms):", lines[number])
        if match:
            if match.group(1) in found:
                raise PinError(f"the block of {role} repeats {match.group(1)}")
            found[match.group(1)] = number
    if set(found) != {"version", "manifestSha256", "platforms"}:
        raise PinError(f"the block of {role} does not have version, manifestSha256 and platforms")
    current = re.match(r'^    version:\s*"?([0-9.]+)"?', lines[found["version"]])
    if not current or not _VERSION.fullmatch(current.group(1)):
        raise PinError("the pinned version is not three dotted numbers")
    if _version_key(version) <= _version_key(current.group(1)):
        raise PinError(f"{version} is not newer than the pinned {current.group(1)}: a pin only moves forward (revert a pin by hand)")

    def replace_value(number: int, key: str, value: str) -> None:
        match = re.match(rf'^(    {key}:\s*)"?[^"#\r\n]*"?(\s*(#.*)?)(\r?\n?)$', lines[number])
        if not match:
            raise PinError(f"cannot read the {key} line of {role}")
        lines[number] = f'{match.group(1)}"{value}"{match.group(2)}{match.group(4)}'

    replace_value(found["version"], "version", version)
    replace_value(found["manifestSha256"], "manifestSha256", digest)
    platforms_line = lines[found["platforms"]]
    listed = re.match(r"^(    platforms:\s*)\[([^\]]*)\](\s*(#.*)?)(\r?\n?)$", platforms_line)
    if not listed:
        raise PinError(f"the platforms of {role} are not a one-line list")
    items = [item.strip().strip('"').strip("'") for item in listed.group(2).split(",") if item.strip()]
    if platform not in items:
        items.append(platform)
        lines[found["platforms"]] = f"{listed.group(1)}[{', '.join(chr(34) + i + chr(34) for i in sorted(items))}]{listed.group(3)}{listed.group(5)}"
    return "".join(lines)


def verify_pinned_manifest(directory: Path, *, role: str, version: str, platform: str, trusted_file: Path | None = None) -> dict[str, str]:
    """Re-read what is in the container: the signature must verify, over the exact bytes, against a trusted key; the manifest must be this bundle."""
    keys = load_trusted(trusted_file) if trusted_file else load_trusted()
    manifest = (Path(directory) / "manifest.json").read_bytes()
    signature = (Path(directory) / "manifest.sig").read_bytes()
    import base64

    signer = next((k for k in keys if verify_manifest(manifest, signature, base64.b64decode(k["spki"]))), None)
    if signer is None:
        raise PinError("the manifest's signature verifies against none of the trusted keys")
    content = json.loads(manifest)
    if (content.get("role"), content.get("version"), content.get("platform")) != (role, version, platform):
        raise PinError("the manifest in the container names another role, version or platform than this run")
    return {"digest": manifest_sha256(manifest), "keyId": signer["id"], "keySha256": signer["sha256"]}


def fetch(account: str, role: str, version: str, platform: str, out: Path) -> None:
    from azure.identity import DefaultAzureCredential
    from azure.storage.blob import BlobServiceClient

    if not re.fullmatch(r"[a-z0-9]{3,24}", account):
        raise PinError("the storage account name is not well formed")
    container = BlobServiceClient(f"https://{account}.blob.core.windows.net", credential=DefaultAzureCredential()).get_container_client(CONTAINER)
    Path(out).mkdir(parents=True, exist_ok=True)
    for name in ("manifest.json", "manifest.sig"):
        data = container.get_blob_client(f"{role}/{version}/{platform}/{name}").download_blob().readall()
        (Path(out) / name).write_bytes(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("fetch", "verify", "apply"):
        p = sub.add_parser(name)
        p.add_argument("--role", required=True)
        p.add_argument("--version", required=True)
        p.add_argument("--platform", required=True)
    sub.choices["fetch"].add_argument("--account", required=True)
    sub.choices["fetch"].add_argument("--out", required=True, type=Path)
    sub.choices["verify"].add_argument("--dir", required=True, type=Path)
    sub.choices["apply"].add_argument("--file", required=True, type=Path)
    sub.choices["apply"].add_argument("--digest", required=True)
    args = parser.parse_args(argv)
    try:
        if not (_ROLE.fullmatch(args.role) and _VERSION.fullmatch(args.version) and _PLATFORM.fullmatch(args.platform)):
            raise PinError("role, version or platform is not well formed")
        if args.command == "fetch":
            fetch(args.account, args.role, args.version, args.platform, args.out)
        elif args.command == "verify":
            facts = verify_pinned_manifest(args.dir, role=args.role, version=args.version, platform=args.platform)
            output = os.environ.get("GITHUB_OUTPUT")
            if output:
                with open(output, "a", encoding="utf-8") as handle:
                    handle.write(f"digest={facts['digest']}\nkey_id={facts['keyId']}\nkey_sha256={facts['keySha256']}\n")
            print(f"manifest sha256 {facts['digest']} signed by {facts['keyId']}")
        else:
            with open(args.file, encoding="utf-8", newline="") as handle:
                original = handle.read()
            pinned = apply_pin(original, role=args.role, version=args.version, digest=args.digest, platform=args.platform)
            with open(args.file, "w", encoding="utf-8", newline="") as handle:
                handle.write(pinned)
    except (PinError, TrustedKeyError, OSError, ValueError, KeyError) as exc:
        print(f"pin: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
