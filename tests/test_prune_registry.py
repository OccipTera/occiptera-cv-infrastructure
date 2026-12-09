"""Which registry images the dev prune removes. No Azure calls: the az CLI is a fake."""

import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("prune_registry", ROOT / "scripts" / "prune_registry.py")
prune_registry = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = prune_registry
_spec.loader.exec_module(prune_registry)

Manifest = prune_registry.Manifest
Reference = prune_registry.Reference
PruneError = prune_registry.PruneError

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
SERVER = "cvfdevabc.azurecr.io"


def image(digest, days_old, *tags, children=(), locked=False):
    return Manifest(digest, tags or (), NOW - timedelta(days=days_old), tuple(children), locked)


def history(count):
    """count tagged images, v0 the newest."""
    return [image(f"sha256:{i}", i + 1, f"v{i}") for i in range(count)]


def deleted(manifests, references=(), keep=5):
    doomed, kept = prune_registry.select(manifests, list(references), keep, NOW)
    assert {m.digest for m in doomed} | set(kept) == {m.digest for m in manifests}
    assert not {m.digest for m in doomed} & set(kept)
    return [m.digest for m in doomed]


def test_the_newest_are_kept_and_the_rest_go():
    assert sorted(deleted(history(8))) == ["sha256:5", "sha256:6", "sha256:7"]


def test_nothing_goes_when_there_are_no_more_than_are_kept():
    assert deleted(history(5)) == []
    assert deleted([], keep=1) == []


def test_only_the_newest_is_kept_when_one_is_asked_for():
    assert sorted(deleted(history(3), keep=1)) == ["sha256:1", "sha256:2"]


def test_an_old_image_in_use_by_tag_is_kept_and_does_not_take_a_newer_ones_place():
    assert sorted(deleted(history(8), [Reference("cvf-api", tag="v7")])) == ["sha256:5", "sha256:6"]


def test_an_old_image_in_use_by_digest_is_kept():
    assert sorted(deleted(history(8), [Reference("cvf-api", digest="sha256:6")])) == ["sha256:5", "sha256:7"]


def test_a_manifest_with_several_tags_counts_once_and_stays_when_any_tag_is_in_use():
    manifests = history(3) + [image("sha256:shared", 30, "old-a", "old-b", "old-c")]
    assert deleted(manifests, [Reference("cvf-api", tag="old-b")], keep=3) == []
    assert deleted(manifests, keep=3) == ["sha256:shared"]


def test_a_tag_in_use_that_is_not_in_the_registry_deletes_nothing():
    with pytest.raises(PruneError, match="nothing is deleted"):
        prune_registry.select(history(8), [Reference("cvf-api", tag="gone")], 5, NOW)


def test_a_digest_in_use_that_is_not_in_the_registry_deletes_nothing():
    with pytest.raises(PruneError, match="nothing is deleted"):
        prune_registry.select(history(8), [Reference("cvf-api", digest="sha256:gone")], 5, NOW)


def test_the_parts_of_a_kept_index_are_kept():
    manifests = [
        image("sha256:index", 10, "v1", children=["sha256:amd64", "sha256:attestation"]),
        image("sha256:amd64", 10),
        image("sha256:attestation", 10),
    ]
    assert deleted(manifests, keep=1) == []


def test_an_old_index_goes_with_its_parts_and_goes_first():
    manifests = [
        image("sha256:new", 1, "v2"),
        image("sha256:amd64", 10),
        image("sha256:attestation", 10),
        image("sha256:index", 10, "v1", children=["sha256:amd64", "sha256:attestation"]),
    ]
    order = deleted(manifests, keep=1)
    assert order[0] == "sha256:index"
    assert sorted(order[1:]) == ["sha256:amd64", "sha256:attestation"]


