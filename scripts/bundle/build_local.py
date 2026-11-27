"""Build one runtime bundle on THIS machine, for a local trial of the connector (design 10; the same steps as ``build-bundle.yml``, without GitHub).

    python -m scripts.bundle.build_local --role-repo ../occiptera-cv-tracking-worker --core-repo ../occiptera-cv-core --version 0.0.1

What it does, in order: downloads the standalone Python, installs PyTorch from the CUDA wheel index into it, installs the role's locked wheels, compiles
the role's own packages and the shared core to native modules (Nuitka; no ``.py`` source is shipped), reads the CUDA architectures and the handled
workloads from the result, and assembles, encrypts and signs the bundle with ``scripts.bundle.assemble``.

It signs with a THROWAWAY development key made in ``--out/dev-keys`` (never the release key, which only the pipeline holds). A connector accepts such a
bundle only when started with ``run --dev --trusted-key-file <dev-keys/public-key.b64>``. The output folder has the layout of the private container
(design 10 section 1); ``--upload-azurite`` copies it into a local Azurite container, the way the compose stack's API reads bundles.

Needs on the machine: Git, a C compiler Nuitka can use (Visual Studio Build Tools with the C++ workload on Windows, ``gcc`` and ``patchelf`` on Linux),
about 15 GB of free disk and a few GB of downloads (PyTorch). It does not need a GPU: the CUDA architecture list comes from the PyTorch wheel.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import platform as host_platform
import secrets
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

from .assemble import bundles_yaml_entry, load_config
from .manifest import generate_key_pair

# The same standalone interpreter the pipeline uses (keep in step with the env block of build-bundle.yml).
PBS_RELEASE = "20260101"
PBS_PYTHON = "3.12"

# Azurite's published development account: a well-known local-only credential, not a secret.
AZURITE_CONNECTION_STRING = (
    "DefaultEndpointsProtocol=http;AccountName=devstoreaccount1;"
    "AccountKey=Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw==;"
    "BlobEndpoint=http://127.0.0.1:10000/devstoreaccount1;"
)


class BuildError(Exception):
    """A step failed; the message says which and what to try."""


def host_platform_name() -> str:
    if sys.platform == "win32":
        return "win-x64"
    if sys.platform.startswith("linux") and host_platform.machine() in ("x86_64", "AMD64"):
        return "linux-x64"
    raise BuildError("a bundle can only be built on Windows x64 or Linux x64")


def _run(command: list[str], *, env: dict[str, str] | None = None, cwd: Path | None = None) -> None:
    print("+", " ".join(command), flush=True)
    result = subprocess.run(command, env=env, cwd=cwd, check=False)
    if result.returncode != 0:
        raise BuildError(f"{command[0]} {command[1] if len(command) > 1 else ''} failed with exit code {result.returncode}")


def _output(command: list[str], *, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(command, env=env, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise BuildError(f"{command[0]} failed: {result.stderr.strip()[-400:]}")
    return result.stdout.strip()


def download_python(platform: str, cache: Path, base: Path) -> Path:
    """The standalone CPython of ``PBS_RELEASE``, unpacked to ``base/python``; returns the interpreter."""
    triple = "x86_64-pc-windows-msvc" if platform == "win-x64" else "x86_64-unknown-linux-gnu"
    name = f"cpython-{PBS_PYTHON}-{PBS_RELEASE}-{triple}-install_only.tar.gz"
    archive = cache / name
    if not archive.exists():
        url = f"https://github.com/astral-sh/python-build-standalone/releases/download/{PBS_RELEASE}/{name}"
        print(f"downloading {url}", flush=True)
        cache.mkdir(parents=True, exist_ok=True)
        partial = archive.with_suffix(".part")
        with urllib.request.urlopen(url) as response, partial.open("wb") as handle:  # noqa: S310 (a fixed https URL)
            shutil.copyfileobj(response, handle)
        partial.replace(archive)
    base.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as tar:
        tar.extractall(base, filter="data")
    return base / "python" / ("python.exe" if platform == "win-x64" else "bin/python3")


def install_torch(py: Path, torch: str, vision: str, cuda: str) -> None:
    cuda_tag = "cu" + cuda.replace(".", "")
    _run([str(py), "-m", "pip", "install", "--no-cache-dir", f"torch=={torch}", f"torchvision=={vision}",
          "--index-url", f"https://download.pytorch.org/whl/{cuda_tag}"])


def install_role_wheels(py: Path, lock: Path, target: Path) -> None:
    """Everything the lock names except PyTorch itself (it is in the base layer); the lock pins every version."""
    lines = [
        line for line in lock.read_text(encoding="utf-8").splitlines()
        if not line.strip().lower().startswith(("torch==", "torchvision==", "torch ", "torchvision "))
    ]
    target.mkdir(parents=True, exist_ok=True)
    filtered = target.parent / "role-lock.txt"
    filtered.write_text("\n".join(lines) + "\n", encoding="utf-8")
    target.mkdir(parents=True, exist_ok=True)
    # Build tools for a source distribution (a pinned git requirement) that must see the already installed PyTorch.
    _run([str(py), "-m", "pip", "install", "--no-cache-dir", "setuptools", "wheel"])
    _run([str(py), "-m", "pip", "install", "--no-cache-dir", "--no-deps", "--no-build-isolation", "--target", str(target), "-r", str(filtered)])


def copy_extra_files(config, role_repo: Path, role_dir: Path) -> None:
    for extra in config.extra_files:
        destination = role_dir / extra["to"]
        destination.mkdir(parents=True, exist_ok=True)
        shutil.copy2(role_repo / extra["from"], destination)


def stage_sources(config, role_repo: Path, core_repo: Path, src: Path) -> None:
    """The packages that become the code layer, copied from the checkouts (the pipeline installs them from the repositories' releases instead)."""
    src.mkdir(parents=True, exist_ok=True)
    for package in config.code_packages:
        for repo in (role_repo, core_repo):
            candidate = repo / package
            if candidate.is_dir() and (candidate / "__init__.py").exists():
                shutil.copytree(candidate, src / package, ignore=shutil.ignore_patterns("__pycache__", "tests", "*.pyc"))
                break
        else:
            raise BuildError(f"the package {package} is in neither {role_repo} nor {core_repo}")


def compile_code(py: Path, config, src: Path, role_site: Path, work: Path, code: Path) -> None:
    out = work / "nuitka"
    out.mkdir(parents=True, exist_ok=True)
    code.mkdir(parents=True, exist_ok=True)
    _run([str(py), "-m", "pip", "install", "--no-cache-dir", "nuitka", "ordered-set", "zstandard"])
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(src), str(role_site)])}
    for package in config.code_packages:
        _run([str(py), "-m", "nuitka", "--module", str(src / package), f"--include-package={package}", f"--output-dir={out}",
              "--remove-output", "--assume-yes-for-downloads", "--quiet"], env=env)
    compiled = [p for p in out.iterdir() if p.suffix in (".pyd", ".so")]
    if not compiled:
        raise BuildError("nothing was compiled")
    for module in compiled:
        shutil.copy2(module, code / module.name)
    if any(code.rglob("*.py")):
        raise BuildError("a .py source is in the code layer")


