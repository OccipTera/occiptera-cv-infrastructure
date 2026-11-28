"""Uploading a built bundle to a deployed environment: checks before anything is sent, the order, and the no-overwrite rules."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.bundle.archive import build_layer_archive
from scripts.bundle.manifest import (
    Layer,
    build_manifest,
    generate_key_pair,
    sign_manifest,
)
from scripts.bundle.publish_hosted import PublishError, publish


class FakeBlob:
    def __init__(self, store: dict[str, bytes], log: list[str], name: str) -> None:
        self._store, self._log, self._name = store, log, name

    def exists(self) -> bool:
        return self._name in self._store

    def upload_blob(self, handle, overwrite: bool = False, max_concurrency: int = 1) -> None:
        assert overwrite is False, "nothing already stored may be overwritten"
        self._store[self._name] = handle.read()
        self._log.append(self._name)


class FakeContainer:
    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}
        self.uploads: list[str] = []

    def get_blob_client(self, name: str) -> FakeBlob:
        return FakeBlob(self.store, self.uploads, name)


@pytest.fixture()
def built(tmp_path: Path):
    """A tiny but real signed bundle laid out as build_local writes it."""
    private, public = generate_key_pair()
    out = tmp_path / "bundle"
    layers = []
    for index, kind in enumerate(("base", "role", "code")):
        source = tmp_path / f"src{index}"
        source.mkdir()
        (source / "f.txt").write_text(kind * 20, encoding="utf-8")
        archive = tmp_path / f"{kind}.tar.gz"
        digest, size = build_layer_archive(source, archive, mtime=1_700_000_000)
        (out / "layers").mkdir(parents=True, exist_ok=True)
        (out / "layers" / digest).write_bytes(archive.read_bytes())
        layers.append(Layer(kind if kind != "role" else "tracking", kind, digest, size))
    manifest = build_manifest(role="tracking", version="1.0.0", platform="win-x64", entry_module="tracking_worker.main", layers=layers,
                              cuda_version="13.0", compute_capabilities=["8.6"], min_connector_version="0.1.0", kinds=["tracking.run"])
    base = out / "tracking" / "1.0.0"
    (base / "win-x64").mkdir(parents=True)
    (base / "win-x64" / "manifest.json").write_bytes(manifest)
    (base / "win-x64" / "manifest.sig").write_bytes(sign_manifest(manifest, private))
    (base / "code.key").write_text("a2V5", encoding="ascii")
    return out, public


def test_layers_go_first_and_the_manifest_last(built):
    out, public = built
    container = FakeContainer()

    entry = publish(container, out, "tracking", "1.0.0", "win-x64", public, log=lambda *_: None)

    assert container.uploads[-1] == "tracking/1.0.0/win-x64/manifest.json"
    assert container.uploads[-2] == "tracking/1.0.0/win-x64/manifest.sig"
    assert all(name.startswith("layers/") for name in container.uploads[:3])
    assert entry["role"] == "tracking" and len(entry["manifestSha256"]) == 64


def test_a_bundle_signed_with_another_key_is_never_uploaded(built):
    out, _ = built
    _, other_public = generate_key_pair()
    container = FakeContainer()

    with pytest.raises(PublishError, match="signature"):
        publish(container, out, "tracking", "1.0.0", "win-x64", other_public, log=lambda *_: None)

    assert container.uploads == []


def test_a_damaged_layer_is_never_uploaded(built):
    out, public = built
    layer = next((out / "layers").iterdir())
    layer.write_bytes(layer.read_bytes() + b"x")

    with pytest.raises(PublishError, match="digest"):
        publish(FakeContainer(), out, "tracking", "1.0.0", "win-x64", public, log=lambda *_: None)


def test_a_published_version_is_not_made_again(built):
    out, public = built
    container = FakeContainer()
    publish(container, out, "tracking", "1.0.0", "win-x64", public, log=lambda *_: None)

    with pytest.raises(PublishError, match="already published"):
        publish(container, out, "tracking", "1.0.0", "win-x64", public, log=lambda *_: None)
