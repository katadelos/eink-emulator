"""Prepare networking in Kobo's complete internal-SD firmware dumps."""

from __future__ import annotations

import shutil
import struct
from pathlib import Path

from . import kobo_startup
from .common import atomic_output


def build(output: Path, artifacts: dict[str, Path]) -> None:
    """Keep the dumped partition layout and change only the prepared rootfs."""
    source = artifacts["disk"]
    with source.open("rb") as disk:
        mbr = disk.read(512)
        if mbr[510:512] != b"\x55\xaa" or mbr[450] != 0x83:
            raise ValueError("Kobo SD image requires an ext rootfs in partition 1")
        start, sectors = struct.unpack_from("<II", mbr, 454)
        if (start + sectors) * 512 > source.stat().st_size:
            raise ValueError("Kobo rootfs partition lies outside its SD image")
        disk.seek(start * 512)
        prepared = output.with_name("prepared-rootfs.img")
        with prepared.open("wb") as root:
            remaining = sectors * 512
            while remaining:
                data = disk.read(min(8 * 1024 * 1024, remaining))
                if not data:
                    raise ValueError("Truncated Kobo rootfs partition")
                root.write(data)
                remaining -= len(data)
    kobo_startup.recover_root(prepared)
    kobo_startup.prepare_usb_telnet(prepared)
    with atomic_output(output) as staging:
        # Preserve sparse zero regions without requiring another conversion.
        with source.open("rb") as original, staging.open("wb") as disk:
            while data := original.read(1024 * 1024):
                if data.strip(b"\0"):
                    disk.write(data)
                else:
                    disk.seek(len(data), 1)
            disk.truncate(source.stat().st_size)
            disk.seek(start * 512)
            with prepared.open("rb") as root:
                shutil.copyfileobj(root, disk)
