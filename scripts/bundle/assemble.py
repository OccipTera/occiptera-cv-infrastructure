"""Assemble one bundle for one platform into a folder laid out exactly as the private container (design 10 section 1), ready to upload.

    python -m scripts.bundle.assemble --config bundle.yaml --version 1.0.0 --platform win-x64 \
        --base-dir build/base --role-dir build/role --code-dir build/code --out out \
        --cuda 12.8 --capabilities 7.0,7.5,8.6 --kinds tracking.run,reanchor.run --mtime 1790000000

The signing key comes from the environment variable ``BUNDLE_SIGNING_KEY`` (PEM), never from a file in a repository. The code layer's key is
derived per role and version from ``BUNDLE_CODE_KEY_MASTER`` (base64, at least 32 bytes), so both platform builds of a version get the same key;
without it (a local trial) a random key is made and written beside the bundle.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml

from .archive import build_layer_archive, sha256_file
from .crypto import derive_code_key, encrypt_code_layer, key_to_text, new_key
from .locks import RUNNER_ID, check_hashed_lock, checked_relative_path, runner_environment_target
from .manifest import Layer, ManifestError, build_manifest, manifest_sha256, sign_manifest

_TORCH_PIN = re.compile(r"^[0-9]+(\.[0-9]+){1,3}$")


@dataclass(frozen=True)
class BundleConfig:
    role: str
    entry_module: str
    python: str
    lock_file: str
    torch_version: str
    torchvision_version: str
    cuda: str
    code_packages: list[str]
    extra_files: list[dict[str, str]]
    min_connector_version: str
    # Hash-locked, binary-only installs of the role lock (``requireHashes``) and the runner environments (design 237 section 4).
    require_hashes: bool = False
    runner_environments: tuple[dict[str, str], ...] = ()


def load_config(path: Path) -> BundleConfig:
    """Read and check a worker repository's ``bundle.yaml`` (design 10 section 7). A typo fails here, not in the build."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ManifestError("bundle.yaml: a mapping is expected")
    known = {"role", "entryModule", "python", "lockFile", "torch", "codePackages", "extraFiles", "minConnectorVersion", "requireHashes", "runnerEnvironments"}
    unknown = set(data) - known
    if unknown:
        raise ManifestError(f"bundle.yaml: unknown keys {sorted(unknown)}")
    for name in ("role", "entryModule", "python", "lockFile", "torch", "codePackages"):
        if name not in data:
            raise ManifestError(f"bundle.yaml: {name} is missing")
    torch = data["torch"]
    if not isinstance(torch, dict) or set(torch) != {"version", "vision", "cuda"}:
        raise ManifestError("bundle.yaml: torch needs version, vision and cuda")
    for name in ("version", "vision"):
        if not _TORCH_PIN.fullmatch(str(torch[name])):
            raise ManifestError(f"bundle.yaml: torch.{name} must be an exact version")
    packages = data["codePackages"]
    if not isinstance(packages, list) or not packages or not all(isinstance(p, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", p) for p in packages):
        raise ManifestError("bundle.yaml: codePackages must list top-level package names (the module allowlist)")
    extras = data.get("extraFiles") or []
    if not isinstance(extras, list) or not all(isinstance(e, dict) and set(e) == {"from", "to"} for e in extras):
        raise ManifestError("bundle.yaml: extraFiles are { from, to } pairs")
    for extra in extras:
        destination = str(extra["to"])
        if destination.startswith(("/", "\\")) or ".." in destination.replace("\\", "/").split("/"):
            raise ManifestError("bundle.yaml: extraFiles destinations stay inside the role layer")
    root = Path(path).resolve().parent
    for index, extra in enumerate(extras):
        checked_relative_path(root, extra["from"], f"extraFiles[{index}].from")
    require_hashes = data.get("requireHashes", False)
    if not isinstance(require_hashes, bool):
        raise ManifestError("bundle.yaml: requireHashes is true or false")
    lock_path = checked_relative_path(root, data["lockFile"], "lockFile")
    if require_hashes and lock_path.is_file():
        check_hashed_lock(lock_path.read_text(encoding="utf-8"), f"lock {data['lockFile']}")
    environments = _runner_environments(data.get("runnerEnvironments"), root)
    return BundleConfig(
        role=str(data["role"]), entry_module=str(data["entryModule"]), python=str(data["python"]), lock_file=str(data["lockFile"]),
        torch_version=str(torch["version"]), torchvision_version=str(torch["vision"]), cuda=str(torch["cuda"]),
        code_packages=list(packages), extra_files=[{k: str(v) for k, v in e.items()} for e in extras],
        min_connector_version=str(data.get("minConnectorVersion", "0.1.0")), require_hashes=require_hashes, runner_environments=environments,
    )


def _runner_environments(value: object, root: Path) -> tuple[dict[str, str], ...]:
    """``runnerEnvironments: [{id, lockFile, to}]``: each a hash-locked set of wheels in its own folder of the role layer."""
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(e, dict) and set(e) == {"id", "lockFile", "to"} for e in value):
        raise ManifestError("bundle.yaml: runnerEnvironments are { id, lockFile, to } entries")
    seen: set[str] = set()
    result = []
    for entry in value:
        runner_id = str(entry["id"])
        if not RUNNER_ID.fullmatch(runner_id) or runner_id in seen:
            raise ManifestError("bundle.yaml: a runnerEnvironments id is lowercase letters, digits and hyphens, and used once")
        seen.add(runner_id)
        if str(entry["to"]) != runner_environment_target(runner_id):
            raise ManifestError(f"bundle.yaml: runnerEnvironments[{runner_id}].to must be {runner_environment_target(runner_id)}")
        lock = checked_relative_path(root, entry["lockFile"], f"runnerEnvironments[{runner_id}].lockFile")
        if lock.is_file():
            check_hashed_lock(lock.read_text(encoding="utf-8"), f"runner lock {entry['lockFile']}")
        result.append({"id": runner_id, "lockFile": str(entry["lockFile"]), "to": str(entry["to"])})
    return tuple(result)


def assemble(
    config: BundleConfig, *, version: str, platform: str, base_dir: Path, role_dir: Path, code_dir: Path, out: Path,
    compute_capabilities: list[str], kinds: list[str], mtime: int, signing_key_pem: bytes, code_key: bytes | None = None,
) -> dict[str, str]:
    """Build the layers, encrypt the code layer, write and sign the manifest. Returns the facts the release needs.

    The two halves are also run apart by the pipeline: ``make_archives`` on the (untrusted) build runner, ``assemble_from_archives`` where the keys are.
    """
    with tempfile.TemporaryDirectory() as scratch:
        archives = make_archives(config, base_dir=base_dir, role_dir=role_dir, code_dir=code_dir, scratch=Path(scratch), mtime=mtime)
        return assemble_from_archives(
            config, version=version, platform=platform, archives=archives, out=out, compute_capabilities=compute_capabilities, kinds=kinds,
            signing_key_pem=signing_key_pem, code_key=code_key,
        )


def make_archives(config: BundleConfig, *, base_dir: Path, role_dir: Path, code_dir: Path, scratch: Path, mtime: int) -> dict[str, Path]:
    """The three plain layer archives (base, role, code) in ``scratch``. No key is needed, so this is the half that may run beside untrusted code."""
    archives = {"base": scratch / "base.tar.gz", "role": scratch / f"{config.role}.tar.gz", "code": scratch / "code.tar.gz"}
    for kind, folder in (("base", base_dir), ("role", role_dir), ("code", code_dir)):
        build_layer_archive(folder, archives[kind], mtime=mtime)
    return archives


def assemble_from_archives(
    config: BundleConfig, *, version: str, platform: str, archives: dict[str, Path], out: Path, compute_capabilities: list[str],
    kinds: list[str], signing_key_pem: bytes, code_key: bytes | None = None, skip_plain_layers: bool = False,
) -> dict[str, str]:
    """Hash the base and role archives, encrypt the code archive, write and sign the manifest.

    Archives are only read as bytes (never unpacked). With ``skip_plain_layers`` the base and role layers are not copied into ``out`` (the publisher
    already holds those bytes; the signed manifest names them by digest, and the upload checks every digest again).
    """
    out = Path(out)
    key = code_key if code_key is not None else new_key()
    layers: list[Layer] = []
    with tempfile.TemporaryDirectory() as scratch:
        for name, kind in (("base", "base"), (config.role, "role")):
            archive = Path(archives[kind])
            digest, size = sha256_file(archive), archive.stat().st_size
            if not skip_plain_layers:
                _store_layer(out, archive, digest)
            layers.append(Layer(name, kind, digest, size))

        encrypted = Path(scratch) / "code.fcl"
        encrypt_code_layer(Path(archives["code"]), encrypted, key, config.role, version, platform)
        code_digest = sha256_file(encrypted)
        _store_layer(out, encrypted, code_digest)
        layers.append(Layer("code", "code", code_digest, encrypted.stat().st_size))

    manifest = build_manifest(
        role=config.role, version=version, platform=platform, entry_module=config.entry_module, layers=layers,
        cuda_version=config.cuda, compute_capabilities=compute_capabilities, min_connector_version=config.min_connector_version, kinds=kinds,
    )
    signature = sign_manifest(manifest, signing_key_pem)
    base = out / config.role / version / platform
    base.mkdir(parents=True, exist_ok=True)
    (base / "manifest.json").write_bytes(manifest)
    (base / "manifest.sig").write_bytes(signature)
    key_file = out / config.role / version / "code.key"
    key_file.parent.mkdir(parents=True, exist_ok=True)
    if not key_file.exists():
        key_file.write_text(key_to_text(key), encoding="ascii")
    return {"role": config.role, "version": version, "platform": platform, "manifestSha256": manifest_sha256(manifest)}


def _store_layer(out: Path, archive: Path, digest: str) -> None:
    """Layers are named by digest; one that is already there is the same bytes, so it is not written again."""
    target = out / "layers" / digest
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_bytes(archive.read_bytes())


def bundles_yaml_entry(release: dict[str, str], platforms: list[str]) -> dict:
    """The entry the API's ``bundles.yaml`` needs (the digest of the manifest it should serve, and the platforms it exists for)."""
    return {release["role"]: {"version": release["version"], "manifestSha256": release["manifestSha256"], "platforms": sorted(platforms)}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--platform", required=True)
    parser.add_argument("--base-dir", required=True, type=Path)
    parser.add_argument("--role-dir", required=True, type=Path)
    parser.add_argument("--code-dir", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--capabilities", required=True, help="comma-separated, from torch.cuda.get_arch_list()")
    parser.add_argument("--kinds", required=True, help="comma-separated workloads the role's handlers carry")
    parser.add_argument("--mtime", required=True, type=int)
    args = parser.parse_args(argv)

    pem = os.environ.get("BUNDLE_SIGNING_KEY", "").encode("utf-8")
    if not pem:
        print("BUNDLE_SIGNING_KEY is not set", file=sys.stderr)
        return 2
    config = load_config(args.config)
    master_text = os.environ.get("BUNDLE_CODE_KEY_MASTER", "")
    code_key = derive_code_key(base64.b64decode(master_text, validate=True), config.role, args.version) if master_text else None
    release = assemble(
        config, version=args.version, platform=args.platform, base_dir=args.base_dir, role_dir=args.role_dir, code_dir=args.code_dir,
        out=args.out, compute_capabilities=args.capabilities.split(","), kinds=args.kinds.split(","), mtime=args.mtime,
        signing_key_pem=pem, code_key=code_key,
    )
    print(json.dumps(release))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