def read_facts(py: Path, config, src: Path, role_site: Path) -> tuple[str, str]:
    """The CUDA architectures the PyTorch wheel was built for, and the workloads the role's handlers carry."""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(src), str(role_site)])}
    caps = _output([str(py), "-c",
                    "import torch; print(','.join(sorted({a.split('_')[1][:-1] + '.' + a.split('_')[1][-1] "
                    "for a in torch.cuda.get_arch_list() if a.startswith('sm_')})))"], env=env)
    first = config.code_packages[0]
    kinds = _output([str(py), "-c", f"from {first}.main import load_handlers; print(','.join(sorted(k.value for k in load_handlers())))"], env=env)
    if not caps or not kinds:
        raise BuildError("could not read the CUDA architectures or the handled workloads from the build")
    return caps, kinds


def ensure_dev_keys(folder: Path) -> tuple[bytes, str]:
    """A throwaway signing key pair and a code-key master, kept in ``folder`` so rebuilds of a version agree. Returns the PEM and the master (base64)."""
    folder.mkdir(parents=True, exist_ok=True)
    private_file, public_file, master_file = folder / "private-key.pem", folder / "public-key.b64", folder / "code-key-master.b64"
    if not private_file.exists():
        private, public = generate_key_pair()
        private_file.write_bytes(private)
        public_file.write_text(base64.b64encode(public).decode("ascii") + "\n", encoding="ascii")
    if not master_file.exists():
        master_file.write_text(base64.b64encode(secrets.token_bytes(48)).decode("ascii") + "\n", encoding="ascii")
    return private_file.read_bytes(), master_file.read_text(encoding="ascii").strip()


