"""The bundle builder's pure steps (design 10): deterministic layers, the code layer's encryption, the signed manifest and a whole assembly."""

from __future__ import annotations

import base64
import gzip
import io
import json
import os
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.bundle import assemble as assembler  # noqa: E402
from scripts.bundle import generate_signing_key  # noqa: E402
from scripts.bundle.archive import LayerError, build_layer_archive, read_layer, sha256_file  # noqa: E402
from scripts.bundle.crypto import CodeLayerError, decrypt_code_layer, encrypt_code_layer, key_from_text, key_to_text, new_key  # noqa: E402
from scripts.bundle.cuda_drivers import min_driver  # noqa: E402
from scripts.bundle.manifest import (  # noqa: E402
    Layer,
    ManifestError,
    build_manifest,
    generate_key_pair,
    manifest_sha256,
    sign_manifest,
    verify_manifest,
)

MTIME = 1_790_000_000


def _folder(root: Path, files: dict[str, bytes]) -> Path:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return root


# -- layers ------------------------------------------------------------------------------------------------------------------------


def test_the_same_folder_always_gives_the_same_bytes_and_digest(tmp_path):
    source = _folder(tmp_path / "src", {"a.txt": b"one", "sub/b.bin": b"\x00\x01", "sub/deeper/c.txt": b"three"})
    first = build_layer_archive(source, tmp_path / "1.tar.gz", mtime=MTIME)
    second = build_layer_archive(source, tmp_path / "2.tar.gz", mtime=MTIME)
    assert first == second and (tmp_path / "1.tar.gz").read_bytes() == (tmp_path / "2.tar.gz").read_bytes()
    assert first[0] == sha256_file(tmp_path / "1.tar.gz") and first[1] == (tmp_path / "1.tar.gz").stat().st_size
    _folder(source, {"a.txt": b"changed"})
    assert build_layer_archive(source, tmp_path / "3.tar.gz", mtime=MTIME)[0] != first[0]


def test_an_archive_carries_no_time_owner_or_unsorted_names(tmp_path):
    source = _folder(tmp_path / "src", {"z.txt": b"z", "a.txt": b"a", "m/n.txt": b"n"})
    archive = tmp_path / "l.tar.gz"
    build_layer_archive(source, archive, mtime=MTIME)
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
    assert [m.name for m in members] == sorted(m.name for m in members)
    assert all(m.mtime == MTIME and m.uid == 0 and m.gid == 0 and m.uname == "" for m in members)
    header = archive.read_bytes()[:10]
    assert header[:2] == b"\x1f\x8b" and header[4:8] == b"\x00\x00\x00\x00"  # gzip header time is zero


def test_a_layer_unpacks_to_what_was_archived_and_nothing_outside_its_folder(tmp_path):
    source = _folder(tmp_path / "src", {"python/python.exe": b"exe", "python/Lib/x.py": b"x = 1"})
    archive = tmp_path / "l.tar.gz"
    build_layer_archive(source, archive, mtime=MTIME)
    names = read_layer(archive, tmp_path / "out")
    assert "python/python.exe" in names and (tmp_path / "out" / "python" / "Lib" / "x.py").read_bytes() == b"x = 1"


def test_a_symbolic_link_cannot_become_part_of_a_layer(tmp_path):
    source = _folder(tmp_path / "src", {"real.txt": b"r"})
    try:
        os.symlink(source / "real.txt", source / "link.txt")
    except (OSError, NotImplementedError):
        pytest.skip("this account cannot create symbolic links")
    with pytest.raises(LayerError, match="symbolic link"):
        build_layer_archive(source, tmp_path / "l.tar.gz", mtime=MTIME)
    assert not (tmp_path / "l.tar.gz").exists()  # refused before anything was written


def _evil_archive(path: Path, members: list[tarfile.TarInfo], payloads: dict[str, bytes] | None = None) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for member in members:
            data = (payloads or {}).get(member.name, b"")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    path.write_bytes(gzip.compress(buffer.getvalue(), mtime=0))


