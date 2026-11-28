"""The lowest NVIDIA driver each CUDA version needs (from NVIDIA's CUDA release notes, "minimum required driver").

An unknown CUDA version is an error on purpose: a wrong number would let a bundle start on a driver that cannot run it, so a person adds
the real one from the release notes when PyTorch moves to a new CUDA.
"""

from __future__ import annotations

# (CUDA version, platform) -> minimum driver
MIN_DRIVER: dict[tuple[str, str], str] = {
    ("12.4", "win-x64"): "551.61",
    ("12.4", "linux-x64"): "550.54.14",
    ("12.6", "win-x64"): "560.76",
    ("12.6", "linux-x64"): "560.28.03",
    ("12.8", "win-x64"): "570.65",
    ("12.8", "linux-x64"): "570.26",
    # CUDA 13.0 and later: NVIDIA lists 580.65.06 for Linux; its notes give no Windows number for the toolkit, so the Windows value is the
    # 580 branch from the compatibility table (13.x works with any driver of branch 580 or newer). VERIFY it against the driver's own
    # release notes before the first release: a value that is too low only shows up as a failed self-test on an old 580 driver.
    ("13.0", "win-x64"): "580.65",
    ("13.0", "linux-x64"): "580.65.06",
}


def min_driver(cuda_version: str, platform: str) -> str:
    try:
        return MIN_DRIVER[(cuda_version, platform)]
    except KeyError:
        raise KeyError(
            f"no minimum driver is recorded for CUDA {cuda_version} on {platform}: add it to scripts/bundle/cuda_drivers.py "
            "from NVIDIA's CUDA release notes"
        ) from None