def upload_to_azurite(bundle_out: Path, role: str, version: str, connection_string: str) -> None:
    """Copy the result into the ``compute-bundles`` container of a local Azurite: layers first, the manifest last, nothing overwritten."""
    try:
        from azure.core.exceptions import ResourceExistsError
        from azure.storage.blob import BlobServiceClient
    except ImportError as exc:
        raise BuildError("--upload-azurite needs azure-storage-blob (pip install azure-storage-blob)") from exc
    service = BlobServiceClient.from_connection_string(connection_string)
    container = service.get_container_client("compute-bundles")
    try:
        container.create_container()
    except ResourceExistsError:
        pass
    files = sorted(p for p in bundle_out.rglob("*") if p.is_file())
    layers = [p for p in files if p.relative_to(bundle_out).parts[0] == "layers"]
    manifests = [p for p in files if p.name == "manifest.json"]
    others = [p for p in files if p not in layers and p not in manifests]
    for path in layers + sorted(others) + manifests:
        name = path.relative_to(bundle_out).as_posix()
        with path.open("rb") as handle:
            try:
                container.upload_blob(name, handle, overwrite=False)
            except ResourceExistsError:
                if path.name == "manifest.json":
                    raise BuildError(f"{name} is already in the container; use a new --version") from None
    print(f"uploaded {role} {version} to the local compute-bundles container")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--role-repo", required=True, type=Path, help="the worker repository checkout (holds bundle.yaml and its lock file)")
    parser.add_argument("--core-repo", required=True, type=Path, help="the occiptera-cv-core checkout")
    parser.add_argument("--config", default="bundle.yaml", help="the role's bundle.yaml, relative to --role-repo")
    parser.add_argument("--version", required=True, help="dotted numbers, for example 0.0.1; use a new one for each build you upload")
    parser.add_argument("--out", default=Path("build-local"), type=Path)
    parser.add_argument("--upload-azurite", action="store_true", help="copy the result into a local Azurite container")
    parser.add_argument("--azurite-connection-string", default=AZURITE_CONNECTION_STRING)
    args = parser.parse_args(argv)

    try:
        platform = host_platform_name()
        role_repo, core_repo = args.role_repo.resolve(), args.core_repo.resolve()
        config = load_config(role_repo / args.config)
        lock = role_repo / config.lock_file
        if not lock.is_file():
            raise BuildError(f"the lock file {lock} does not exist; the role repository has to provide it")
        out = args.out.resolve()
        work = out / "work" / f"{config.role}-{args.version}-{platform}"
        if work.exists():
            shutil.rmtree(work)
        base, role_dir, src, code = work / "base", work / "role", work / "src", work / "code"
        bundle_out = out / "bundle"

        py = download_python(platform, out / "cache", base)
        install_torch(py, config.torch_version, config.torchvision_version, config.cuda)
        role_site = role_dir / "site-packages"
        install_role_wheels(py, lock, role_site)
        copy_extra_files(config, role_repo, role_dir)
        stage_sources(config, role_repo, core_repo, src)
        compile_code(py, config, src, role_site, work, code)
        caps, kinds = read_facts(py, config, src, role_site)

        pem, master = ensure_dev_keys(out / "dev-keys")
        env = {**os.environ, "BUNDLE_SIGNING_KEY": pem.decode("utf-8"), "BUNDLE_CODE_KEY_MASTER": master}
        builder_root = Path(__file__).resolve().parents[2]
        release_json = _output([sys.executable, "-m", "scripts.bundle.assemble", "--config", str(role_repo / args.config), "--version", args.version,
                                "--platform", platform, "--base-dir", str(base), "--role-dir", str(role_dir), "--code-dir", str(code),
                                "--out", str(bundle_out), "--capabilities", caps, "--kinds", kinds, "--mtime", str(int(time.time()))],
                               env={**env, "PYTHONPATH": str(builder_root)})
        release = json.loads(release_json.splitlines()[-1])

        if args.upload_azurite:
            upload_to_azurite(bundle_out, config.role, args.version, args.azurite_connection_string)
    except BuildError as exc:
        print(f"build failed: {exc}", file=sys.stderr)
        return 1

    print()
    print(f"Built {release['role']} {release['version']} for {platform} in {bundle_out}")
    print(f"  workloads: {kinds}")
    print(f"  CUDA architectures: {caps}")
    print("The API's bundles.yaml entry for this build (the key is `bundles:` in foundry_api/compute/bundles.yaml):")
    print("  " + json.dumps(bundles_yaml_entry(release, [platform])))
    print("Run the connector against it with:")
    print(f"  foundry-connector run --dev --api <your local API> --trusted-key-file {out / 'dev-keys' / 'public-key.b64'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