def test_reading_refuses_names_that_leave_the_folder_and_links(tmp_path):
    escape = tmp_path / "escape.tar.gz"
    _evil_archive(escape, [tarfile.TarInfo("../outside.txt")], {"../outside.txt": b"x"})
    with pytest.raises(LayerError, match="leaves the layer folder"):
        read_layer(escape, tmp_path / "out")
    assert not (tmp_path / "outside.txt").exists()

    link = tarfile.TarInfo("link")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    linked = tmp_path / "link.tar.gz"
    _evil_archive(linked, [link])
    with pytest.raises(LayerError, match="not a file or folder"):
        read_layer(linked, tmp_path / "out2")


# -- the code layer's encryption -------------------------------------------------------------------------------------------------


def test_the_code_layer_round_trips_and_is_bound_to_its_role_version_and_platform(tmp_path):
    plain = tmp_path / "code.tar.gz"
    plain.write_bytes(b"compiled code " * 1000)
    key = new_key()
    out = tmp_path / "code.fcl"
    encrypt_code_layer(plain, out, key, "tracking", "1.0.0", "win-x64")
    data = out.read_bytes()
    assert data[:4] == b"FCL1" and b"compiled code" not in data
    assert decrypt_code_layer(out, key, "tracking", "1.0.0", "win-x64") == plain.read_bytes()
    for role, version, platform in (("training", "1.0.0", "win-x64"), ("tracking", "1.0.1", "win-x64"), ("tracking", "1.0.0", "linux-x64")):
        with pytest.raises(CodeLayerError):
            decrypt_code_layer(out, key, role, version, platform)
    with pytest.raises(CodeLayerError):
        decrypt_code_layer(out, new_key(), "tracking", "1.0.0", "win-x64")


def test_a_changed_or_truncated_code_layer_does_not_decrypt(tmp_path):
    plain = tmp_path / "p"
    plain.write_bytes(b"x" * 500)
    key, out = new_key(), tmp_path / "c.fcl"
    encrypt_code_layer(plain, out, key, "r", "1.0", "win-x64")
    good = out.read_bytes()
    flipped = bytearray(good)
    flipped[-1] ^= 1
    out.write_bytes(bytes(flipped))
    with pytest.raises(CodeLayerError):
        decrypt_code_layer(out, key, "r", "1.0", "win-x64")
    out.write_bytes(good[:20])
    with pytest.raises(CodeLayerError):
        decrypt_code_layer(out, key, "r", "1.0", "win-x64")
    out.write_bytes(b"XXXX" + good[4:])
    with pytest.raises(CodeLayerError, match="not a code layer"):
        decrypt_code_layer(out, key, "r", "1.0", "win-x64")


def test_a_key_is_32_bytes_text_round_trips_and_a_huge_layer_is_refused(tmp_path, monkeypatch):
    key = new_key()
    assert len(key) == 32 and key_from_text(key_to_text(key)) == key
    with pytest.raises(CodeLayerError):
        key_from_text(base64.b64encode(b"short").decode())
    with pytest.raises(CodeLayerError):
        encrypt_code_layer(tmp_path / "x", tmp_path / "y", b"short", "r", "1.0", "win-x64")
    big = tmp_path / "big"
    big.write_bytes(b"0" * 100)
    monkeypatch.setattr("scripts.bundle.crypto.MAX_CODE_LAYER_BYTES", 50)
    with pytest.raises(CodeLayerError, match="256 MiB"):
        encrypt_code_layer(big, tmp_path / "o", key, "r", "1.0", "win-x64")


# -- the manifest ---------------------------------------------------------------------------------------------------------------------


def _layers() -> list[Layer]:
    return [Layer("base", "base", "1" * 64, 3_000_000_000), Layer("tracking", "role", "2" * 64, 400_000_000), Layer("code", "code", "3" * 64, 20_000_000)]


def _manifest(**over) -> bytes:
    args = dict(
        role="tracking", version="1.0.0", platform="win-x64", entry_module="tracking_worker.main", layers=_layers(), cuda_version="12.8",
        compute_capabilities=["8.6", "7.0", "12.0"], min_connector_version="0.1.0", kinds=["tracking.run", "reanchor.run"],
    )
    args.update(over)
    return build_manifest(**args)


