"""The owner's one-time key ceremony: make the bundle signing key pair (design 10 section 3).

    python -m scripts.bundle.generate_signing_key --private-key-out SOMEWHERE-SAFE/bundle-signing-key.pem

Writes the PRIVATE key to the path you give (refuses to overwrite one, never prints it) and prints the PUBLIC key as base64 for the connector's
trusted keys. Put the private key's text in the GitHub secret BUNDLE_SIGNING_KEY of the release environment, then delete the file or keep it in your
password manager; it must never be in a repository. Run it again only to rotate: the connector can trust two public keys at once.
"""

from __future__ import annotations

import argparse
import base64
import os
from pathlib import Path

from .manifest import generate_key_pair


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--private-key-out", required=True, type=Path)
    args = parser.parse_args(argv)
    target: Path = args.private_key_out
    if target.exists():
        print(f"{target} already exists; it is not overwritten.")
        return 2
    private, public = generate_key_pair()
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(private)
    print(f"Private key written to {target} (keep it secret; it is the value of the GitHub secret BUNDLE_SIGNING_KEY).")
    print("Public key (base64 of SubjectPublicKeyInfo), for the connector's trusted keys:")
    print(base64.b64encode(public).decode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
