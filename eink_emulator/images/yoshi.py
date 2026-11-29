"""Kindle 4, Touch and first-generation Paperwhite eMMC layout."""

from __future__ import annotations

import os
import shutil
import struct
from pathlib import Path
from typing import BinaryIO

from .common import atomic_output


SECTOR_SIZE = 512
EMMC_SIZE = 2 * 1024 * 1024 * 1024
KERNEL_OFFSET = 0x41000
P1_START = 0x10000
PARTITIONS = (
    (True, 0x83, P1_START, 0xAF000),
    (False, 0x83, 0xBF000, 0x20000),
    (False, 0x83, 0xDF000, 0x10000),
    (False, 0x0B, 0xEF000, 0x311000),
)

ROOTFS_SIZE = PARTITIONS[0][3] * SECTOR_SIZE
EXT_MAGIC_OFFSET = 1024 + 56
USERSTORE_START = PARTITIONS[3][2]
USERSTORE_SECTORS = PARTITIONS[3][3]
USERSTORE_INNER_START = 16
USERSTORE_RESERVED = 9150
USERSTORE_FAT_SECTORS = 1569



def partition_entry(
    bootable: bool,
    partition_type: int,
    start: int,
    sectors: int,
    start_chs: bytes = b"\x03\xd0\xff",
    end_chs: bytes = b"\x03\xd0\xff",
) -> bytes:
    return struct.pack(
        "<B3sB3sII",
        0x80 if bootable else 0,
        start_chs,
        partition_type,
        end_chs,
        start,
        sectors,
    )


def write_partition_table(
    disk: BinaryIO, *, disk_signature: int | None = None,
    chs: bytes = b"\x03\xd0\xff",
) -> None:
    mbr = bytearray(SECTOR_SIZE)
    if disk_signature is not None:
        struct.pack_into("<I", mbr, 440, disk_signature)
    for index, partition in enumerate(PARTITIONS):
        offset = 446 + index * 16
        mbr[offset:offset + 16] = partition_entry(
            *partition, start_chs=chs, end_chs=chs
        )
    mbr[510:512] = b"\x55\xaa"
    disk.seek(0)
    disk.write(mbr)


def write_kernel_and_rootfs(
    disk: BinaryIO, kernel: Path, rootfs: Path
) -> None:
    disk.seek(KERNEL_OFFSET)
    with kernel.open("rb") as source:
        shutil.copyfileobj(source, disk, 8 * 1024 * 1024)
    disk.seek(P1_START * SECTOR_SIZE)
    with rootfs.open("rb") as source:
        shutil.copyfileobj(source, disk, 8 * 1024 * 1024)


def validate_touch_image(kernel: Path, rootfs: Path) -> None:
    with kernel.open("rb") as source:
        if source.read(4) != b"\x27\x05\x19\x56":
            raise SystemExit("Touch/Paperwhite kernel is not a legacy uImage")
    if KERNEL_OFFSET + kernel.stat().st_size > P1_START * SECTOR_SIZE:
        raise SystemExit("Touch/Paperwhite kernel overlaps partition 1")
    if rootfs.stat().st_size > ROOTFS_SIZE:
        raise SystemExit("Touch/Paperwhite rootfs exceeds partition 1")
    with rootfs.open("rb") as source:
        source.seek(EXT_MAGIC_OFFSET)
        if source.read(2) != b"\x53\xef":
            raise SystemExit("Touch/Paperwhite rootfs is not an ext filesystem")


def provision_userstore(disk: BinaryIO) -> None:
    inner_sectors = USERSTORE_SECTORS - USERSTORE_INNER_START
    filesystem_sector = USERSTORE_START + USERSTORE_INNER_START

    inner_mbr = bytearray(SECTOR_SIZE)
    struct.pack_into("<I", inner_mbr, 440, 2)
    inner_mbr[446:462] = partition_entry(
        False,
        0x0B,
        USERSTORE_INNER_START,
        inner_sectors,
        start_chs=b"\x00\x01\x01",
    )
    inner_mbr[510:512] = b"\x55\xaa"
    disk.seek(USERSTORE_START * SECTOR_SIZE)
    disk.write(inner_mbr)

    boot = bytearray(SECTOR_SIZE)
    boot[0:3] = b"\xeb\x58\x90"
    boot[3:11] = b"mkdosfs\x00"
    struct.pack_into("<H", boot, 11, SECTOR_SIZE)
    boot[13] = 16
    struct.pack_into("<H", boot, 14, USERSTORE_RESERVED)
    boot[16] = 2
    boot[21] = 0xF8
    struct.pack_into("<H", boot, 24, 32)
    struct.pack_into("<H", boot, 26, 64)
    struct.pack_into("<I", boot, 32, inner_sectors)
    struct.pack_into("<I", boot, 36, USERSTORE_FAT_SECTORS)
    struct.pack_into("<I", boot, 44, 2)
    struct.pack_into("<H", boot, 48, 1)
    struct.pack_into("<H", boot, 50, 6)
    boot[66] = 0x29
    struct.pack_into("<I", boot, 67, 2)
    boot[71:82] = b"Kindle     "
    boot[82:90] = b"FAT32   "
    boot[510:512] = b"\x55\xaa"

    fsinfo = bytearray(SECTOR_SIZE)
    fsinfo[0:4] = b"RRaA"
    fsinfo[484:488] = b"rrAa"
    struct.pack_into("<I", fsinfo, 488, 0xFFFFFFFF)
    struct.pack_into("<I", fsinfo, 492, 2)
    fsinfo[510:512] = b"\x55\xaa"

    disk.seek(filesystem_sector * SECTOR_SIZE)
    disk.write(boot)
    disk.write(fsinfo)
    disk.seek((filesystem_sector + 6) * SECTOR_SIZE)
    disk.write(boot)
    disk.seek((filesystem_sector + 7) * SECTOR_SIZE)
    disk.write(fsinfo)

    fat_prefix = bytes.fromhex("f8ffff0fffffff0ff8ffff0f")
    first_fat = filesystem_sector + USERSTORE_RESERVED
    for fat_sector in (first_fat, first_fat + USERSTORE_FAT_SECTORS):
        disk.seek(fat_sector * SECTOR_SIZE)
        disk.write(fat_prefix)


def build_touch_image(output: Path, kernel: Path, rootfs: Path) -> None:
    """Build the Touch/Paperwhite disk with a nested FAT32 userstore."""
    validate_touch_image(kernel, rootfs)
    with atomic_output(output) as temporary:
        with temporary.open("w+b") as disk:
            disk.truncate(EMMC_SIZE)
            write_partition_table(disk, disk_signature=2)
            provision_userstore(disk)
            write_kernel_and_rootfs(disk, kernel, rootfs)
            disk.flush()
            os.fsync(disk.fileno())
