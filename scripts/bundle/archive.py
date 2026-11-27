"""Deterministic layer archives: the same folder always gives the same bytes, so a layer's digest names its content (design 10 section 4)."""

from __future__ import annotations

import gzip
import hashlib
import io
import os
import stat
import tarfile
from pathlib import Path

# The most a code layer may hold once archived: it is encrypted in one piece.
MAX_CODE_LAYER_BYTES = 256 * 1024 * 1024


class LayerError(ValueError):
    """A folder cannot become a layer (a link, a device, an unsafe name)."""


def _entries(root: Path) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        info = os.lstat(path)
        relative = path.relative_to(root).as_posix()
        if stat.S_ISLNK(info.st_mode):
            raise LayerError(f"{relative}: a symbolic link cannot be part of a layer")
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise LayerError(f"{relative}: only files and folders can be part of a layer")
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            raise LayerError(f"{relative}: a hard link cannot be part of a layer")
        if "\\" in relative or ".." in relative.split("/") or relative.startswith("/"):
            raise LayerError(f"{relative}: an unsafe name")
        found.append((relative, path))
    return found


class _HashingSink(io.RawIOBase):
    """Passes bytes to a file while hashing them and counting them, so the digest is of exactly what was written."""

    def __init__(self, raw) -> None:
        super().__init__()
        self._raw = raw
        self.digest = hashlib.sha256()
        self.size = 0

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:  # type: ignore[override]
        chunk = bytes(data)
        self.digest.update(chunk)
        self.size += len(chunk)
        self._raw.write(chunk)
        return len(chunk)


def build_layer_archive(source: Path, out_file: Path, *, mtime: int) -> tuple[str, int]:
    """Archive ``source`` into ``out_file`` (a gzip-compressed tar) and return ``(sha256 hex, size in bytes)``.

    Entries are sorted, names use forward slashes, the owner is 0, modes are 0644 (0755 for a file that was executable) and every time is
    ``mtime``; the gzip header carries no time. Only regular files and folders are accepted.
    """
    source = Path(source)
    if not source.is_dir():
        raise LayerError(f"{source} is not a folder")
    entries = _entries(source)  # checked before anything is written
    out_file = Path(out_file)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with open(out_file, "wb") as raw:
        sink = _HashingSink(raw)
        with gzip.GzipFile(filename="", mode="wb", fileobj=sink, compresslevel=6, mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
                for relative, path in entries:
                    info = tarfile.TarInfo(relative)
                    info.mtime = mtime
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    if path.is_dir():
                        info.type = tarfile.DIRTYPE
                        info.mode = 0o755
                        tar.addfile(info)
                    else:
                        info.size = path.stat().st_size
                        info.mode = 0o755 if (os.name != "nt" and os.access(path, os.X_OK)) else 0o644
                        with open(path, "rb") as handle:
                            tar.addfile(info, handle)
    return sink.digest.hexdigest(), sink.size


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_layer(archive: Path, destination: Path) -> list[str]:
    """Unpack a layer the way the connector does: refuse links, devices and any name that leaves ``destination``. Returns the names written."""
    destination = Path(destination).resolve()
    names: list[str] = []
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        for member in members:
            if not (member.isfile() or member.isdir()):
                raise LayerError(f"{member.name}: not a file or folder")
            target = (destination / member.name).resolve()
            if destination != target and destination not in target.parents:
                raise LayerError(f"{member.name}: leaves the layer folder")
            names.append(member.name)
        tar.extractall(destination, members=members, filter="data")
    return names
