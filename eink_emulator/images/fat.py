"""FAT32 volume headers and plain userstore partitions."""

import struct
from typing import BinaryIO


def write_fat32_headers(
    disk: BinaryIO, offset: int, boot: bytes, *, free_clusters: int, next_cluster: int
) -> None:
    """Write the boot sector and FSInfo, including their backups in sectors 6 and 7."""
    info = bytearray(len(boot))
    struct.pack_into("<I", info, 0, 0x41615252)
    struct.pack_into("<III", info, 484, 0x61417272, free_clusters, next_cluster)
    struct.pack_into("<I", info, 508, 0xAA550000)
    for sector, contents in ((0, boot), (1, info), (6, boot), (7, info)):
        disk.seek(offset + sector * len(boot))
        disk.write(contents)


def write_userstore(disk: BinaryIO, *, start: int, end: int, label: bytes = b"KOBOeReader") -> None:
    """Write a fresh FAT32 userstore within the supplied sector range."""
    if len(label) != 11:
        raise ValueError("FAT32 volume label must contain exactly 11 bytes")
    sectors = end - start
    cluster_sectors, reserved = 8, 32
    fat_sectors = 1
    while True:
        clusters = (sectors - reserved - 2 * fat_sectors) // cluster_sectors
        needed = (clusters + 2 + 127) // 128
        if needed <= fat_sectors:
            break
        fat_sectors = needed
    boot = bytearray(512)
    boot[:11] = b"\xeb\x58\x90MSDOS5.0"
    struct.pack_into(
        "<HBHBHHBHHHII",
        boot,
        11,
        512,
        cluster_sectors,
        reserved,
        2,
        0,
        0,
        0xF8,
        0,
        63,
        255,
        start,
        sectors,
    )
    struct.pack_into("<IHHIHH", boot, 36, fat_sectors, 0, 0, 2, 1, 6)
    boot[64:67] = b"\x80\0\x29"
    struct.pack_into("<I", boot, 67, 0x464F524D)
    boot[71:82] = label
    boot[82:90] = b"FAT32   "
    boot[510:] = b"\x55\xaa"
    write_fat32_headers(disk, start * 512, boot, free_clusters=clusters - 1, next_cluster=3)
    for index in range(2):
        disk.seek((start + reserved + index * fat_sectors) * 512)
        disk.write(struct.pack("<III", 0xFFFFFF8, 0xFFFFFFFF, 0xFFFFFFF))
