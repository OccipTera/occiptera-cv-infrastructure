"""The guards of publish-bundle.yml, run BEFORE any secret is used (task #319). Every input of that workflow is untrusted: ``gh workflow run`` can send
anything (the choice list of ``role`` is not enforced for an API dispatch) and a run started from another branch has the same inputs.

    python -m scripts.bundle.validate_inputs syntax                          # the run's own inputs, from the environment; no repository needed
    python -m scripts.bundle.validate_inputs checkout --worker-dir <path>    # the worker repository, fetched with its tags and branches (git only)

The inputs arrive in the environment (BUNDLE_ROLE, BUNDLE_VERSION, BUNDLE_CORE_REF, BUNDLE_ROLE_REF, BUNDLE_PUBLISH) and are never put into a shell command.
This script reads files of the worker repository as text and runs only ``git``; it never imports, builds or runs anything from it.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROLES = ("tracking", "training")
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
CORE_REF = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$")
ROLE_TAG = re.compile(r"^bundle-v([0-9]+\.[0-9]+\.[0-9]+)$")
# A branch name for a build that is not published: letters, digits, dot, dash, underscore and slash; no "..", no leading dash or slash, no "@{".
SAFE_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,98}$")
DEVELOPMENT_REF = "refs/heads/development"
_CORE_PIN = re.compile(r"^\s*occiptera-cv-core\s*@\s*git\+https://github\.com/OccipTera/occiptera-cv-core\.git@(v[0-9]+\.[0-9]+\.[0-9]+)\s*$", re.M)


class InputError(Exception):
    """An input or the repository state is one the pipeline refuses."""


def _is_safe_branch(ref: str) -> bool:
    return bool(SAFE_BRANCH.fullmatch(ref)) and ".." not in ref and "//" not in ref and not ref.endswith(("/", ".", ".lock")) and "/." not in ref


def validate_syntax(*, role: str, version: str, core_ref: str, role_ref: str, publish: bool, github_ref: str) -> list[str]:
    """Every problem with the inputs themselves (an empty list means they are well formed), without looking at any repository."""
    problems: list[str] = []
    if role not in ROLES:
        problems.append(f"role must be one of {', '.join(ROLES)}")
    if not VERSION.fullmatch(version):
        problems.append("version must be three dotted numbers like 0.2.0")
    if not CORE_REF.fullmatch(core_ref):
        problems.append("core_ref must be a release tag like v0.9.0")
    if publish:
        if not ROLE_TAG.fullmatch(role_ref):
            problems.append("a published run needs role_ref to be a tag like bundle-v0.2.0")
        if github_ref != DEVELOPMENT_REF:
            problems.append("a published run must be started from the development branch of this repository")
    elif not (ROLE_TAG.fullmatch(role_ref) or _is_safe_branch(role_ref)):
        problems.append("role_ref must be a tag like bundle-v0.2.0 or a plain branch name")
    tag = ROLE_TAG.fullmatch(role_ref)
    if tag and VERSION.fullmatch(version) and tag.group(1) != version:
        problems.append(f"the tag {role_ref} and the version {version} differ")
    return problems


def _git(directory: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(directory), "-c", "core.hooksPath=/dev/null", *args], capture_output=True, text=True, check=False)


def resolve_role_ref(worker_dir: Path, role_ref: str) -> str:
    """The commit SHA the ref names: a tag first, else a branch of origin (a branch only passes the syntax check when the run is not published)."""
    for candidate in (f"refs/tags/{role_ref}^{{commit}}", f"refs/remotes/origin/{role_ref}^{{commit}}"):
        result = _git(worker_dir, "rev-parse", "--verify", "--quiet", candidate)
        if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", result.stdout.strip()):
            return result.stdout.strip()
    raise InputError(f"{role_ref} is not a tag or branch of the worker repository")


def verify_checkout(worker_dir: Path, *, role: str, version: str, core_ref: str, role_ref: str, publish: bool) -> str:
    """What only the repository can show. Returns the commit SHA to build.

    A published run: the tag's commit is on origin/development, the tag's version is the run's version, ``bundle.yaml`` names the run's role and
    ``requirements_core.txt`` pins the run's core tag. (``bundle.yaml`` carries no version of its own: the tag is where the version lives.)
    """
    sha = resolve_role_ref(worker_dir, role_ref)
    is_tag = bool(ROLE_TAG.fullmatch(role_ref))
    if publish:
        if not is_tag:
            raise InputError("a published run needs a bundle tag")
        if _git(worker_dir, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/development").returncode != 0:
            raise InputError("origin/development of the worker repository was not fetched")
        if _git(worker_dir, "merge-base", "--is-ancestor", sha, "refs/remotes/origin/development").returncode != 0:
            raise InputError(f"{role_ref} ({sha[:12]}) is not on the worker repository's development branch")
    config = _git(worker_dir, "show", f"{sha}:bundle.yaml")
    if config.returncode != 0:
        raise InputError("the worker repository has no bundle.yaml at that commit")
    data = yaml.safe_load(config.stdout)
    if not isinstance(data, dict) or data.get("role") != role:
        raise InputError(f"bundle.yaml at {sha[:12]} does not name the role {role}")
    if is_tag or publish:
        requirements = _git(worker_dir, "show", f"{sha}:requirements_core.txt")
        match = _CORE_PIN.search(requirements.stdout) if requirements.returncode == 0 else None
        if not match or match.group(1) != core_ref:
            raise InputError(f"core_ref {core_ref} is not the core tag the worker pins in requirements_core.txt ({match.group(1) if match else 'none found'})")
    return sha


def _env_inputs() -> dict:
    return {
        "role": os.environ.get("BUNDLE_ROLE", ""), "version": os.environ.get("BUNDLE_VERSION", ""), "core_ref": os.environ.get("BUNDLE_CORE_REF", ""),
        "role_ref": os.environ.get("BUNDLE_ROLE_REF", ""), "publish": os.environ.get("BUNDLE_PUBLISH", "").lower() == "true",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("syntax")
    sub.add_parser("checkout").add_argument("--worker-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    inputs = _env_inputs()
    try:
        problems = validate_syntax(**inputs, github_ref=os.environ.get("GITHUB_REF", ""))
        if problems:
            raise InputError("; ".join(problems))
        if args.command == "checkout":
            sha = verify_checkout(args.worker_dir, **inputs)
            output = os.environ.get("GITHUB_OUTPUT")
            if output:
                with open(output, "a", encoding="utf-8") as handle:
                    handle.write(f"sha={sha}\n")
            print(f"{inputs['role_ref']} is {sha}")
    except InputError as exc:
        # The message can quote an input: keep it to one printable line so it cannot start a workflow command of its own.
        print("::error::" + re.sub(r"[^ -~]", "?", str(exc)).replace("::", ": :"))
        return 1
    print("inputs are fine")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
