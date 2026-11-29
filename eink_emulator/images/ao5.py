"""Compose the shared Prosecco, Amaro and Julep storage layout."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from . import bellatrix, bellatrix3, bellatrix_waveform, gpt, rootfs, scribe_waveform_partition
from .common import write_partition

MIB = 1024**2
ROOTFS_SIZES = {"prosecco": 1024 * MIB, "amaro": 1280 * MIB, "julep": 1536 * MIB}
NAMESPACES = {"prosecco": "kt7-prosecco", "amaro": "pw7-amaro", "julep": "cs2-julep"}


def partitions(rootfs_size: int) -> list[tuple[str, int]]:
    # The stock images fix keys=p3, pdata=p5, root=p8, local=p9, user=p10.
    return [
        ("kernel", 64 * MIB),
        ("wfm", 64 * MIB),
        ("keys", 16 * MIB),
        ("reserved0", 64 * MIB),
        ("pdata", 512 * MIB),
        ("snapshot", 1024 * MIB),
        ("miscdata", 512 * MIB),
        ("rootfs", rootfs_size),
        ("varlocal", 512 * MIB),
    ]


def build(
    image: Path, artifacts: dict[str, Path], definition: dict[str, Any], prepared: Path
) -> None:
    board = definition["machine_properties"]["board"]
    original_rootfs = artifacts["rootfs"]
    if board not in ROOTFS_SIZES:
        raise ValueError(f"unsupported board: {board}")
    rootfs_size = ROOTFS_SIZES[board]
    if original_rootfs.stat().st_size != rootfs_size:
        raise ValueError(f"{board} requires the original {rootfs_size // MIB} MiB rootfs image")

    layout = gpt.create_image(
        image,
        8 * 1024**3,
        partitions=partitions(rootfs_size),
        namespace=NAMESPACES[board],
    )
    write_partition(image, layout, "kernel", artifacts["boot_image"])
    with tempfile.TemporaryDirectory(prefix=f".{board}-prepared-", dir=image.parent) as temporary:
        work = Path(temporary)
        rootfs.prepare_ao5(prepared, board=board)
        write_partition(image, layout, "rootfs", prepared)
        waveform = bellatrix_waveform.write_waveform(
            work / "synthetic-waveform",
            product=board,
        )
        waveform_image = work / "waveform.img"
        scribe_waveform_partition.build(
            waveform_image,
            waveform,
            partition_start=layout["wfm"][0],
            volume_label="EINK WFM   ",
        )
        write_partition(image, layout, "wfm", waveform_image)
    bellatrix3.initialize_persistent_filesystems(image, layout, original_rootfs)
    bellatrix.initialize_factory_data(image, layout)
    bellatrix.initialize_miscdata(image, layout)
    bellatrix.create_ext4_userstore(image, layout, eager_inode_init=True)
