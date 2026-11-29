"""Kindle 4, Touch and first-generation Paperwhite eMMC layout."""

from __future__ import annotations

import os
import shutil
import struct
from pathlib import Path
from typing import Any, BinaryIO

from . import rootfs
from .common import atomic_output
from .fat import write_fat32_headers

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
    disk: BinaryIO,
    *,
    disk_signature: int | None = None,
    chs: bytes = b"\x03\xd0\xff",
) -> None:
    mbr = bytearray(SECTOR_SIZE)
    if disk_signature is not None:
        struct.pack_into("<I", mbr, 440, disk_signature)
    for index, partition in enumerate(PARTITIONS):
        offset = 446 + index * 16
        mbr[offset : offset + 16] = partition_entry(*partition, start_chs=chs, end_chs=chs)
    mbr[510:512] = b"\x55\xaa"
    disk.seek(0)
    disk.write(mbr)


def write_kernel_and_rootfs(disk: BinaryIO, kernel: Path, rootfs: Path) -> None:
    disk.seek(KERNEL_OFFSET)
    with kernel.open("rb") as source:
        shutil.copyfileobj(source, disk, 8 * 1024 * 1024)
    disk.seek(P1_START * SECTOR_SIZE)
    with rootfs.open("rb") as source:
        shutil.copyfileobj(source, disk, 8 * 1024 * 1024)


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
    struct.pack_into(
        "<HBHBHHBHHHII",
        boot,
        11,
        SECTOR_SIZE,
        16,
        USERSTORE_RESERVED,
        2,
        0,
        0,
        0xF8,
        0,
        32,
        64,
        0,
        inner_sectors,
    )
    struct.pack_into("<IHHIHH", boot, 36, USERSTORE_FAT_SECTORS, 0, 0, 2, 1, 6)
    boot[66] = 0x29
    struct.pack_into("<I", boot, 67, 2)
    boot[71:82] = b"Kindle     "
    boot[82:90] = b"FAT32   "
    boot[510:512] = b"\x55\xaa"

    write_fat32_headers(
        disk, filesystem_sector * SECTOR_SIZE, boot, free_clusters=0xFFFFFFFF, next_cluster=2
    )
    fat_prefix = bytes.fromhex("f8ffff0fffffff0ff8ffff0f")
    first_fat = filesystem_sector + USERSTORE_RESERVED
    for fat_sector in (first_fat, first_fat + USERSTORE_FAT_SECTORS):
        disk.seek(fat_sector * SECTOR_SIZE)
        disk.write(fat_prefix)


def build(
    output: Path, artifacts: dict[str, Path], definition: dict[str, Any], prepared: Path
) -> None:
    board = definition["builder"]
    tequila = board == "tequila"
    kernel = artifacts["kernel"]
    with kernel.open("rb") as source:
        if source.read(4) != b"\x27\x05\x19\x56":
            raise ValueError(f"{board} kernel is not a legacy uImage")
    if KERNEL_OFFSET + kernel.stat().st_size > P1_START * SECTOR_SIZE:
        raise ValueError(f"{board} kernel overlaps partition 1")
    if tequila:
        if prepared.stat().st_size != ROOTFS_SIZE:
            raise ValueError(f"Tequila rootfs must be exactly {ROOTFS_SIZE} bytes")
        rootfs.prepare_tequila(prepared)
    else:
        rootfs.prepare_yoshi_touch(prepared, group=board)

    with atomic_output(output) as temporary, temporary.open("w+b") as disk:
        disk.truncate(EMMC_SIZE)
        if tequila:
            write_partition_table(disk, chs=b"\xfe\xff\xff")
        else:
            write_partition_table(disk, disk_signature=2)
            provision_userstore(disk)
        write_kernel_and_rootfs(disk, kernel, prepared)
        disk.flush()
        os.fsync(disk.fileno())
