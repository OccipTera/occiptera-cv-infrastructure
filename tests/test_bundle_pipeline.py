"""The guards, the split build and the pin edit of the bundle pipeline (task #319): the parts that decide what gets signed, uploaded and pinned."""

from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path

import pytest

from scripts.bundle import assemble as assembler
from scripts.bundle import pin_bundle, staged, trusted_keys, validate_inputs
from scripts.bundle.archive import sha256_file
from scripts.bundle.manifest import generate_key_pair
from scripts.bundle.publish_hosted import PublishError, check_bundle

MTIME = 1_790_000_000
GOOD = {"role": "tracking", "version": "0.2.0", "core_ref": "v0.9.0", "role_ref": "bundle-v0.2.0", "publish": True, "github_ref": "refs/heads/development"}


def _problems(**changes) -> list[str]:
    return validate_inputs.validate_syntax(**{**GOOD, **changes})


# --- validate_inputs: syntax ---

def test_well_formed_inputs_pass():
    assert _problems() == []
    assert _problems(publish=False, role_ref="feature/x-1", github_ref="refs/heads/other") == []


@pytest.mark.parametrize("changes", [
    {"role": "api"}, {"role": "tracking; id"}, {"role": ""},
    {"version": "0.1.0$(calc)"}, {"version": "0.1"}, {"version": "0.1.0\n1"}, {"version": "v0.1.0"}, {"version": "0.1.0 "},
    {"core_ref": "v0.9"}, {"core_ref": "development"}, {"core_ref": "v0.9.0$(x)"}, {"core_ref": ""},
    {"role_ref": "development"}, {"role_ref": "bundle-v0.2.0$(calc)"}, {"role_ref": "bundle-v0.3.0"}, {"role_ref": "bundle-v0.2.0\nx"},
    {"github_ref": "refs/heads/feature"}, {"github_ref": "refs/tags/v1"},
])
def test_hostile_or_inconsistent_inputs_are_refused(changes):
    assert _problems(**changes)


@pytest.mark.parametrize("branch", ["../x", "a..b", "-rf", "a b", "a;b", "a$(b)", "x/", "x.lock", "a//b", "a@{1}", "/abs", "x" * 120])
def test_a_branch_ref_is_safe_or_refused_for_a_build_only_run(branch):
    assert _problems(publish=False, role_ref=branch, github_ref="refs/heads/development")


def test_a_branch_ref_is_refused_when_publishing():
    assert _problems(role_ref="development")


# --- validate_inputs: the repository ---

def _git(directory: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(directory), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True, text=True).stdout.strip()


