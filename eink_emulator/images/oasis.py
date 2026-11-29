"""Build compact Duet and Zelda eMMC images from Oasis recovery packages."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from . import bellatrix, gpt, imx6_mmc
from .common import find_tool, write_partition

MIB = 1024**2
DISK_SIZE = 2 * 1024**3

# Zelda recovery addresses p1/p4/p5/p6/p7 directly. Keep its absolute
# hibernate region (0x10100000) outside the filesystems and its keys area
# at PERSISTENT_KEYS_MMC_OFFSET (0x13500000).
ZELDA_PARTITIONS = [
    ("kernel", 32 * MIB),
    ("tz", 276 * MIB),
    ("keys", 8 * MIB),
    ("wfm", 8 * MIB),
    ("system", 512 * MIB),
    ("cache", 64 * MIB),
]


def build_zelda(output: Path, *, boot_image: Path, rootfs: Path) -> None:
    layout = gpt.create_image(
        output, DISK_SIZE, partitions=ZELDA_PARTITIONS, namespace="zelda"
    )
    write_partition(output, layout, "kernel", boot_image)
    write_partition(output, layout, "system", rootfs)
    with output.open("r+b") as disk:
        imx6_mmc.write_waveform_store(disk, layout["wfm"][0] * 512)
    with tempfile.TemporaryDirectory(prefix="eink-zelda-") as directory:
        for name, label in (("keys", "keys"), ("cache", "LocalVars")):
            filesystem = Path(directory) / f"{name}.img"
            with filesystem.open("wb") as image:
                image.truncate(layout[name][1] * 512)
            subprocess.run([
                str(find_tool("mke2fs")), "-q", "-t", "ext3",
                "-F", "-L", label, str(filesystem),
            ], check=True)
            write_partition(output, layout, name, filesystem)
    bellatrix.create_vfat_userstore(output, layout)
