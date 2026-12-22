"""Runner environments and hashed installs of a role's bundle.yaml (#237): the refusals, the exact pip arguments and the unchanged old path."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.bundle import assemble as assembler  # noqa: E402
from scripts.bundle import locks  # noqa: E402
from scripts.bundle.manifest import ManifestError  # noqa: E402

HASH = "--hash=sha256:" + "a" * 64
HASHED = f"rfdetr==1.13.2 \\\n    {HASH}\n    # via x\nsupervision==0.30.0 \\\n    {HASH} \\\n    {HASH}\n"
HEAD = "role: training\nentryModule: m.main\npython: '3.12'\nlockFile: bundle.lock.txt\ntorch: { version: '2.13.0', vision: '0.28.0', cuda: '13.0' }\ncodePackages: [m]\n"
ENV = "runnerEnvironments:\n  - {id: rfdetr, lockFile: runners/rfdetr/requirements.lock, to: site-packages/cvf_runners/rfdetr/site}\n"


def _repo(tmp_path: Path, yaml_text: str, lock: str = HASHED) -> Path:
    (tmp_path / "runners" / "rfdetr").mkdir(parents=True, exist_ok=True)
    (tmp_path / "runners" / "rfdetr" / "requirements.lock").write_text(lock, encoding="utf-8")
    (tmp_path / "bundle.lock.txt").write_text(HASHED, encoding="utf-8")
    path = tmp_path / "bundle.yaml"
    path.write_text(yaml_text, encoding="utf-8")
    return path


def test_a_valid_runner_environment_is_accepted(tmp_path):
    config = assembler.load_config(_repo(tmp_path, HEAD + ENV))
    assert config.runner_environments == ({"id": "rfdetr", "lockFile": "runners/rfdetr/requirements.lock", "to": "site-packages/cvf_runners/rfdetr/site"},)
    assert config.require_hashes is False


@pytest.mark.parametrize("env, message", [
    ("{id: RfDetr, lockFile: runners/rfdetr/requirements.lock, to: site-packages/cvf_runners/RfDetr/site}", "id is lowercase"),
    ("{id: 1x, lockFile: runners/rfdetr/requirements.lock, to: site-packages/cvf_runners/1x/site}", "id is lowercase"),
    ("{id: rfdetr, lockFile: runners/rfdetr/requirements.lock, to: site-packages/other/site}", "must be site-packages/cvf_runners/rfdetr/site"),
    ("{id: rfdetr, lockFile: runners/rfdetr/requirements.lock, to: ../site-packages/cvf_runners/rfdetr/site}", "must be site-packages"),
    ("{id: rfdetr, lockFile: ../x.lock, to: site-packages/cvf_runners/rfdetr/site}", "relative path"),
    ("{id: rfdetr, lockFile: runners/../../x.lock, to: site-packages/cvf_runners/rfdetr/site}", "relative path"),
    ("{id: rfdetr, lockFile: /etc/x.lock, to: site-packages/cvf_runners/rfdetr/site}", "relative path"),
    ("{id: rfdetr, lockFile: 'C:/x.lock', to: site-packages/cvf_runners/rfdetr/site}", "relative path"),
    ("{id: rfdetr, lockFile: 'runners\\..\\x.lock', to: site-packages/cvf_runners/rfdetr/site}", "relative path"),
    ("{id: rfdetr, lockFile: l, to: site-packages/cvf_runners/rfdetr/site, extra: 1}", "id, lockFile, to"),
])
def test_a_bad_runner_environment_is_refused(tmp_path, env, message):
    with pytest.raises(ManifestError, match=message):
        assembler.load_config(_repo(tmp_path, HEAD + f"runnerEnvironments:\n  - {env}\n"))


def test_a_symbolic_link_lock_is_refused(tmp_path):
    path = _repo(tmp_path, HEAD + ENV)
    real = tmp_path / "real.lock"
    real.write_text(HASHED, encoding="utf-8")
    link = tmp_path / "runners" / "rfdetr" / "requirements.lock"
    link.unlink()
    try:
        os.symlink(real, link)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are not available here")
    with pytest.raises(ManifestError, match="symbolic link"):
        assembler.load_config(path)


@pytest.mark.parametrize("lock, message", [
    ("rfdetr==1.13.2\n", "no --hash=sha256:"),
    (f"rfdetr==1.13.2 \\\n    {HASH}\nsupervision==0.30.0\n", "supervision==0.30.0 has no --hash"),
    (f"rfdetr>=1.13 \\\n    {HASH}\n", "not pinned"),
    (f"rfdetr @ https://x.test/r.whl \\\n    {HASH}\n", "URL or VCS"),
    (f"--index-url https://evil.test/simple\nrfdetr==1.13.2 \\\n    {HASH}\n", "option lines"),
    ("rfdetr==1.13.2 \\\n    --hash=sha256:abc\n", "no --hash"),
])
def test_a_lock_line_without_a_hash_is_refused(tmp_path, lock, message):
    with pytest.raises(ManifestError, match=message):
        assembler.load_config(_repo(tmp_path, HEAD + ENV, lock))


@pytest.mark.parametrize("source", ["../x", "/etc/passwd", "C:\\x", "a/../../x"])
def test_extra_files_from_stays_inside_the_role_repository(tmp_path, source):
    with pytest.raises(ManifestError, match="relative path"):
        assembler.load_config(_repo(tmp_path, HEAD + f"extraFiles: [ {{ from: '{source}', to: data/ }} ]\n"))


def test_require_hashes_checks_the_role_lock_too(tmp_path):
    path = _repo(tmp_path, HEAD + "requireHashes: true\n")
    assert assembler.load_config(path).require_hashes is True
    (tmp_path / "bundle.lock.txt").write_text("numpy==2.5.2\n", encoding="utf-8")
    with pytest.raises(ManifestError, match="no --hash"):
        assembler.load_config(path)


def test_torch_is_dropped_from_a_hashed_lock_with_its_hashes():
    text = f"numpy==2.5.2 \\\n    {HASH}\ntorch==2.13.0 \\\n    {HASH}\n    # via x\ntorchvision==0.28.0 \\\n    {HASH}\nPillow==13.0.0 \\\n    {HASH}\n"
    out = locks.without_torch(text)
    assert "torch" not in out and "numpy==2.5.2" in out and "Pillow==13.0.0" in out
    locks.check_hashed_lock(out, "filtered")


def test_the_exact_pip_arguments_for_the_role_lock_and_each_runner_environment(tmp_path):
    path = _repo(tmp_path, HEAD + "requireHashes: true\n" + ENV)
    config = assembler.load_config(path)
    commands: list[list[str]] = []
    role_dir = tmp_path / "build" / "role"
    py = Path("python")
    locks.install_role_layer(config, tmp_path, role_dir, py, commands.append, ["--no-cache-dir"], legacy=lambda: pytest.fail("legacy path used"))

    site = str(role_dir / "site-packages")
    env_site = str(role_dir / "site-packages/cvf_runners/rfdetr/site")
    assert commands[0] == ["python", "-m", "pip", "install", "--no-cache-dir", "--no-deps", "--require-hashes", "--only-binary=:all:", "--target", site,
                           "-r", str(role_dir.parent / "role-lock.txt")]
    assert commands[1] == ["python", "-m", "pip", "install", "--no-cache-dir", "--no-deps", "--require-hashes", "--only-binary=:all:", "--target", env_site,
                           "-r", str(tmp_path / "runners" / "rfdetr" / "requirements.lock")]
    assert commands[2] == ["python", "-m", "compileall", "-q", "--invalidation-mode", "unchecked-hash", "-s", env_site, "-p", "/runner-site", env_site]
    assert len(commands) == 3


def test_a_bundle_without_runner_environments_or_hashes_installs_as_before(tmp_path):
    path = _repo(tmp_path, HEAD)
    config = assembler.load_config(path)
    assert config.runner_environments == () and config.require_hashes is False
    commands: list[list[str]] = []
    called: list[bool] = []
    locks.install_role_layer(config, tmp_path, tmp_path / "role", Path("python"), commands.append, [], legacy=lambda: called.append(True))
    assert called == [True] and commands == []


def test_a_runner_environment_with_an_unhashed_lock_is_refused_at_install_time_too(tmp_path):
    config = SimpleNamespace(
        lock_file="bundle.lock.txt", require_hashes=False,
        runner_environments=({"id": "rfdetr", "lockFile": "runners/rfdetr/requirements.lock", "to": "site-packages/cvf_runners/rfdetr/site"},),
    )
    _repo(tmp_path, HEAD + ENV)
    (tmp_path / "runners" / "rfdetr" / "requirements.lock").write_text("rfdetr==1.13.2\n", encoding="utf-8")
    with pytest.raises(ManifestError):
        locks.install_role_layer(config, tmp_path, tmp_path / "role", Path("python"), lambda c: None, [], legacy=lambda: None)
