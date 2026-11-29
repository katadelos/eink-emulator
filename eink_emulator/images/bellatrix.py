"""Build a sparse Bellatrix-family disk image from firmware components."""

from __future__ import annotations

import struct
import subprocess
import tempfile
from pathlib import Path

from . import bellatrix_waveform, gpt, scribe_waveform_partition
from .common import copy_sparse, find_tool, write_partition

SECTOR_SIZE = 512
PRECHARGE_DATA_SIZE = 6
PRECHARGE_MAGIC = 0xFACE
USERSTORE_FS_OFFSET = 8192
USERSTORE_RESERVED_BLOCKS = 89600
ROOTFS_SIZE = 768 * 1024**2

# Recovery userspace identifies p1/p2/p8/p9/p10 directly, and boot.img mounts
# p8 as root. Stock U-Boot also looks up wfm, snapshot, reserved0, and miscdata
# by GPT name. The vendor update does not publish the factory p3-p7 geometry,
# so the intermediate sizes reserve space for those contracts.
PARTITIONS = [
    ("kernel", 64 * 1024**2),
    ("wfm", 64 * 1024**2),
    ("diags_kernel", 64 * 1024**2),
    ("diags", 768 * 1024**2),
    ("snapshot", 1024 * 1024**2),
    ("reserved0", 16 * 1024**2),
    ("miscdata", 512 * 1024**2),
    ("rootfs", ROOTFS_SIZE),
    ("varlocal", 512 * 1024**2),
]


def initialize_factory_data(
    image_path: Path, layout: dict[str, tuple[int, int]]
) -> None:
    start, _ = layout["reserved0"]
    offset = start * SECTOR_SIZE
    with image_path.open("r+b") as image:
        image.seek(offset)
        current = image.read(PRECHARGE_DATA_SIZE)
        if current == bytes(PRECHARGE_DATA_SIZE):
            image.seek(offset)
            image.write(struct.pack("<BBHBB", 0, 0, PRECHARGE_MAGIC, 0, 0))


def initialize_miscdata(image: Path, layout: dict[str, tuple[int, int]]) -> None:
    """Write the raw cold-boot configuration consumed by MediaTek U-Boot."""
    keys = (
        "type", "force_splash", "splash_middle", "splash_reverse",
        "working_buffer_addr", "waveform_addr", "waveform_offset",
        "waveform_size", "splash_offset", "splash_size",
        "working_buffer_offset", "working_buffer_size",
    )
    config = "".join(f"{key}=0\n" for key in keys).encode()
    with image.open("r+b") as stream:
        stream.seek(layout["miscdata"][0] * SECTOR_SIZE)
        stream.write(config.ljust(4096, b"\0"))