def test_the_manifest_has_the_shape_the_connector_reads():
    document = json.loads(_manifest())
    assert set(document) == {"role", "version", "platform", "entryModule", "layers", "cudaVersion", "minDriver", "computeCapabilities", "minConnectorVersion", "kinds"}
    assert document["minDriver"] == "570.65" and document["computeCapabilities"] == ["7.0", "8.6", "12.0"]  # numeric order, not text order
    assert document["layers"][0] == {"name": "base", "kind": "base", "sha256": "1" * 64, "sizeBytes": 3_000_000_000}
    assert _manifest() == _manifest()  # the same inputs, the same bytes


def test_a_signature_verifies_only_for_the_signed_bytes_and_the_signing_key():
    private, public = generate_key_pair()
    manifest = _manifest()
    signature = sign_manifest(manifest, private)
    assert verify_manifest(manifest, signature, public)
    assert not verify_manifest(manifest + b" ", signature, public)
    assert not verify_manifest(manifest, signature, generate_key_pair()[1])
    assert not verify_manifest(manifest, b"\x30\x00", public)


def test_a_key_that_is_not_ecdsa_p256_cannot_sign():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    other = ec.generate_private_key(ec.SECP384R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    )
    with pytest.raises(ManifestError, match="P-256"):
        sign_manifest(_manifest(), other)


@pytest.mark.parametrize("change, message", [
    ({"role": "../x"}, "role"),
    ({"version": "one"}, "version"),
    ({"platform": "mac-arm"}, "platform"),
    ({"entry_module": "a/b"}, "entryModule"),
    ({"layers": []}, "layers"),
    ({"layers": _layers()[:2]}, "exactly one code layer"),
    ({"layers": _layers() + [Layer("code2", "code", "4" * 64, 1)]}, "exactly one code layer"),
    ({"layers": _layers() + [Layer("BASE", "role", "4" * 64, 1)]}, "repeated"),
    ({"layers": _layers() + [Layer("x/y", "role", "4" * 64, 1)]}, "unsafe"),
    ({"layers": _layers() + [Layer("x", "role", "NOT-A-DIGEST", 1)]}, "malformed"),
    ({"layers": _layers() + [Layer("x", "role", "4" * 64, 0)]}, "malformed"),
    ({"kinds": []}, "empty"),
])
def test_a_manifest_the_connector_would_refuse_is_not_built(change, message):
    with pytest.raises(ManifestError, match=message):
        _manifest(**change)


def test_a_cuda_version_without_a_recorded_driver_stops_the_build_instead_of_guessing():
    assert min_driver("12.8", "linux-x64") == "570.26"
    with pytest.raises(KeyError, match="no minimum driver"):
        min_driver("13.7", "win-x64")
    with pytest.raises(KeyError):
        _manifest(cuda_version="13.7")


# -- a whole assembly -----------------------------------------------------------------------------------------------------------------


def _config(tmp_path: Path) -> assembler.BundleConfig:
    path = tmp_path / "bundle.yaml"
    path.write_text(
        "role: tracking\nentryModule: tracking_worker.main\npython: '3.12'\nlockFile: requirements_worker.txt\n"
        "torch: { version: '2.13.0', vision: '0.28.0', cuda: '12.8' }\ncodePackages: [tracking_worker, cvf_core]\n"
        "extraFiles: [ { from: ckpt.pt, to: data/checkpoints/ } ]\n", encoding="utf-8",
    )
    return assembler.load_config(path)


def _build(tmp_path: Path, out: Path, platform: str, private: bytes, code_key: bytes | None = None, version: str = "1.0.0") -> dict:
    base = _folder(tmp_path / f"base-{platform}", {"python/python.exe": b"python", "python/Lib/torch.py": b"torch"})
    role = _folder(tmp_path / f"role-{platform}", {"site-packages/sam2.py": b"sam2", "data/checkpoints/ckpt.pt": b"weights"})
    code = _folder(tmp_path / f"code-{platform}", {"tracking_worker/main.pyd": b"compiled"})
    return assembler.assemble(
        _config(tmp_path), version=version, platform=platform, base_dir=base, role_dir=role, code_dir=code, out=out,
        compute_capabilities=["7.0", "8.6"], kinds=["tracking.run", "compute.selftest"], mtime=MTIME, signing_key_pem=private, code_key=code_key,
    )


