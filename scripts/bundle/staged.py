"""The bundle build in two halves, so the half that runs a worker repository's code never holds a key (task #319).

``build_local --stage-only`` (the build job; no secret) writes a folder of UNSIGNED material::

    unsigned/base.tar.gz  role.tar.gz  code.tar.gz  bundle.yaml  facts.json

``python -m scripts.bundle.staged sign`` (the sign job; the keys; this repository's code only) reads it as plain bytes (nothing in it is ever unpacked or run),
checks the facts, encrypts the code layer, writes and signs the manifest, and writes ``signed/``: the encrypted code layer, ``code.key``, the manifest and
its signature. ``python -m scripts.bundle.staged place`` (the publish job; no key) puts the unsigned base and role archives in a bundle folder under their
digests, next to ``signed/``, which is the layout ``publish_hosted`` uploads (it checks every digest against the signed manifest first).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import sys
from pathlib import Path

from .archive import sha256_file
from .assemble import BundleConfig, assemble_from_archives, bundles_yaml_entry, load_config, make_archives
from .crypto import derive_code_key
from .manifest import PLATFORMS
from .trusted_keys import TrustedKeyError, fingerprint, load as load_trusted, require_listed, spki_of_private_pem

ARCHIVES = {"base": "base.tar.gz", "role": "role.tar.gz", "code": "code.tar.gz"}
_CAPABILITY = re.compile(r"^[0-9]{1,2}\.[0-9]$")
_KIND = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
_FACT_KEYS = {"role", "version", "platform", "capabilities", "kinds", "mtime"}


class StagedError(Exception):
    """The staged material is not what a build produces."""


def write_unsigned(out: Path, *, config_path: Path, config: BundleConfig, base_dir: Path, role_dir: Path, code_dir: Path, version: str, platform: str,
                   capabilities: str, kinds: str, mtime: int) -> Path:
    """The build job's output folder: the three plain archives, the role's bundle.yaml and the facts read from the build."""
    folder = Path(out)
    folder.mkdir(parents=True, exist_ok=True)
    scratch = folder / ".scratch"
    scratch.mkdir(exist_ok=True)
    made = make_archives(config, base_dir=base_dir, role_dir=role_dir, code_dir=code_dir, scratch=scratch, mtime=mtime)
    for kind, name in ARCHIVES.items():
        shutil.move(str(made[kind]), folder / name)
    scratch.rmdir()
    shutil.copy2(config_path, folder / "bundle.yaml")
    facts = {"role": config.role, "version": version, "platform": platform, "capabilities": capabilities.split(","), "kinds": kinds.split(","), "mtime": mtime}
    (folder / "facts.json").write_text(json.dumps(facts, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return folder


def read_facts(folder: Path, *, role: str, version: str, platform: str) -> dict:
    """The facts file of an unsigned folder, refused unless it names exactly the run's role, version and platform and has well-formed lists."""
    try:
        facts = json.loads((Path(folder) / "facts.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StagedError(f"facts.json is unreadable: {exc}") from exc
    if not isinstance(facts, dict) or set(facts) != _FACT_KEYS:
        raise StagedError("facts.json does not have exactly the expected keys")
    if (facts["role"], facts["version"], facts["platform"]) != (role, version, platform) or platform not in PLATFORMS:
        raise StagedError("facts.json names another role, version or platform than this run")
    caps, kinds = facts["capabilities"], facts["kinds"]
    if not isinstance(caps, list) or not 1 <= len(caps) <= 32 or not all(isinstance(c, str) and _CAPABILITY.fullmatch(c) for c in caps):
        raise StagedError("facts.json: capabilities are not CUDA architectures like 8.6")
    if not isinstance(kinds, list) or not 1 <= len(kinds) <= 32 or not all(isinstance(k, str) and _KIND.fullmatch(k) for k in kinds):
        raise StagedError("facts.json: kinds are not workload names like tracking.run")
    if not isinstance(facts["mtime"], int):
        raise StagedError("facts.json: mtime is not an integer")
    for name in ARCHIVES.values():
        path = Path(folder) / name
        if not path.is_file() or path.is_symlink():
            raise StagedError(f"{name} is missing or not a plain file")
    return facts


def sign(folder: Path, out: Path, *, role: str, version: str, platform: str, signing_key_pem: bytes, master_b64: str, trusted_file: Path | None = None) -> dict:
    """Sign the unsigned folder. Refuses a signing key that is not in the trusted list, and a role that is not the run's."""
    keys = load_trusted(trusted_file) if trusted_file else load_trusted()
    entry = require_listed(spki_of_private_pem(signing_key_pem), keys)
    facts = read_facts(folder, role=role, version=version, platform=platform)
    config = load_config(Path(folder) / "bundle.yaml")
    if config.role != role:
        raise StagedError(f"bundle.yaml names the role {config.role!r}, the run is for {role!r}")
    if not master_b64:
        raise StagedError("BUNDLE_CODE_KEY_MASTER is empty")
    code_key = derive_code_key(base64.b64decode(master_b64, validate=True), role, version)
    archives = {kind: Path(folder) / name for kind, name in ARCHIVES.items()}
    release = assemble_from_archives(
        config, version=version, platform=platform, archives=archives, out=out, compute_capabilities=facts["capabilities"], kinds=facts["kinds"],
        signing_key_pem=signing_key_pem, code_key=code_key, skip_plain_layers=True,
    )
    release["keyId"], release["keySha256"] = entry["id"], entry["sha256"]
    return release


def place(unsigned: Path, bundle: Path, *, role: str, version: str, platform: str) -> list[str]:
    """Copy the unsigned base and role archives into ``bundle/layers/<sha256>``. Which layers the manifest names is checked at upload, not here."""
    read_facts(unsigned, role=role, version=version, platform=platform)
    placed: list[str] = []
    for kind in ("base", "role"):
        source = Path(unsigned) / ARCHIVES[kind]
        digest = sha256_file(source)
        target = Path(bundle) / "layers" / digest
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copyfile(source, target)
        placed.append(digest)
    return placed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("sign", "place"):
        p = sub.add_parser(name)
        p.add_argument("--unsigned", required=True, type=Path)
        p.add_argument("--role", required=True)
        p.add_argument("--version", required=True)
        p.add_argument("--platform", default="win-x64")
    sub.choices["sign"].add_argument("--out", required=True, type=Path)
    sub.choices["place"].add_argument("--bundle", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "sign":
            pem = os.environ.get("BUNDLE_SIGNING_KEY", "").encode("utf-8")
            if not pem:
                raise StagedError("BUNDLE_SIGNING_KEY is not set")
            release = sign(args.unsigned, args.out, role=args.role, version=args.version, platform=args.platform, signing_key_pem=pem,
                           master_b64=os.environ.get("BUNDLE_CODE_KEY_MASTER", "").strip())
            print(json.dumps(release))
            print(json.dumps(bundles_yaml_entry(release, [args.platform])))
        else:
            place(args.unsigned, args.bundle, role=args.role, version=args.version, platform=args.platform)
    except (StagedError, TrustedKeyError, ValueError, OSError) as exc:
        print(f"staged: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