def test_a_part_shared_with_a_kept_index_stays():
    manifests = [
        image("sha256:new", 1, "v2", children=["sha256:shared"]),
        image("sha256:old", 10, "v1", children=["sha256:shared", "sha256:only-old"]),
        image("sha256:shared", 10),
        image("sha256:only-old", 10),
    ]
    assert deleted(manifests, keep=1) == ["sha256:old", "sha256:only-old"]


def test_a_part_in_use_by_digest_keeps_its_index_and_the_other_parts():
    manifests = [
        image("sha256:new", 1, "v2"),
        image("sha256:index", 10, "v1", children=["sha256:amd64", "sha256:attestation"]),
        image("sha256:amd64", 10),
        image("sha256:attestation", 10),
    ]
    assert deleted(manifests, [Reference("cvf-api", digest="sha256:amd64")], keep=1) == []


def test_an_old_untagged_manifest_goes_but_a_fresh_one_stays():
    manifests = [image("sha256:tagged", 3, "v1"), image("sha256:orphan", 2), image("sha256:pushing", 0)]
    assert deleted(manifests) == ["sha256:orphan"]


def test_an_untagged_manifest_in_use_stays():
    manifests = [image("sha256:tagged", 3, "v1"), image("sha256:orphan", 20)]
    assert deleted(manifests, [Reference("cvf-api", digest="sha256:orphan")]) == []


def test_untagged_manifests_do_not_count_among_the_newest():
    manifests = [image("sha256:orphan", 0), image("sha256:a", 2, "a"), image("sha256:b", 3, "b")]
    assert deleted(manifests, keep=2) == []


def test_a_locked_image_stays():
    assert deleted(history(2) + [image("sha256:locked", 40, "pinned", locked=True)], keep=1) == ["sha256:1"]


@pytest.mark.parametrize(
    "text, expected",
    [
        (f"{SERVER}/cvf-api:abc", Reference("cvf-api", tag="abc")),
        (f"{SERVER.upper()}/cvf-api:abc", Reference("cvf-api", tag="abc")),
        (f"{SERVER}/cvf-api", Reference("cvf-api", tag="latest")),
        (f"{SERVER}/cvf-api@sha256:abc", Reference("cvf-api", digest="sha256:abc")),
        (f"{SERVER}/cvf-api:abc@sha256:def", Reference("cvf-api", tag="abc", digest="sha256:def")),
        ("mcr.microsoft.com/azuredocs/containerapps-helloworld:latest", None),
        ("otherregistry.azurecr.io/cvf-api:abc", None),
    ],
)
def test_image_references_are_read(text, expected):
    assert prune_registry.parse_reference(text, SERVER) == expected


class FakeAz:
    """Eight API images (v0 the newest); the app runs v0, its old revision v6, and a job v7."""

    def __init__(self, fail_on=None, apps=None, jobs=None):
        self.calls = []
        self.deleted = []
        self.fail_on = fail_on
        self.apps = [self._resource("cvf-dev-api", "v0")] if apps is None else apps
        self.jobs = [self._resource("cvf-dev-media-playback", "v7")] if jobs is None else jobs

    @staticmethod
    def _resource(name, tag):
        return {"name": name, "properties": {"template": {"containers": [{"image": f"{SERVER}/cvf-api:{tag}"}]}}}

    def __call__(self, *args):
        command = " ".join(args)
        self.calls.append(command)
        if self.fail_on and command.startswith(self.fail_on):
            raise PruneError(f"az {command} failed")
        if command.startswith("acr show "):
            return json.dumps({"loginServer": SERVER})
        if command.startswith("acr repository list "):
            return json.dumps(["cvf-api", "someone-elses"])
        if command.startswith("containerapp list "):
            return json.dumps(self.apps)
        if command.startswith("containerapp job list "):
            return json.dumps(self.jobs)
        if command.startswith("containerapp revision list "):
            return json.dumps([self._resource("cvf-dev-api--1", "v6")])
        stamp = lambda i: f"2026-11-{28 - i:02d}T10:00:00.1234567Z"  # noqa: E731
        if command.startswith("acr manifest list-metadata "):
            return json.dumps(
                [
                    {"digest": f"sha256:{i}", "tags": [f"v{i}"], "createdTime": stamp(i), "lastUpdateTime": stamp(i),
                     "mediaType": "application/vnd.oci.image.manifest.v1+json", "imageSize": 1}
                    for i in range(8)
                ]
            )
        if command.startswith("acr repository show-tags "):
            return json.dumps([{"name": f"v{i}", "digest": f"sha256:{i}", "lastUpdateTime": stamp(i)} for i in range(8)])
        if command.startswith("acr repository delete "):
            self.deleted.append(args[args.index("--image") + 1])
            return ""
        raise AssertionError(f"unexpected az call: {command}")