def test_an_assembly_is_laid_out_as_the_container_and_everything_in_it_verifies(tmp_path):
    private, public = generate_key_pair()
    out = tmp_path / "out"
    release = _build(tmp_path, out, "win-x64", private)
    base = out / "tracking" / "1.0.0" / "win-x64"
    manifest = (base / "manifest.json").read_bytes()
    assert release["manifestSha256"] == manifest_sha256(manifest)
    assert verify_manifest(manifest, (base / "manifest.sig").read_bytes(), public)

    document = json.loads(manifest)
    for layer in document["layers"]:  # every layer is stored by its digest and is what the manifest says
        stored = out / "layers" / layer["sha256"]
        assert stored.exists() and sha256_file(stored) == layer["sha256"] and stored.stat().st_size == layer["sizeBytes"]
    assert [layer["kind"] for layer in document["layers"]] == ["base", "role", "code"]

    key = key_from_text((out / "tracking" / "1.0.0" / "code.key").read_text(encoding="ascii"))
    code = next(layer for layer in document["layers"] if layer["kind"] == "code")
    decrypted = decrypt_code_layer(out / "layers" / code["sha256"], key, "tracking", "1.0.0", "win-x64")
    (tmp_path / "code.tar.gz").write_bytes(decrypted)
    assert "tracking_worker/main.pyd" in read_layer(tmp_path / "code.tar.gz", tmp_path / "unpacked")


def test_the_second_platform_shares_the_key_and_a_same_layer_is_stored_once(tmp_path):
    private, _ = generate_key_pair()
    out = tmp_path / "out"
    _build(tmp_path, out, "win-x64", private)
    key = key_from_text((out / "tracking" / "1.0.0" / "code.key").read_text(encoding="ascii"))
    before = {p.name for p in (out / "layers").iterdir()}
    _build(tmp_path, out, "linux-x64", private, code_key=key)
    after = {p.name for p in (out / "layers").iterdir()}
    # The base and role folders have the same content on both platforms here, so only the encrypted code layer is new.
    assert len(after - before) == 1
    assert key_from_text((out / "tracking" / "1.0.0" / "code.key").read_text(encoding="ascii")) == key  # one key per version


def test_the_bundles_yaml_entry_names_the_version_the_digest_and_the_platforms(tmp_path):
    private, _ = generate_key_pair()
    release = _build(tmp_path, tmp_path / "out", "win-x64", private)
    assert assembler.bundles_yaml_entry(release, ["win-x64", "linux-x64"]) == {
        "tracking": {"version": "1.0.0", "manifestSha256": release["manifestSha256"], "platforms": ["linux-x64", "win-x64"]},
    }


@pytest.mark.parametrize("text, message", [
    ("role: tracking\n", "is missing"),
    ("- not a mapping\n", "mapping"),
    ("role: t\nentryModule: m\npython: '3.12'\nlockFile: l\ntorch: { version: '2.13', vision: '0.28.0', cuda: '12.8' }\ncodePackages: [a]\nextra: 1\n", "unknown keys"),
    ("role: t\nentryModule: m\npython: '3.12'\nlockFile: l\ntorch: { version: '>=2', vision: '0.28.0', cuda: '12.8' }\ncodePackages: [a]\n", "exact version"),
    ("role: t\nentryModule: m\npython: '3.12'\nlockFile: l\ntorch: { version: '2.13.0', vision: '0.28.0' }\ncodePackages: [a]\n", "needs version"),
    ("role: t\nentryModule: m\npython: '3.12'\nlockFile: l\ntorch: { version: '2.13.0', vision: '0.28.0', cuda: '12.8' }\ncodePackages: []\n", "codePackages"),
    ("role: t\nentryModule: m\npython: '3.12'\nlockFile: l\ntorch: { version: '2.13.0', vision: '0.28.0', cuda: '12.8' }\ncodePackages: [a]\nextraFiles: [ { from: x, to: ../escape } ]\n", "inside the role layer"),
])
def test_a_bundle_yaml_with_a_mistake_fails_before_anything_is_built(tmp_path, text, message):
    path = tmp_path / "bundle.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ManifestError, match=message):
        assembler.load_config(path)


