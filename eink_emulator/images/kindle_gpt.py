"""Build the i.MX Kindle GPT layouts for Rex, Jaeger, Zelda and Stinger."""

import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import bellatrix, gpt, imx6_mmc, rootfs
from .common import find_tool, write_partition

MIB = 1024**2


@dataclass(frozen=True)
class Layout:
    namespace: str
    size: int
    partitions: list[tuple[str, int]]
    system: str = "rootfs"
    waveform: str = "recovery"
    local: str = "varlocal"


# Partition numbers are part of the stock PW4 boot contract: U-Boot boots the
# partition named "kernel", hibernation uses p6/p7, and boot.img mounts p8.
REX = Layout(
    "rex",
    8 * 1024**3,
    [
        ("kernel", 32 * MIB),
        ("recovery", 32 * MIB),
        ("keys", 32 * MIB),
        ("diags", 32 * MIB),
        ("persist", 16 * MIB),
        ("miscdata", 64 * MIB),
        ("snapshot", 512 * MIB),
        ("rootfs", 512 * MIB),
        ("varlocal", 512 * MIB),
    ],
)

# Jaeger U-Boot boots p1 by name and recovery/p2 carries waveforms.
# The shipped initramfs and rootfs use p3/p6/p7/p8/p9/p10 directly.
# lastk sits near the end of the first 16 MiB of miscdata; retain that
# reserved space and a full RAM-sized snapshot region.
JAEGER = Layout(
    "jaeger",
    2 * 1024**3,
    [
        ("kernel", 32 * MIB),
        ("recovery", 8 * MIB),
        ("keys", 8 * MIB),
        ("diags", 32 * MIB),
        ("reserved", 16 * MIB),
        ("miscdata", 64 * MIB),
        ("snapshot", 512 * MIB),
        ("rootfs", 512 * MIB),
        ("varlocal", 64 * MIB),
    ],
)

# Zelda recovery addresses p1/p4/p5/p6/p7 directly. Keep its absolute
# hibernate region (0x10100000) outside the filesystems and its keys area
# at PERSISTENT_KEYS_MMC_OFFSET (0x13500000).
ZELDA = Layout(
    "zelda",
    2 * 1024**3,
    [
        ("kernel", 32 * MIB),
        ("tz", 276 * MIB),
        ("keys", 8 * MIB),
        ("wfm", 8 * MIB),
        ("system", 512 * MIB),
        ("cache", 64 * MIB),
    ],
    system="system",
    waveform="wfm",
    local="cache",
)

# Stinger uses Zelda's partition layout and Jaeger's guest startup jobs.
BOARDS = {
    "rex": (REX, rootfs.prepare_rex),
    "jaeger": (JAEGER, rootfs.prepare_jaeger_stinger),
    "oasis-zelda": (ZELDA, rootfs.prepare_oasis),
    "stinger": (ZELDA, rootfs.prepare_jaeger_stinger),
}


def build(
    output: Path, artifacts: dict[str, Path], definition: dict[str, Any], prepared: Path
) -> None:
    board, prepare = BOARDS[definition["builder"]]
    prepare(prepared)

    layout = gpt.create_image(
        output, board.size, partitions=board.partitions, namespace=board.namespace
    )
    write_partition(output, layout, "kernel", artifacts["boot_image"])
    write_partition(output, layout, board.system, prepared)
    with output.open("r+b") as disk:
        imx6_mmc.write_waveform_store(disk, layout[board.waveform][0] * 512)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        for name, label in (("keys", "keys"), (board.local, "LocalVars")):
            filesystem = Path(directory) / name
            with filesystem.open("wb") as stream:
                stream.truncate(layout[name][1] * 512)
            subprocess.run(
                [find_tool("mke2fs"), "-q", "-t", "ext3", "-F", "-L", label, filesystem], check=True
            )
            write_partition(output, layout, name, filesystem)
    bellatrix.create_vfat_userstore(output, layout)