def _worker(tmp_path: Path, *, role="tracking", core="v0.9.0") -> tuple[Path, str]:
    """A worker clone-like repository whose refs/remotes/origin/development holds the commit, as after the pipeline's checkout."""
    repo = tmp_path / "role"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "bundle.yaml").write_text(f"role: {role}\nentryModule: x.main\n", encoding="utf-8")
    (repo / "requirements_core.txt").write_text(f"# core\nocciptera-cv-core @ git+https://github.com/OccipTera/occiptera-cv-core.git@{core}\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "one")
    sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/development", sha)
    return repo, sha


def _verify(repo: Path, **changes) -> str:
    args = {"role": "tracking", "version": "0.2.0", "core_ref": "v0.9.0", "role_ref": "bundle-v0.2.0", "publish": True, **changes}
    return validate_inputs.verify_checkout(repo, **args)


def test_a_tag_on_development_with_the_right_version_and_core_resolves_to_its_commit(tmp_path):
    repo, sha = _worker(tmp_path)
    _git(repo, "tag", "bundle-v0.2.0")
    assert _verify(repo) == sha


def test_a_tag_that_is_not_on_development_is_refused(tmp_path):
    repo, _ = _worker(tmp_path)
    _git(repo, "checkout", "-q", "-b", "side")
    (repo / "x.txt").write_text("x", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "side")
    _git(repo, "tag", "bundle-v0.2.0")
    with pytest.raises(validate_inputs.InputError, match="not on the worker"):
        _verify(repo)


def test_a_missing_tag_the_wrong_role_or_the_wrong_core_is_refused(tmp_path):
    repo, _ = _worker(tmp_path)
    with pytest.raises(validate_inputs.InputError, match="not a tag or branch"):
        _verify(repo)
    _git(repo, "tag", "bundle-v0.2.0")
    with pytest.raises(validate_inputs.InputError, match="role training"):
        _verify(repo, role="training")
    with pytest.raises(validate_inputs.InputError, match="requirements_core"):
        _verify(repo, core_ref="v0.9.1")


def test_a_branch_build_without_publishing_needs_no_tag_but_still_the_right_role(tmp_path):
    repo, sha = _worker(tmp_path)
    assert _verify(repo, publish=False, role_ref="development", core_ref="v0.1.0") == sha
    with pytest.raises(validate_inputs.InputError):
        _verify(repo, publish=False, role_ref="development", role="training")


def test_publishing_a_branch_is_refused_here_too(tmp_path):
    repo, _ = _worker(tmp_path)
    with pytest.raises(validate_inputs.InputError, match="bundle tag"):
        _verify(repo, role_ref="development")


def test_the_cli_refuses_a_hostile_version_and_prints_one_line(monkeypatch, capsys):
    monkeypatch.setenv("BUNDLE_ROLE", "tracking")
    monkeypatch.setenv("BUNDLE_VERSION", "0.1.0$(calc)\n::add-mask::x")
    monkeypatch.setenv("BUNDLE_CORE_REF", "v0.9.0")
    monkeypatch.setenv("BUNDLE_ROLE_REF", "bundle-v0.1.0")
    monkeypatch.setenv("BUNDLE_PUBLISH", "true")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/development")
    assert validate_inputs.main(["syntax"]) == 1
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and out.startswith("::error::")


# --- trusted keys ---

def _trust(tmp_path: Path, public: bytes) -> Path:
    path = tmp_path / "trusted.json"
    path.write_text(json.dumps({"keys": [{"id": "k1", "spki": base64.b64encode(public).decode(), "sha256": trusted_keys.fingerprint(public)}]}), encoding="utf-8")
    return path


def _sibling_file(repo: str, candidates: tuple[str, ...]) -> Path | None:
    """The file in the sibling repository under its new or its old path. None when the repository is not beside this one;
    a failure when it is but holds the file under neither path, so a rename cannot turn the check into a silent skip."""
    root = Path(__file__).resolve().parents[2] / repo
    if not root.is_dir():
        return None
    for candidate in candidates:
        if (root / candidate).is_file():
            return root / candidate
    pytest.fail(f"{repo} is beside this repository but has none of: {', '.join(candidates)}")


def test_the_committed_trusted_keys_file_is_valid_and_is_the_connectors_key():
    keys = trusted_keys.load()
    assert keys and all(len(base64.b64decode(k["spki"])) == 91 for k in keys)
    connector = _sibling_file("occiptera-cv-connector", ("src/OccipLab.Connector.Cli/Host/trusted-keys.json", "src/FoundryConnector.Cli/Host/trusted-keys.json"))
    if connector is not None:  # in the workspace; the repository alone does not have it
        assert {k["spki"] for k in keys} == set(json.loads(connector.read_text(encoding="utf-8"))["keys"])


@pytest.mark.parametrize("content", ['{"keys": []}', "{}", "not json", '{"keys":[{"id":"x","spki":"TODO","sha256":"0"}]}'])
def test_an_empty_or_placeholder_list_fails_closed(tmp_path, content):
    path = tmp_path / "t.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(trusted_keys.TrustedKeyError):
        trusted_keys.load(path)


def test_a_fingerprint_that_does_not_match_the_key_is_refused(tmp_path):
    _, public = generate_key_pair()
    path = tmp_path / "t.json"
    path.write_text(json.dumps({"keys": [{"id": "k", "spki": base64.b64encode(public).decode(), "sha256": "0" * 64}]}), encoding="utf-8")
    with pytest.raises(trusted_keys.TrustedKeyError, match="does not match"):
        trusted_keys.load(path)


# --- the split build: stage (no key), sign (keys, only bytes), place (no key) ---

def _folder(root: Path, files: dict[str, bytes]) -> Path:
    for name, data in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return root


def _config(tmp_path: Path) -> tuple[Path, assembler.BundleConfig]:
    path = tmp_path / "bundle.yaml"
    path.write_text("role: tracking\nentryModule: tracking_worker.main\npython: '3.12'\nlockFile: l.txt\ntorch: { version: '2.13.0', vision: '0.28.0', cuda: '12.8' }\n"
                    "codePackages: [tracking_worker, cvf_core]\n", encoding="utf-8")
    return path, assembler.load_config(path)


def _stage(tmp_path: Path) -> Path:
    path, config = _config(tmp_path)
    return staged.write_unsigned(
        tmp_path / "unsigned", config_path=path, config=config,
        base_dir=_folder(tmp_path / "b", {"python/python.exe": b"py"}), role_dir=_folder(tmp_path / "r", {"site-packages/a.py": b"a"}),
        code_dir=_folder(tmp_path / "c", {"tracking_worker/main.pyd": b"compiled"}), version="0.2.0", platform="win-x64",
        capabilities="7.0,8.6", kinds="tracking.run,compute.selftest", mtime=MTIME,
    )


def test_the_staged_folder_holds_no_key_and_no_manifest(tmp_path):
    folder = _stage(tmp_path)
    assert sorted(p.name for p in folder.iterdir()) == ["base.tar.gz", "bundle.yaml", "code.tar.gz", "facts.json", "role.tar.gz"]
    assert not list(folder.rglob("code.key")) and not list(folder.rglob("manifest*")) and not list(folder.rglob("*.pem"))


def test_signing_the_staged_folder_gives_the_same_manifest_as_the_one_shot_assembly(tmp_path):
    private, public = generate_key_pair()
    master = base64.b64encode(b"m" * 48).decode()
    folder = _stage(tmp_path)
    release = staged.sign(folder, tmp_path / "signed", role="tracking", version="0.2.0", platform="win-x64", signing_key_pem=private, master_b64=master,
                          trusted_file=_trust(tmp_path, public))
    _, config = _config(tmp_path)
    from scripts.bundle.crypto import derive_code_key

    one_shot = assembler.assemble(
        config, version="0.2.0", platform="win-x64", base_dir=tmp_path / "b", role_dir=tmp_path / "r", code_dir=tmp_path / "c", out=tmp_path / "once",
        compute_capabilities=["7.0", "8.6"], kinds=["tracking.run", "compute.selftest"], mtime=MTIME, signing_key_pem=private,
        code_key=derive_code_key(b"m" * 48, "tracking", "0.2.0"),
    )
    # The code layer's encryption uses a random nonce, so compare the parts that must agree: the base and role layers and the layer list shape.
    signed = json.loads((tmp_path / "signed" / "tracking" / "0.2.0" / "win-x64" / "manifest.json").read_bytes())
    once = json.loads((tmp_path / "once" / "tracking" / "0.2.0" / "win-x64" / "manifest.json").read_bytes())
    assert [(l["name"], l["kind"], l["sha256"]) for l in signed["layers"][:2]] == [(l["name"], l["kind"], l["sha256"]) for l in once["layers"][:2]]
    assert signed["kinds"] == once["kinds"] and signed["computeCapabilities"] == once["computeCapabilities"]
    assert release["keyId"] == "k1" and one_shot["role"] == release["role"]


def test_the_signed_output_has_no_plain_base_or_role_layer_and_the_published_layout_verifies(tmp_path):
    private, public = generate_key_pair()
    folder = _stage(tmp_path)
    staged.sign(folder, tmp_path / "signed", role="tracking", version="0.2.0", platform="win-x64", signing_key_pem=private,
                master_b64=base64.b64encode(b"m" * 48).decode(), trusted_file=_trust(tmp_path, public))
    assert len(list((tmp_path / "signed" / "layers").iterdir())) == 1  # only the encrypted code layer
    with pytest.raises(PublishError, match="missing"):  # without the placed layers the upload check refuses
        check_bundle(tmp_path / "signed", "tracking", "0.2.0", "win-x64", public)
    staged.place(folder, tmp_path / "signed", role="tracking", version="0.2.0", platform="win-x64")
    manifest, content = check_bundle(tmp_path / "signed", "tracking", "0.2.0", "win-x64", public)
    assert len(content["layers"]) == 3 and manifest


def test_a_signing_key_that_is_not_trusted_is_refused_before_anything_is_signed(tmp_path):
    private, _ = generate_key_pair()
    _, other_public = generate_key_pair()
    folder = _stage(tmp_path)
    with pytest.raises(trusted_keys.TrustedKeyError, match="not in trusted_keys"):
        staged.sign(folder, tmp_path / "signed", role="tracking", version="0.2.0", platform="win-x64", signing_key_pem=private,
                    master_b64=base64.b64encode(b"m" * 48).decode(), trusted_file=_trust(tmp_path, other_public))
    assert not (tmp_path / "signed").exists()


@pytest.mark.parametrize("change", [{"role": "training"}, {"version": "0.3.0"}, {"platform": "linux-x64"}])
def test_staged_facts_naming_another_bundle_are_refused(tmp_path, change):
    private, public = generate_key_pair()
    folder = _stage(tmp_path)
    args = {"role": "tracking", "version": "0.2.0", "platform": "win-x64", **change}
    with pytest.raises(staged.StagedError):
        staged.sign(folder, tmp_path / "signed", signing_key_pem=private, master_b64=base64.b64encode(b"m" * 48).decode(), trusted_file=_trust(tmp_path, public), **args)


@pytest.mark.parametrize("facts", [{"capabilities": ["8.6; rm"]}, {"kinds": ["x y"]}, {"extra": 1}, {"mtime": "1"}, {"capabilities": []}])
def test_malformed_staged_facts_are_refused(tmp_path, facts):
    folder = _stage(tmp_path)
    data = json.loads((folder / "facts.json").read_text(encoding="utf-8")) | facts
    (folder / "facts.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(staged.StagedError):
        staged.read_facts(folder, role="tracking", version="0.2.0", platform="win-x64")


def test_a_staged_folder_with_a_missing_archive_is_refused(tmp_path):
    folder = _stage(tmp_path)
    (folder / "code.tar.gz").unlink()
    with pytest.raises(staged.StagedError, match="code.tar.gz"):
        staged.read_facts(folder, role="tracking", version="0.2.0", platform="win-x64")


def test_a_substituted_archive_after_signing_fails_the_upload_check(tmp_path):
    private, public = generate_key_pair()
    folder = _stage(tmp_path)
    staged.sign(folder, tmp_path / "signed", role="tracking", version="0.2.0", platform="win-x64", signing_key_pem=private,
                master_b64=base64.b64encode(b"m" * 48).decode(), trusted_file=_trust(tmp_path, public))
    (folder / "role.tar.gz").write_bytes(b"evil")
    staged.place(folder, tmp_path / "signed", role="tracking", version="0.2.0", platform="win-x64")
    with pytest.raises(PublishError, match="missing|digest"):
        check_bundle(tmp_path / "signed", "tracking", "0.2.0", "win-x64", public)
    assert sha256_file(folder / "role.tar.gz")


# --- the pin edit ---

BUNDLES = '''# The bundles the API serves.
bundles:
  tracking:
    version: "0.1.0"   # the first one
    manifestSha256: "c51e7e8ca3a40e54dab6341a521ba007da4ec4fb9267d50d6ab215f75a4684f1"
    platforms: ["win-x64"]
  # training is below
  training:
    version: "0.3.0"
    manifestSha256: "61d0b6729edfdbc724c773d7f0ea1bde6aee0b3bf10780746e339d77dc07c926"
    platforms: ["win-x64"]
'''
DIGEST = "ab" * 32


def test_only_the_named_roles_block_changes_and_comments_stay():
    new = pin_bundle.apply_pin(BUNDLES, role="tracking", version="0.2.0", digest=DIGEST, platform="win-x64")
    old_lines, new_lines = BUNDLES.splitlines(), new.splitlines()
    assert len(old_lines) == len(new_lines)
    changed = [i for i, (a, b) in enumerate(zip(old_lines, new_lines)) if a != b]
    assert changed == [3, 4]
    assert new_lines[3] == '    version: "0.2.0"   # the first one'
    assert new_lines[4] == f'    manifestSha256: "{DIGEST}"'
    assert new.endswith("\n") and "# training is below" in new


def test_training_can_be_pinned_alone():
    new = pin_bundle.apply_pin(BUNDLES, role="training", version="0.4.0", digest=DIGEST, platform="win-x64")
    assert 'version: "0.1.0"' in new and 'version: "0.4.0"' in new and new.count(DIGEST) == 1


@pytest.mark.parametrize("version", ["0.1.0", "0.0.9", "0.1"])
def test_a_version_that_is_not_strictly_newer_is_refused(version):
    with pytest.raises(pin_bundle.PinError):
        pin_bundle.apply_pin(BUNDLES, role="tracking", version=version, digest=DIGEST, platform="win-x64")


def test_versions_compare_as_numbers_not_text():
    pin_bundle.apply_pin(BUNDLES.replace('"0.1.0"', '"0.9.0"'), role="tracking", version="0.10.0", digest=DIGEST, platform="win-x64")


@pytest.mark.parametrize("digest", ["", "AB" * 32, "ab" * 31, "zz" * 32, DIGEST + "\n", DIGEST + '" # x'])
def test_a_bad_digest_is_refused(digest):
    with pytest.raises(pin_bundle.PinError):
        pin_bundle.apply_pin(BUNDLES, role="tracking", version="0.2.0", digest=digest, platform="win-x64")


def test_an_unknown_role_or_platform_is_refused_and_a_new_platform_is_added_not_swapped():
    with pytest.raises(pin_bundle.PinError, match="no block"):
        pin_bundle.apply_pin(BUNDLES, role="segmentation", version="0.2.0", digest=DIGEST, platform="win-x64")
    with pytest.raises(pin_bundle.PinError):
        pin_bundle.apply_pin(BUNDLES, role="tracking", version="0.2.0", digest=DIGEST, platform="mac-arm")
    new = pin_bundle.apply_pin(BUNDLES, role="tracking", version="0.2.0", digest=DIGEST, platform="linux-x64")
    assert 'platforms: ["linux-x64", "win-x64"]' in new.splitlines()[5]


def test_windows_line_endings_are_kept(tmp_path):
    path = tmp_path / "bundles.yaml"
    path.write_bytes(BUNDLES.replace("\n", "\r\n").encode())
    assert pin_bundle.main(["apply", "--file", str(path), "--role", "tracking", "--version", "0.2.0", "--platform", "win-x64", "--digest", DIGEST]) == 0
    data = path.read_bytes()
    assert data.count(b"\r\n") == BUNDLES.count("\n") and b"\n" not in data.replace(b"\r\n", b"")


def test_the_manifest_read_back_must_verify_and_name_this_bundle(tmp_path):
    private, public = generate_key_pair()
    folder = _stage(tmp_path)
    staged.sign(folder, tmp_path / "signed", role="tracking", version="0.2.0", platform="win-x64", signing_key_pem=private,
                master_b64=base64.b64encode(b"m" * 48).decode(), trusted_file=_trust(tmp_path, public))
    published = tmp_path / "signed" / "tracking" / "0.2.0" / "win-x64"
    facts = pin_bundle.verify_pinned_manifest(published, role="tracking", version="0.2.0", platform="win-x64", trusted_file=_trust(tmp_path, public))
    assert facts["digest"] == sha256_file(published / "manifest.json") and facts["keyId"] == "k1"
    with pytest.raises(pin_bundle.PinError, match="another role"):
        pin_bundle.verify_pinned_manifest(published, role="training", version="0.2.0", platform="win-x64", trusted_file=_trust(tmp_path, public))
    _, stranger = generate_key_pair()
    with pytest.raises(pin_bundle.PinError, match="none of the trusted"):
        pin_bundle.verify_pinned_manifest(published, role="tracking", version="0.2.0", platform="win-x64", trusted_file=_trust(tmp_path, stranger))


def test_the_apis_real_bundles_yaml_format_is_editable():
    real = _sibling_file("occiptera-cv-api", ("occiplab_api/compute/bundles.yaml", "foundry_api/compute/bundles.yaml"))
    if real is None:
        pytest.skip("the API repository is not beside this one")
    text = real.read_text(encoding="utf-8")
    for role in ("tracking", "training"):
        new = pin_bundle.apply_pin(text, role=role, version="99.0.0", digest=DIGEST, platform="win-x64")
        assert DIGEST in new and new != text
