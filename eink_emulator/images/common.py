"""Shared image-building primitives."""

from __future__ import annotations

import errno
import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator


@contextmanager
def atomic_output(output: Path) -> Iterator[Path]:
    """Yield a sibling staging path and atomically install it on success."""
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = output.with_name(f".{output.name}.tmp-{os.getpid()}")
    if staging.exists():
        staging.unlink()
    try:
        yield staging
        os.replace(staging, output)
    finally:
        staging.unlink(missing_ok=True)


def find_tool(name: str) -> Path:
    configured = os.environ.get(name.upper())
    candidates = (
        configured,
        shutil.which(name),
        f"/opt/homebrew/opt/e2fsprogs/sbin/{name}",
        f"/usr/local/opt/e2fsprogs/sbin/{name}",
        f"/usr/sbin/{name}",
        f"/sbin/{name}",
    )
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return Path(candidate)
    raise SystemExit(f"{name} is required (install e2fsprogs or set {name.upper()})")


def copy_sparse(source_path: Path, destination: BinaryIO, destination_offset: int) -> None:
    payload_size = source_path.stat().st_size
    with source_path.open("rb", buffering=0) as source:
        source_fd = source.fileno()
        position = 0
        while position < payload_size:
            try:
                data_start = os.lseek(source_fd, position, os.SEEK_DATA)
            except OSError as error:
                if error.errno == errno.ENXIO:
                    break
                if error.errno in (errno.EINVAL, errno.ENOTSUP):
                    data_start = position
                else:
                    raise
            try:
                data_end = os.lseek(source_fd, data_start, os.SEEK_HOLE)
            except OSError as error:
                if error.errno in (errno.EINVAL, errno.ENOTSUP):
                    data_end = payload_size
                else:
                    raise
            data_end = min(data_end, payload_size)
            source.seek(data_start)
            destination.seek(destination_offset + data_start)
            remaining = data_end - data_start
            while remaining:
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise SystemExit(f"short read from {source_path}")
                destination.write(chunk)
                remaining -= len(chunk)
            position = data_end


def write_payload(disk: BinaryIO, extent: tuple[int, int], payload: Path | bytes) -> None:
    """Write a payload into an empty partition, bounded by its sector extent."""
    start, sectors = extent
    size = len(payload) if isinstance(payload, bytes) else payload.stat().st_size
    if size > sectors * 512:
        raise ValueError(f"{size}-byte payload exceeds the {sectors}-sector partition at {start}")
    if isinstance(payload, bytes):
        disk.seek(start * 512)
        disk.write(payload)
    else:
        copy_sparse(payload, disk, start * 512)


def write_partition(
    image_path: Path,
    layout: dict[str, tuple[int, int]],
    name: str,
    payload_path: Path,
) -> None:
    with image_path.open("r+b", buffering=0) as image:
        write_payload(image, layout[name], payload_path)
