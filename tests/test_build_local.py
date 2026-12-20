"""The pure parts of the local bundle build (the downloads, PyTorch and Nuitka run only on a real machine)."""

from __future__ import annotations

import base64
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.bundle import build_local
from scripts.bundle.build_local import BuildError


def test_the_role_lock_is_installed_without_pytorch(tmp_path, monkeypatch):
    lock = tmp_path / "bundle.lock.txt"
    lock.write_text("numpy==2.5.2\ntorch==2.13.0\ntorchvision==0.28.0\nPillow==13.0.0\n", encoding="utf-8")
    commands: list[list[str]] = []
    monkeypatch.setattr(build_local, "_run", lambda command, **kwargs: commands.append(command))

    build_local.install_role_wheels(Path("python"), lock, tmp_path / "role" / "site-packages")

    filtered = (tmp_path / "role" / "role-lock.txt").read_text(encoding="utf-8").split()
    assert filtered == ["numpy==2.5.2", "Pillow==13.0.0"]
    install = commands[-1]
    assert "--no-deps" in install and "--target" in install and install[install.index("-r") + 1].endswith("role-lock.txt")


def test_the_code_layer_sources_come_from_the_checkouts(tmp_path):
    role, core = tmp_path / "role", tmp_path / "core"
    for repo, package in ((role, "tracking_worker"), (core, "cvf_core")):
        (repo / package).mkdir(parents=True)
        (repo / package / "__init__.py").write_text("", encoding="utf-8")
        (repo / package / "mod.py").write_text("x = 1\n", encoding="utf-8")
        (repo / package / "tests").mkdir()
    config = SimpleNamespace(code_packages=["tracking_worker", "cvf_core"])

    build_local.stage_sources(config, role, core, tmp_path / "src")

    assert (tmp_path / "src" / "tracking_worker" / "mod.py").is_file()
    assert (tmp_path / "src" / "cvf_core" / "mod.py").is_file()
    assert not (tmp_path / "src" / "cvf_core" / "tests").exists()


def test_a_missing_package_is_a_build_error(tmp_path):
    (tmp_path / "role").mkdir()
    (tmp_path / "core").mkdir()
    with pytest.raises(BuildError, match="nowhere"):
        build_local.stage_sources(SimpleNamespace(code_packages=["nowhere"]), tmp_path / "role", tmp_path / "core", tmp_path / "src")


def test_the_development_keys_are_made_once_and_kept(tmp_path):
    pem, master = build_local.ensure_dev_keys(tmp_path / "keys")
    again_pem, again_master = build_local.ensure_dev_keys(tmp_path / "keys")

    assert pem == again_pem and master == again_master
    assert pem.startswith(b"-----BEGIN PRIVATE KEY-----")
    assert len(base64.b64decode(master)) >= 32
    public = base64.b64decode((tmp_path / "keys" / "public-key.b64").read_text(encoding="ascii"))
    assert public[:2] == b"\x30\x59"  # a DER SubjectPublicKeyInfo of a P-256 key


def test_a_bundle_is_only_built_on_windows_or_linux_x64(monkeypatch):
    monkeypatch.setattr(build_local.sys, "platform", "darwin")
    with pytest.raises(BuildError):
        build_local.host_platform_name()
    monkeypatch.setattr(build_local.sys, "platform", "win32")
    assert build_local.host_platform_name() == "win-x64"


def test_the_local_build_and_the_pipeline_use_the_same_standalone_python():
    import re
    from pathlib import Path

    workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "build-bundle.yml").read_text(encoding="utf-8")
    assert f'PBS_RELEASE: "{build_local.PBS_RELEASE}"' in workflow
    assert f'PBS_PYTHON: "{build_local.PBS_PYTHON}"' in workflow
    # The release's file names carry the full Python version and a plus sign (sent as %2B in the address).
    assert re.fullmatch(r"3\.\d+\.\d+", build_local.PBS_PYTHON)


def test_data_files_are_copied_beside_the_compiled_modules_and_source_is_not(tmp_path):
    src, code = tmp_path / "src", tmp_path / "code"
    (src / "pkg" / "sub").mkdir(parents=True)
    (src / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (src / "pkg" / "mod.py").write_text("x = 1", encoding="utf-8")
    (src / "pkg" / "appsettings.json").write_text("{}", encoding="utf-8")
    (src / "pkg" / "sub" / "catalog.yaml").write_text("a: 1", encoding="utf-8")
    (src / "pkg" / "__pycache__").mkdir()
    (src / "pkg" / "__pycache__" / "mod.cpython-312.pyc").write_bytes(b"x")

    copied = build_local.copy_package_data(src, code, ["pkg"])

    assert copied == ["pkg/appsettings.json", "pkg/sub/catalog.yaml"]
    assert (code / "pkg" / "appsettings.json").is_file() and (code / "pkg" / "sub" / "catalog.yaml").is_file()
    assert not list(code.rglob("*.py")) and not list(code.rglob("*.pyc"))


def test_the_facts_ignore_what_the_worker_prints_while_it_is_imported(monkeypatch):
    outputs = iter(["torch warning\n8.6,8.9\n", "[training worker] sandbox unavailable platform=win32\ntraining.run\n"])
    monkeypatch.setattr(build_local, "_output", lambda command, env=None: next(outputs))
    config = SimpleNamespace(code_packages=["training_worker"])
    assert build_local.read_facts(Path("python"), config, Path("src"), Path("site")) == ("8.6,8.9", "training.run")


def test_empty_facts_are_still_a_build_error(monkeypatch):
    monkeypatch.setattr(build_local, "_output", lambda command, env=None: "\n")
    with pytest.raises(BuildError):
        build_local.read_facts(Path("python"), SimpleNamespace(code_packages=["w"]), Path("src"), Path("site"))
