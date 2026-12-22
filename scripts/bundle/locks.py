"""Lock files and relative paths of a role's ``bundle.yaml``, and the pip steps that install them (design 237, section 4).

One place for the rules, used by ``assemble.load_config`` (so a mistake fails before a build), by ``build_local`` and by the pipeline's role-layer
step (``python -m scripts.bundle.locks``), so the three install a role the same way:

* a *hashed* lock (every requirement carries ``--hash=sha256:``) is installed with ``--require-hashes --only-binary=:all:``, so nothing is built from
  a source distribution and nothing unpinned or altered is accepted;
* a *runner environment* is such a lock installed into its own folder inside the role layer, ``site-packages/cvf_runners/<id>/site``, which a sandboxed
  external runner puts on its ``sys.path``; its bytecode is compiled here because the runner cannot write ``.pyc`` files.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from .manifest import ManifestError

RUNNER_ID = re.compile(r"[a-z][a-z0-9-]*")
_DRIVE = re.compile(r"^[A-Za-z]:")
_TORCH = re.compile(r"^(torch|torchvision)\s*(==|$|\s|;|\[)", re.IGNORECASE)
_HASH = re.compile(r"--hash=sha256:[0-9a-f]{64}")


def runner_environment_target(runner_id: str) -> str:
    return f"site-packages/cvf_runners/{runner_id}/site"


def checked_relative_path(base: Path, relative: object, what: str) -> Path:
    """``relative`` resolved inside ``base``: no absolute path, drive letter, ``..`` or backslash trick, and no symlink on the way."""
    text = str(relative)
    posix = text.replace("\\", "/")
    if not text or posix.startswith("/") or _DRIVE.match(text) or ".." in posix.split("/") or "\x00" in text:
        raise ManifestError(f"bundle.yaml: {what} must be a relative path inside the role repository")
    base_resolved = Path(base).resolve()
    walk = Path(base)
    for part in [p for p in posix.split("/") if p not in ("", ".")]:
        walk = walk / part
        if walk.is_symlink():
            raise ManifestError(f"bundle.yaml: {what} must not be or pass through a symbolic link")
    resolved = (Path(base) / posix).resolve()
    if resolved != base_resolved and base_resolved not in resolved.parents:
        raise ManifestError(f"bundle.yaml: {what} must be a relative path inside the role repository")
    return resolved


def lock_entries(text: str) -> list[list[str]]:
    """The lock's requirements, each as its own lines (the requirement line, then its ``--hash`` lines). Comments and blank lines are dropped."""
    entries: list[list[str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if entries and (raw[:1] in (" ", "\t") or line.startswith("--hash=")) and entries[-1][-1].endswith("\\"):
            entries[-1].append(line)
        else:
            entries.append([line])
    return entries


def check_hashed_lock(text: str, what: str) -> None:
    """Every requirement has at least one sha256 hash; no index, link or editable option, no URL or VCS requirement."""
    for entry in lock_entries(text):
        head = entry[0]
        if head.startswith("-"):
            raise ManifestError(f"{what}: option lines ({head.split()[0]}) are not allowed in a hashed lock")
        if any(tok.startswith("--") and not tok.startswith("--hash=") for tok in head.split()):
            raise ManifestError(f"{what}: {head.split()[0]} carries an option other than --hash")
        if " @ " in head or "://" in head.split("--hash")[0]:
            raise ManifestError(f"{what}: {head.split()[0]} is a URL or VCS requirement; a hashed lock lists only pinned wheels")
        if "==" not in head.split("--hash")[0]:
            raise ManifestError(f"{what}: {head.split()[0]} is not pinned with ==")
        if not _HASH.search(" ".join(entry)):
            raise ManifestError(f"{what}: {head.split()[0]} has no --hash=sha256: (a hashed lock hashes every requirement)")
        for line in entry[1:]:
            if not _HASH.fullmatch(line.rstrip("\\ ").strip()):
                raise ManifestError(f"{what}: unexpected line after {head.split()[0]}: {line[:60]}")


def without_torch(text: str) -> str:
    """The lock without PyTorch and torchvision (they are in the base layer), keeping each remaining requirement whole, hashes included."""
    kept = [" ".join(e) if len(e) == 1 else "\n".join(e) for e in lock_entries(text) if not _TORCH.match(e[0])]
    return "\n".join(kept) + "\n"


Runner = Callable[..., object]


def _pip(py: Path, *args: str) -> list[str]:
    return [str(py), "-m", "pip", "install", *args]


def install_hashed(run: Runner, py: Path, lock: Path, target: Path, cache: list[str]) -> None:
    """The exact arguments of every hashed install: dependencies come only from the lock, hashes are required, only wheels are used."""
    run(_pip(py, *cache, "--no-deps", "--require-hashes", "--only-binary=:all:", "--target", str(target), "-r", str(lock)))


def install_runner_environment(run: Runner, py: Path, lock: Path, role_dir: Path, to: str, cache: list[str]) -> Path:
    """One runner environment, installed and byte-compiled. Returns its folder."""
    check_hashed_lock(lock.read_text(encoding="utf-8"), f"runner lock {lock.name}")
    target = Path(role_dir) / to
    target.mkdir(parents=True, exist_ok=True)
    install_hashed(run, py, lock, target, cache)
    # The sandboxed runner starts with -I and cannot write .pyc files; unchecked-hash bytecode is also the same bytes on every build.
    # -s/-p record a fixed name instead of the build machine's path. One wheel with a deliberately invalid test file must not fail the build.
    try:
        run([str(py), "-m", "compileall", "-q", "--invalidation-mode", "unchecked-hash", "-s", str(target), "-p", "/runner-site", str(target)])
    except Exception as exc:  # noqa: BLE001 - the runner falls back to compiling in memory for any file left out
        print(f"compileall reported a file it could not compile ({type(exc).__name__}); continuing", flush=True)
    return target


def install_role_layer(config, role_repo: Path, role_dir: Path, py: Path, run: Runner, cache: list[str], *, legacy: Callable[[], None]) -> None:
    """The role's own lock, then each runner environment. ``legacy`` installs an unhashed lock (the tracking role's, which holds a git requirement)."""
    role_repo = Path(role_repo)
    lock = checked_relative_path(role_repo, config.lock_file, "lockFile")
    if config.require_hashes:
        text = lock.read_text(encoding="utf-8")
        kept = without_torch(text)  # PyTorch is in the base layer: only what is installed here must carry hashes
        check_hashed_lock(kept, f"lock {config.lock_file}")
        filtered = Path(role_dir).parent / "role-lock.txt"  # beside the layer, not in it
        filtered.parent.mkdir(parents=True, exist_ok=True)
        filtered.write_text(kept, encoding="utf-8")
        site = Path(role_dir) / "site-packages"
        site.mkdir(parents=True, exist_ok=True)
        install_hashed(run, py, filtered, site, cache)
    else:
        legacy()
    for env in config.runner_environments:
        env_lock = checked_relative_path(role_repo, env["lockFile"], f"runnerEnvironments[{env['id']}].lockFile")
        install_runner_environment(run, py, env_lock, role_dir, env["to"], cache)


def _run(command: list[str]) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, check=True)


def main(argv: list[str] | None = None) -> int:
    """The pipeline's role-layer step: ``python -m scripts.bundle.locks --config role/bundle.yaml --role-repo role --py PY --role-dir build/role``."""
    from .assemble import load_config

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--role-repo", required=True, type=Path)
    parser.add_argument("--py", required=True, type=Path)
    parser.add_argument("--role-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    config = load_config(args.config)
    cache = ["--no-cache-dir"]

    def legacy() -> None:
        lock = checked_relative_path(args.role_repo, config.lock_file, "lockFile")
        text = "\n".join(line for line in lock.read_text(encoding="utf-8").splitlines() if not _TORCH.match(line.strip())) + "\n"
        filtered = args.role_dir.parent / "role-lock.txt"
        filtered.parent.mkdir(parents=True, exist_ok=True)
        filtered.write_text(text, encoding="utf-8")
        site = args.role_dir / "site-packages"
        site.mkdir(parents=True, exist_ok=True)
        _run(_pip(args.py, *cache, "--no-deps", "--target", str(site), "-r", str(filtered)))

    install_role_layer(config, args.role_repo, args.role_dir, args.py, _run, cache, legacy=legacy)
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PIP_DISABLE_PIP_VERSION_CHECK", "1")
    sys.exit(main())
