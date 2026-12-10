#!/usr/bin/env python3
"""Remove old images from the dev container registry. Dev only: the infrastructure pipeline runs it after each dev deployment.

    python scripts/prune_registry.py --environment dev --registry <name> --resource-group <group> [--delete]

Without --delete it is a dry run: it reads, prints what it would remove and changes nothing.

Kept, in each repository listed in KEEP:
  - the newest images (5 of the API and the media worker, 1 of the tracking and the training worker); one image is one
    manifest however many tags it has, and is as new as its newest tag;
  - every image a container app, one of its active revisions or a job refers to, by tag or by digest;
  - everything a kept image index is made of (its platform and attestation manifests have no tag of their own);
  - an untagged manifest younger than a day (a push uploads those before it tags the index);
  - anything locked against deleting or writing: a manifest, one of its tags, or its whole repository.
Repositories not listed in KEEP are never touched.

It fails closed: when it cannot read everything it needs, an image in use cannot be found in the registry, or the API app
does not run an image from this registry (so what was read cannot be what is deployed), it deletes nothing and exits with
an error. Every repository is read and planned before the first delete. Other pipelines can push and deploy meanwhile, so
just before deleting from a repository it reads the images in use and that repository again, and spares whatever has
since gained a tag or come into use.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

KEEP = {
    "cvf-api": 5,
    "cvf-worker-media": 5,
    "cvf-worker-tracking": 1,
    "cvf-worker-training": 1,
}
UNTAGGED_GRACE = timedelta(days=1)
API_APP = "cvf-dev-api"
INDEX_TYPES = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
}


class PruneError(Exception):
    """Something that makes deleting unsafe, or a delete that failed."""


@dataclass(frozen=True)
class Manifest:
    digest: str
    tags: tuple[str, ...]
    updated: datetime  # the newest of: pushed, changed, or given a tag
    children: tuple[str, ...] = ()  # the manifests an image index is made of
    locked: bool = False
    size: int = 0


@dataclass(frozen=True)
class Reference:
    repository: str
    tag: str = ""
    digest: str = ""

    def __str__(self) -> str:
        return f"{self.repository}@{self.digest}" if self.digest else f"{self.repository}:{self.tag}"


def parse_reference(image: str, login_server: str) -> Reference | None:
    """The repository and tag or digest of an image in this registry; None for an image from anywhere else."""
    host, _, rest = image.strip().partition("/")
    if host.lower() != login_server.lower() or not rest:
        return None
    rest, _, digest = rest.partition("@")
    name, _, tag = rest.rpartition(":") if ":" in rest.rsplit("/", 1)[-1] else (rest, "", "")
    if not digest and not tag:
        tag = "latest"
    return Reference(name, tag, digest)


def select(manifests: list[Manifest], references: list[Reference], keep: int, now: datetime) -> tuple[list[Manifest], dict[str, str]]:
    """What to delete in one repository (indexes before their parts), and why everything else is kept (digest -> reason)."""
    by_digest = {m.digest: m for m in manifests}
    kept: dict[str, str] = {}

    for reference in references:
        if reference.digest:
            found = [reference.digest] if reference.digest in by_digest else []
        else:
            found = [m.digest for m in manifests if reference.tag in m.tags]
        if not found:
            raise PruneError(f"{reference} is in use but is not in the registry's list: nothing is deleted")
        for digest in found:
            kept[digest] = "in use"
            # A reference to one part of an index keeps the index too.
            for parent in manifests:
                if digest in parent.children:
                    kept.setdefault(parent.digest, "holds an image in use")

    tagged = sorted((m for m in manifests if m.tags), key=lambda m: (m.updated, m.digest), reverse=True)
    for manifest in tagged[:keep]:
        kept.setdefault(manifest.digest, "the newest" if keep == 1 else f"one of the {keep} newest")

    parts = {child for m in manifests for child in m.children}
    for manifest in manifests:
        if manifest.locked:
            kept.setdefault(manifest.digest, "locked")
        elif not manifest.tags and manifest.digest not in parts and now - manifest.updated < UNTAGGED_GRACE:
            kept.setdefault(manifest.digest, "untagged but less than a day old")

    pending = list(kept)
    while pending:
        manifest = by_digest[pending.pop()]
        for child in manifest.children:
            if child in by_digest and child not in kept:
                kept[child] = "part of a kept image"
                pending.append(child)

    doomed = [m for m in manifests if m.digest not in kept]
    # An index goes before its parts, so a run that stops half way never leaves an index pointing at nothing.
    doomed.sort(key=lambda m: (not m.children, m.updated, m.digest))
    return doomed, kept


# --- Azure ------------------------------------------------------------------------------------------------------------


def run_az(*args: str) -> str:
    executable = shutil.which("az")
    if not executable:
        raise PruneError("the az CLI is not on PATH")
    result = subprocess.run([executable, *args, "--only-show-errors", "-o", "json"], capture_output=True, text=True)
    if result.returncode != 0:
        raise PruneError(f"az {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def az_json(az, *args: str):
    output = az(*args)
    try:
        return json.loads(output)
    except ValueError:
        raise PruneError(f"az {' '.join(args)} did not return JSON") from None


def _images_of(resource: dict, what: str) -> list[str]:
    template = (resource.get("properties") or {}).get("template") or {}
    containers = (template.get("containers") or []) + (template.get("initContainers") or [])
    images = [c.get("image") for c in containers]
    if not images or not all(images):
        raise PruneError(f"cannot read the images of {what}: nothing is deleted")
    return images


def images_in_use(az, group: str, login_server: str) -> list[str]:
    """Every image a container app (and each of its active revisions) or a job in the group refers to."""
    apps = az_json(az, "containerapp", "list", "-g", group)
    jobs = az_json(az, "containerapp", "job", "list", "-g", group)
    if not apps and not jobs:
        raise PruneError(f"no container app or job found in {group}: nothing is deleted")
    images: list[str] = []
    api_runs_from_here = False
    for app in apps:
        name = app["name"]
        own = _images_of(app, f"app {name}")
        images += own
        if name == API_APP:
            api_runs_from_here = any(parse_reference(image, login_server) for image in own)
        # While a new revision is failing to start, the one still serving runs an older image.
        for revision in az_json(az, "containerapp", "revision", "list", "-n", name, "-g", group):
            images += _images_of(revision, f"revision {revision.get('name')}")
    for job in jobs:
        images += _images_of(job, f"job {job['name']}")
    if not api_runs_from_here:
        raise PruneError(f"the app {API_APP} does not run an image from {login_server}: nothing is deleted")
    return sorted(set(images))


def _time(text: str) -> datetime:
    # Azure gives seven digits of a second; microseconds are plenty.
    whole = text.rstrip("Z").split(".")[0]
    return datetime.fromisoformat(whole).replace(tzinfo=timezone.utc)


def _locked(item: dict) -> bool:
    attributes = item.get("changeableAttributes") or {}
    return attributes.get("deleteEnabled") is False or attributes.get("writeEnabled") is False


def read_repository(az, registry: str, repository: str) -> list[Manifest]:
    repository_locked = _locked(az_json(az, "acr", "repository", "show", "-n", registry, "--repository", repository))
    listed = az_json(az, "acr", "manifest", "list-metadata", "-r", registry, "-n", repository)
    tags = az_json(az, "acr", "repository", "show-tags", "-n", registry, "--repository", repository, "--detail")
    tagged_at: dict[str, datetime] = {}
    locked_by_tag = {tag["digest"] for tag in tags if _locked(tag)}
    for tag in tags:
        when = _time(tag["lastUpdateTime"])
        tagged_at[tag["digest"]] = max(when, tagged_at.get(tag["digest"], when))

    manifests = []
    for item in listed:
        digest, media_type = item["digest"], item.get("mediaType")
        if not media_type:
            raise PruneError(f"{repository}@{digest} has no media type: nothing is deleted")
        children: tuple[str, ...] = ()
        if media_type in INDEX_TYPES:
            body = az_json(az, "acr", "manifest", "show", "-r", registry, "-n", f"{repository}@{digest}")
            if not body.get("manifests"):
                raise PruneError(f"cannot read the parts of the index {repository}@{digest}: nothing is deleted")
            children = tuple(part["digest"] for part in body["manifests"])
        times = [_time(item["createdTime"]), _time(item["lastUpdateTime"])]
        if digest in tagged_at:
            times.append(tagged_at[digest])
        manifests.append(
            Manifest(
                digest=digest,
                tags=tuple(item.get("tags") or ()),
                updated=max(times),
                children=children,
                locked=repository_locked or digest in locked_by_tag or _locked(item),
                size=item.get("imageSize") or 0,
            )
        )
    return manifests


def delete_manifest(az, registry: str, repository: str, digest: str) -> None:
    try:
        # Prints nothing on success, so the output is not parsed.
        az("acr", "repository", "delete", "-n", registry, "--image", f"{repository}@{digest}", "--yes")
    except PruneError as error:
        # The registry may already have removed a part together with its index.
        message = str(error).lower()
        gone = ("manifest_unknown", "manifest unknown", f"manifest {digest} is not found")
        if not any(sign in message for sign in gone):
            raise


def references_in(images: list[str], login_server: str) -> list[Reference]:
    return [r for r in (parse_reference(image, login_server) for image in images) if r]


def still_doomed(planned: list[Manifest], current: list[Manifest], doomed_now: list[Manifest]) -> list[Manifest]:
    """The planned deletes that a second reading agrees with: still there, nothing keeps them, and no tag they did not have."""
    now_by_digest = {m.digest: m for m in current}
    doomed = {m.digest for m in doomed_now}
    spared = [m for m in planned if m.digest not in doomed or set(now_by_digest[m.digest].tags) - set(m.tags)]
    keep = {m.digest for m in spared}
    while spared:
        for child in spared.pop().children:
            if child in now_by_digest and child not in keep:
                keep.add(child)
                spared.append(now_by_digest[child])
    return [m for m in planned if m.digest not in keep]


def prune(az, registry: str, group: str, delete: bool, now: datetime, out=print) -> int:
    """Plan every repository, then (with ``delete``) remove what the plans name. Returns how many manifests were chosen
    (in a dry run) or deleted."""
    # Also proves the registry belongs to the group whose apps and jobs are read below.
    login_server = az_json(az, "acr", "show", "-n", registry, "-g", group)["loginServer"]
    repositories = az_json(az, "acr", "repository", "list", "-n", registry)
    if not set(repositories) & set(KEEP):
        out("The registry has none of the repositories to prune yet.")
        return 0
    images = images_in_use(az, group, login_server)
    out("Images in use:")
    for image in images:
        out(f"  {image}")
    references = references_in(images, login_server)
    missing = sorted({r.repository for r in references if r.repository in KEEP and r.repository not in repositories})
    if missing:
        raise PruneError(f"in use but not in the registry: {', '.join(missing)}: nothing is deleted")

    plans = []
    for repository in sorted(repositories):
        if repository not in KEEP:
            out(f"\n{repository}: not in the list of repositories to prune, left alone")
            continue
        manifests = read_repository(az, registry, repository)
        used = [r for r in references if r.repository == repository]
        doomed, kept = select(manifests, used, KEEP[repository], now)
        plans.append((repository, doomed))
        out(f"\n{repository}: {len(manifests)} manifests, keep {len(kept)}, {'delete' if delete else 'would delete'} {len(doomed)}")
        for manifest in sorted(manifests, key=lambda m: (m.updated, m.digest), reverse=True):
            verdict = f"keep   ({kept[manifest.digest]})" if manifest.digest in kept else "delete"
            tags = ", ".join(tag[:12] for tag in manifest.tags) or "untagged"
            out(f"  {manifest.updated:%Y-%m-%d %H:%M}  {manifest.digest[:19]}  {manifest.size / 1e6:8.1f} MB  {tags}  {verdict}")

    total = sum(len(doomed) for _, doomed in plans)
    # Layers that images share are counted once for each, so the registry frees less than this.
    size = sum(m.size for _, doomed in plans for m in doomed) / 1e9
    if not delete:
        out(f"\nDry run: {total} manifests ({size:.1f} GB before shared layers) would be deleted. Nothing was changed.")
        return total
    deleted: list[Manifest] = []
    for repository, planned in plans:
        if not planned:
            continue
        # What is in use first, then the registry: an image pushed and deployed in between is then in both.
        references = references_in(images_in_use(az, group, login_server), login_server)
        current = read_repository(az, registry, repository)
        doomed_now, _ = select(current, [r for r in references if r.repository == repository], KEEP[repository], now)
        confirmed = still_doomed(planned, current, doomed_now)
        for manifest in planned:
            if manifest not in confirmed:
                out(f"spared {repository}@{manifest.digest}: it changed or came into use since the plan")
        for manifest in confirmed:
            delete_manifest(az, registry, repository, manifest.digest)
            deleted.append(manifest)
            out(f"deleted {repository}@{manifest.digest}")
    size = sum(m.size for m in deleted) / 1e9
    out(f"\nDeleted {len(deleted)} manifests ({size:.1f} GB before shared layers).")
    return len(deleted)


def main(argv: list[str] | None = None, az=run_az) -> int:
    parser = argparse.ArgumentParser(description="Remove old images from the dev container registry.")
    parser.add_argument("--environment", required=True)
    parser.add_argument("--registry", required=True)
    parser.add_argument("--resource-group", required=True)
    parser.add_argument("--delete", action="store_true", help="really delete; without it, only say what would go")
    args = parser.parse_args(argv)
    # The registry's name carries its environment (main.bicep: cvf<env><suffix>).
    if args.environment != "dev" or not args.registry.startswith("cvfdev"):
        print("only dev: no image is ever pruned anywhere else", file=sys.stderr)
        return 2
    try:
        prune(az, args.registry, args.resource_group, args.delete, datetime.now(timezone.utc))
    except PruneError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
