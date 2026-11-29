"""Build plain FAT32 userstore partitions for Kobo, Tolino and PocketBook."""

import struct
from typing import BinaryIO


def write_userstore(disk: BinaryIO, *, start: int, end: int, label: bytes = b'KOBOeReader') -> None:
    """Write a fresh FAT32 userstore within the supplied sector range."""
    if len(label) != 11:
        raise ValueError('FAT32 volume label must contain exactly 11 bytes')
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
    boot[:11] = b'\xeb\x58\x90MSDOS5.0'
    struct.pack_into('<HBHBHHBHHHII', boot, 11, 512, cluster_sectors, reserved,
                     2, 0, 0, 0xf8, 0, 63, 255, start, sectors)
    struct.pack_into('<IHHIHH', boot, 36, fat_sectors, 0, 0, 2, 1, 6)
    boot[64:67] = b'\x80\0\x29'
    struct.pack_into('<I', boot, 67, 0x464f524d)
    boot[71:82] = label
    boot[82:90] = b'FAT32   '
    boot[510:] = b'\x55\xaa'
    info = bytearray(512)
    struct.pack_into('<I', info, 0, 0x41615252)
    struct.pack_into('<III', info, 484, 0x61417272, clusters - 1, 3)
    struct.pack_into('<I', info, 508, 0xaa550000)
    for sector, data in ((0, boot), (6, boot), (1, info), (7, info)):
        disk.seek((start + sector) * 512)
        disk.write(data)
    for index in range(2):
        disk.seek((start + reserved + index * fat_sectors) * 512)
        disk.write(struct.pack('<III', 0xffffff8, 0xffffffff, 0xfffffff))