ARGS = ["--environment", "dev", "--registry", "cvfdevabc", "--resource-group", "cvf-dev"]


def test_a_dry_run_deletes_nothing(capsys):
    az = FakeAz()
    assert prune_registry.main(ARGS, az=az) == 0
    assert az.deleted == []
    assert "would delete 1" in capsys.readouterr().out


def test_delete_removes_only_what_nothing_uses():
    az = FakeAz()
    assert prune_registry.main([*ARGS, "--delete"], az=az) == 0
    # v0-v4 are the newest, v6 is an active revision's, v7 a job's.
    assert az.deleted == ["cvf-api@sha256:5"]


def test_repositories_it_does_not_know_are_never_read_or_deleted():
    az = FakeAz()
    prune_registry.main([*ARGS, "--delete"], az=az)
    assert not any("someone-elses" in call for call in az.calls)


@pytest.mark.parametrize(
    "failing",
    ["acr show ", "acr repository list ", "containerapp list ", "containerapp job list ", "containerapp revision list ",
     "acr manifest list-metadata ", "acr repository show-tags "],
)
def test_when_anything_cannot_be_read_nothing_is_deleted(failing):
    az = FakeAz(fail_on=failing)
    assert prune_registry.main([*ARGS, "--delete"], az=az) == 1
    assert az.deleted == []


@pytest.mark.parametrize(
    "broken",
    [
        {"apps": [], "jobs": []},
        {"jobs": [{"name": "odd", "properties": {"template": {"containers": []}}}]},
        {"jobs": [{"name": "odd", "properties": {"template": {"containers": [{"image": None}]}}}]},
        {"jobs": [{"name": "odd", "properties": {}}]},
    ],
)
def test_when_the_images_in_use_are_unclear_nothing_is_deleted(broken):
    az = FakeAz(**broken)
    assert prune_registry.main([*ARGS, "--delete"], az=az) == 1
    assert az.deleted == []


def test_an_index_that_cannot_be_read_deletes_nothing():
    class WithIndex(FakeAz):
        def __call__(self, *args):
            if args[:3] == ("acr", "manifest", "show"):
                raise PruneError("cannot read")
            output = super().__call__(*args)
            if args[:3] == ("acr", "manifest", "list-metadata"):
                items = json.loads(output)
                items[5]["mediaType"] = "application/vnd.oci.image.index.v1+json"
                return json.dumps(items)
            return output

    az = WithIndex()
    assert prune_registry.main([*ARGS, "--delete"], az=az) == 1
    assert az.deleted == []


@pytest.mark.parametrize(
    "environment, registry",
    [("prod", "cvfprodabc"), ("prod", "cvfdevabc"), ("dev", "cvfprodabc")],
)
def test_it_refuses_anything_but_dev_before_calling_azure(environment, registry):
    az = FakeAz()
    args = ["--environment", environment, "--registry", registry, "--resource-group", "g", "--delete"]
    assert prune_registry.main(args, az=az) == 2
    assert az.calls == []


def test_the_dev_repositories_keep_what_was_agreed():
    assert prune_registry.KEEP == {"cvf-api": 5, "cvf-worker-media": 5, "cvf-worker-tracking": 1, "cvf-worker-training": 1}