def test_the_command_line_needs_the_signing_key_in_the_environment_and_never_in_a_file(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("BUNDLE_SIGNING_KEY", raising=False)
    _config(tmp_path)
    code = assembler.main([
        "--config", str(tmp_path / "bundle.yaml"), "--version", "1.0.0", "--platform", "win-x64", "--base-dir", str(tmp_path), "--role-dir", str(tmp_path),
        "--code-dir", str(tmp_path), "--out", str(tmp_path / "o"), "--capabilities", "7.0", "--kinds", "tracking.run", "--mtime", str(MTIME),
    ])
    assert code == 2 and "BUNDLE_SIGNING_KEY is not set" in capsys.readouterr().err


# -- the owner's key ceremony -------------------------------------------------------------------------------------------------------


def test_the_key_ceremony_writes_a_private_key_once_and_prints_only_the_public_one(tmp_path, capsys):
    target = tmp_path / "keys" / "bundle-signing-key.pem"
    assert generate_signing_key.main(["--private-key-out", str(target)]) == 0
    printed = capsys.readouterr().out
    private_text = target.read_text(encoding="ascii")
    assert "BEGIN PRIVATE KEY" in private_text and "BEGIN PRIVATE KEY" not in printed and private_text.splitlines()[1] not in printed
    public = base64.b64decode(printed.strip().splitlines()[-1])
    manifest = _manifest()
    assert verify_manifest(manifest, sign_manifest(manifest, private_text.encode("ascii")), public)
    if os.name != "nt":
        assert oct(target.stat().st_mode & 0o777) == "0o600"
    assert generate_signing_key.main(["--private-key-out", str(target)]) == 2  # never overwritten
    assert target.read_text(encoding="ascii") == private_text


def test_a_code_key_is_derived_per_role_and_version_so_both_platforms_agree():
    from scripts.bundle.crypto import derive_code_key

    master = b"m" * 32
    key = derive_code_key(master, "tracking", "1.0.0")
    assert len(key) == 32 and key == derive_code_key(master, "tracking", "1.0.0")
    assert key != derive_code_key(master, "training", "1.0.0") and key != derive_code_key(master, "tracking", "1.0.1")
    assert key != derive_code_key(b"n" * 32, "tracking", "1.0.0")
    with pytest.raises(CodeLayerError):
        derive_code_key(b"short", "tracking", "1.0.0")


def test_the_command_line_derives_the_same_key_for_the_two_platforms(tmp_path, monkeypatch):
    private, _ = generate_key_pair()
    monkeypatch.setenv("BUNDLE_SIGNING_KEY", private.decode("ascii"))
    monkeypatch.setenv("BUNDLE_CODE_KEY_MASTER", base64.b64encode(b"k" * 32).decode())
    _config(tmp_path)
    keys = []
    for platform in ("win-x64", "linux-x64"):
        base = _folder(tmp_path / f"b-{platform}", {"python/python": b"p"})
        role = _folder(tmp_path / f"r-{platform}", {"site-packages/x.py": b"x"})
        code = _folder(tmp_path / f"c-{platform}", {"tracking_worker/main.pyd": b"c"})
        out = tmp_path / f"out-{platform}"
        assert assembler.main([
            "--config", str(tmp_path / "bundle.yaml"), "--version", "1.0.0", "--platform", platform, "--base-dir", str(base), "--role-dir", str(role),
            "--code-dir", str(code), "--out", str(out), "--capabilities", "7.0,8.6", "--kinds", "tracking.run", "--mtime", str(MTIME),
        ]) == 0
        keys.append((out / "tracking" / "1.0.0" / "code.key").read_text(encoding="ascii"))
    assert keys[0] == keys[1]