def create_ext4_userstore(
    image_path: Path, layout: dict[str, tuple[int, int]], *,
    eager_inode_init: bool = False,
) -> None:
    start, sectors = layout["userstore"]
    filesystem_size = sectors * SECTOR_SIZE - USERSTORE_FS_OFFSET
    if filesystem_size <= USERSTORE_RESERVED_BLOCKS * 4096:
        raise SystemExit("userstore partition is too small")

    mke2fs = find_tool("mke2fs")
    tune2fs = find_tool("tune2fs")
    with tempfile.TemporaryDirectory(
        prefix="bellatrix-userstore-", dir=image_path.parent
    ) as temporary:
        filesystem = Path(temporary) / "userstore.ext4"
        with filesystem.open("wb") as image:
            image.truncate(filesystem_size)
        subprocess.run(
            [
                mke2fs,
                "-q",
                "-t",
                "ext4",
                "-F",
                "-i",
                "32768",
                "-O",
                "encrypt,^metadata_csum_seed,^orphan_file",
                "-b",
                "4096",
                *(["-E", "lazy_itable_init=0"] if eager_inode_init else []),
                filesystem,
            ],
            check=True,
        )
        subprocess.run(
            [
                tune2fs,
                "-i",
                "0",
                "-c",
                "0",
                "-r",
                str(USERSTORE_RESERVED_BLOCKS),
                "-e",
                "remount-ro",
                filesystem,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        with image_path.open("r+b", buffering=0) as image:
            copy_sparse(
                filesystem,
                image,
                start * SECTOR_SIZE + USERSTORE_FS_OFFSET,
            )


def fat32_geometry(partition_start: int, filesystem_sectors: int) -> tuple[int, int, int]:
    sectors_per_cluster = 16
    fat_count = 2
    alignment = 4 * 1024**2 // SECTOR_SIZE
    filesystem_start = partition_start + USERSTORE_FS_OFFSET // SECTOR_SIZE

    for reserved in range(32, 32 + alignment):
        sectors_per_fat = max(
            1,
            (filesystem_sectors - reserved + sectors_per_cluster + 2049) // 2050,
        )
        clusters = (
            filesystem_sectors - reserved - fat_count * sectors_per_fat
        ) // sectors_per_cluster
        while clusters > sectors_per_fat * (SECTOR_SIZE // 4) - 2:
            sectors_per_fat += 1
            clusters = (
                filesystem_sectors - reserved - fat_count * sectors_per_fat
            ) // sectors_per_cluster
        if (
            filesystem_start + reserved + fat_count * sectors_per_fat
        ) % alignment == 0:
            return reserved, sectors_per_fat, clusters
    raise SystemExit("could not align the Cava FAT32 userstore")


def create_vfat_userstore(
    image_path: Path, layout: dict[str, tuple[int, int]]
) -> None:
    start, sectors = layout["userstore"]
    inner_start = USERSTORE_FS_OFFSET // SECTOR_SIZE
    filesystem_sectors = sectors - inner_start
    reserved, sectors_per_fat, clusters = fat32_geometry(
        start, filesystem_sectors
    )
    sectors_per_cluster = 16
    fat_count = 2

    inner_mbr = bytearray(SECTOR_SIZE)
    inner_mbr[446:462] = struct.pack(
        "<B3sB3sII",
        0,
        b"\0\x01\x01",
        0x0B,
        b"\xfe\xff\xff",
        inner_start,
        filesystem_sectors,
    )
    inner_mbr[510:512] = b"\x55\xaa"

    boot = bytearray(SECTOR_SIZE)
    boot[0:3] = b"\xeb\x58\x90"
    boot[3:11] = b"mkdosfs\0"
    struct.pack_into(
        "<HBHBHHBHHHII",
        boot,
        11,
        SECTOR_SIZE,
        sectors_per_cluster,
        reserved,
        fat_count,
        0,
        0,
        0xF8,
        0,
        16,
        4,
        start + inner_start,
        filesystem_sectors,
    )
    struct.pack_into("<IHHIHH", boot, 36, sectors_per_fat, 0, 0, 2, 1, 6)
    boot[64:67] = b"\x80\0\x29"
    struct.pack_into("<I", boot, 67, 0x61B4AEE5)
    boot[71:82] = b"Kindle     "
    boot[82:90] = b"FAT32   "
    boot[510:512] = b"\x55\xaa"

    fsinfo = bytearray(SECTOR_SIZE)
    struct.pack_into("<I", fsinfo, 0, 0x41615252)
    struct.pack_into("<I", fsinfo, 484, 0x61417272)
    struct.pack_into("<II", fsinfo, 488, clusters - 1, 3)
    struct.pack_into("<I", fsinfo, 508, 0xAA550000)

    fat = bytearray(sectors_per_fat * SECTOR_SIZE)
    struct.pack_into("<III", fat, 0, 0x0FFFFFF8, 0xFFFFFFFF, 0x0FFFFFFF)

    partition_offset = start * SECTOR_SIZE
    filesystem_offset = partition_offset + USERSTORE_FS_OFFSET
    with image_path.open("r+b") as image:
        image.seek(partition_offset)
        image.write(inner_mbr)
        for sector, data in ((0, boot), (1, fsinfo), (6, boot), (7, fsinfo)):
            image.seek(filesystem_offset + sector * SECTOR_SIZE)
            image.write(data)
        for index in range(fat_count):
            image.seek(
                filesystem_offset
                + (reserved + index * sectors_per_fat) * SECTOR_SIZE
            )
            image.write(fat)


def build(
    image: Path,
    *,
    board: str,
    boot_image: Path,
    rootfs_image: Path,
    userstore_format: str,
    size: int = 8 * 1024**3,
) -> None:
    """Compose the QEMU disk from the supplied firmware components."""
    if size % SECTOR_SIZE or size < 4 * 1024**3:
        raise SystemExit("image size must be sector-aligned and at least 4 GiB")
    for payload in (boot_image, rootfs_image):
        if not payload.is_file():
            raise SystemExit(f"payload does not exist: {payload}")

    layout = gpt.create_image(image, size, partitions=PARTITIONS, namespace="bellatrix")
    write_partition(image, layout, "kernel", boot_image)
    write_partition(image, layout, "rootfs", rootfs_image)
    waveform = bellatrix_waveform.write_waveform(
        image.parent / "synthetic-waveform", product=board,
    )
    with tempfile.TemporaryDirectory(
        prefix=".bellatrix-waveform-", dir=image.parent,
    ) as temporary:
        partition = Path(temporary) / "waveform.img"
        scribe_waveform_partition.build(
            partition, waveform, partition_start=layout["wfm"][0],
            volume_label="EINK WFM   ",
        )
        write_partition(image, layout, "wfm", partition)
    initialize_factory_data(image, layout)
    if userstore_format == "vfat":
        create_vfat_userstore(image, layout)
    elif userstore_format == "ext4":
        create_ext4_userstore(image, layout)
    else:
        raise ValueError(f"unsupported Bellatrix userstore format: {userstore_format}")
