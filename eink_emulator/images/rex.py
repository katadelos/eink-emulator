#!/usr/bin/env python3
"""Create or populate a sparse PW4/Rex eMMC user-area image."""

import shutil
import subprocess
import tempfile
from pathlib import Path

from . import bellatrix, gpt, imx6_mmc
from .common import find_tool

SECTOR = 512

# Partition numbers are part of the stock PW4 boot contract: U-Boot boots the
# partition named "kernel", hibernation uses p6/p7, and boot.img mounts p8.
PARTITIONS = [
    ("kernel", 32 * 1024**2),
    ("recovery", 32 * 1024**2),
    ("keys", 32 * 1024**2),
    ("diags", 32 * 1024**2),
    ("persist", 16 * 1024**2),
    ("miscdata", 64 * 1024**2),
    ("snapshot", 512 * 1024**2),
    ("rootfs", 512 * 1024**2),
    ("varlocal", 512 * 1024**2),
]


def create_image(path: Path, size: int) -> dict[str, tuple[int, int]]:
    return gpt.create_image(path, size, partitions=PARTITIONS, namespace="rex")


def write_partition(image_path: Path, layout: dict[str, tuple[int, int]],
                    name: str, payload_path: Path) -> None:
    """Overwrite even sparse payload ranges when populating an existing disk."""
    if name not in layout:
        raise ValueError(f"{image_path}: missing required '{name}' partition")
    start, sectors = layout[name]
    if payload_path.stat().st_size > sectors * SECTOR:
        raise ValueError(f"{payload_path}: payload is larger than the '{name}' partition")
    with payload_path.open("rb") as source, image_path.open("r+b") as image:
        image.seek(start * SECTOR)
        shutil.copyfileobj(source, image, 1024 * 1024)


def build(
    image: Path,
    *,
    boot_image: Path,
    rootfs_image: Path,
    size: int = 8 * 1024**3,
) -> None:
    """Build or populate a sparse Rex eMMC image."""
    if size % SECTOR or size < 2 * 1024**3:
        raise SystemExit("image size must be sector-aligned and at least 2 GiB")
    for payload in (boot_image, rootfs_image):
        if not payload.is_file():
            raise SystemExit(f"payload does not exist: {payload}")

    if image.exists():
        layout = gpt.read_layout(image)
    else:
        layout = create_image(image, size)
    write_partition(image, layout, "kernel", boot_image)
    write_partition(image, layout, "rootfs", rootfs_image)
    # Rex recovery loads its waveform from the generated FAT store.
    with image.open("r+b") as disk:
        imx6_mmc.write_waveform_store(disk, layout["recovery"][0] * SECTOR)
    with tempfile.TemporaryDirectory(prefix="eink-rex-") as directory:
        for name, label in (("keys", "keys"), ("varlocal", "LocalVars")):
            filesystem = Path(directory) / f"{name}.img"
            with filesystem.open("wb") as disk:
                disk.truncate(layout[name][1] * SECTOR)
            subprocess.run([
                str(find_tool("mke2fs")), "-q", "-t", "ext3",
                "-F", "-L", label, str(filesystem),
            ], check=True)
            write_partition(image, layout, name, filesystem)
    bellatrix.create_vfat_userstore(image, layout)
