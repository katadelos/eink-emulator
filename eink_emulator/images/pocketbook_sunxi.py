"""Internal storage shared by PocketBook A13, B288 and B300 boards."""

import struct
import subprocess
import tempfile
import zlib
from pathlib import Path
from typing import BinaryIO, NamedTuple

from . import rootfs
from .common import copy_sparse, find_tool
from .fat import write_userstore

MIB = 1024**2
DISK_SIZE = 2 * 1024**3
LOGICAL_OFFSET = 20 * MIB


class Partition(NamedTuple):
    name: str
    number: int
    start: int
    size: int
    kind: int

    @property
    def end(self) -> int:
        return self.start + self.size


# Sunxi's table orders boot first and user storage last. DOS numbering is
# fixed by the vendor kernel, init scripts and /usr/dev.tar.
MBR_PARTITIONS = (
    Partition("boot", 2, 36 * MIB, 24 * MIB, 0x06),
    Partition("env", 5, 61 * MIB, 1 * MIB, 0x83),
    Partition("pbenv", 6, 65 * MIB, 15 * MIB, 0x83),
    Partition("rootfs", 7, 81 * MIB, 47 * MIB, 0x83),
    Partition("ebrmain", 8, 129 * MIB, 383 * MIB, 0x83),
    Partition("secure", 9, 513 * MIB, 15 * MIB, 0x83),
    Partition("UDISK", 1, 640 * MIB, DISK_SIZE - 640 * MIB, 0x0C),
)


def partition_entry(kind: int, start: int, size: int) -> bytes:
    return struct.pack(
        "<B3sB3sII", 0, b"\xfe\xff\xff", kind, b"\xfe\xff\xff", start // 512, size // 512
    )


def write_mbr(disk: BinaryIO, partitions: tuple[Partition, ...]) -> None:
    logical = partitions[1:-1]
    extended = logical[0].start - MIB
    end = logical[-1].end
    mbr = bytearray(512)
    for index, partition in enumerate((partitions[-1], partitions[0])):
        mbr[446 + index * 16 : 462 + index * 16] = partition_entry(
            partition.kind, partition.start, partition.size
        )
    mbr[478:494] = partition_entry(0x0F, extended, end - extended)
    mbr[510:] = b"\x55\xaa"
    disk.seek(0)
    disk.write(mbr)
    for index, partition in enumerate(logical):
        ebr_start = partition.start - MIB
        ebr = bytearray(512)
        ebr[446:462] = partition_entry(partition.kind, MIB, partition.size)
        if index + 1 < len(logical):
            next_start = logical[index + 1].start - MIB
            ebr[462:478] = partition_entry(0x0F, next_start - extended, end - next_start)
        ebr[510:] = b"\x55\xaa"
        disk.seek(ebr_start)
        disk.write(ebr)


def write_sunxi_table(disk: BinaryIO, partitions: tuple[Partition, ...]) -> None:
    table = bytearray(16 * 1024)
    struct.pack_into("<I8s4I", table, 4, 0x100, b"softw411", 4, 0, len(partitions), 0)
    for index, (name, _, start, size, _) in enumerate(partitions):
        struct.pack_into(
            "<4I16s16s",
            table,
            32 + index * 128,
            0,
            (start - LOGICAL_OFFSET) // 512,
            0,
            size // 512,
            b"DISK",
            name.encode(),
        )
    for index in range(4):
        struct.pack_into("<I", table, 20, index)
        struct.pack_into("<I", table, 0, zlib.crc32(table[4:]))
        disk.seek(LOGICAL_OFFSET + index * len(table))
        disk.write(table)


def write_bootloader(disk: BinaryIO, image: Path) -> None:
    boot = image.read_bytes()
    for sector in (24576, 32800):
        disk.seek(sector * 512)
        disk.write(boot)


def write_bootfs(
    disk: BinaryIO, artifacts: dict[str, Path], platform_index: int, waveform: bytes
) -> None:
    """Write the vendor's 24 MiB FAT16 boot volume, using 8.3 file names."""
    files = {
        b"UIMAGE     ": artifacts["kernel"].read_bytes(),
        b"UPDATEFS   ": artifacts["recoveryfs"].read_bytes(),
        b"HWCONFIG   ": struct.pack("<Q", (platform_index << 4) | 0x0A),
        b"DEFAULT WBF": waveform,
    }
    start, size = MBR_PARTITIONS[0].start, MBR_PARTITIONS[0].size
    sectors, spc, fat_sectors, root_entries = size // 512, 4, 48, 512
    boot = bytearray(512)
    boot[:11] = b"\xeb\x3c\x90MSDOS5.0"
    struct.pack_into(
        "<HBHBHHBHHHII",
        boot,
        11,
        512,
        spc,
        1,
        2,
        root_entries,
        sectors,
        0xF8,
        fat_sectors,
        63,
        255,
        start // 512,
        0,
    )
    boot[36:39] = b"\x80\0\x29"
    struct.pack_into("<I", boot, 39, 0x50423734)
    boot[43:54] = b"BOOT       "
    boot[54:62] = b"FAT16   "
    boot[510:] = b"\x55\xaa"
    disk.seek(start)
    disk.write(boot)
    fat = bytearray(fat_sectors * 512)
    struct.pack_into("<HH", fat, 0, 0xFFF8, 0xFFFF)
    directory = bytearray(root_entries * 32)
    data_offset = start + (1 + 2 * fat_sectors) * 512 + len(directory)
    cluster = 2
    for index, (name, data) in enumerate(files.items()):
        count = (len(data) + spc * 512 - 1) // (spc * 512)
        if data_offset + (cluster - 2 + count) * spc * 512 > start + size:
            raise ValueError("PocketBook boot files exceed the FAT volume")
        for c in range(cluster, cluster + count):
            struct.pack_into("<H", fat, c * 2, c + 1 if c + 1 < cluster + count else 0xFFFF)
        entry = index * 32
        directory[entry : entry + 11] = name
        directory[entry + 11] = 0x20
        struct.pack_into("<HI", directory, entry + 26, cluster, len(data))
        disk.seek(data_offset + (cluster - 2) * spc * 512)
        disk.write(data)
        cluster += count
    for copy in range(2):
        disk.seek(start + (1 + copy * fat_sectors) * 512)
        disk.write(fat)
    disk.seek(start + (1 + 2 * fat_sectors) * 512)
    disk.write(directory)


def write_secure_partition(disk: BinaryIO, partition: Partition, factory_state: int) -> None:
    """Seed the board's factory state on the ext2 filesystem omitted from updates."""
    with tempfile.TemporaryDirectory(prefix="pocketbook-factory-") as temporary:
        secure = Path(temporary) / "secure.img"
        with secure.open("wb") as stream:
            stream.truncate(partition.size)
        subprocess.run(
            [
                find_tool("mke2fs"),
                "-q",
                "-t",
                "ext2",
                "-F",
                "-O",
                "none,filetype,sparse_super",
                secure,
            ],
            check=True,
        )
        state = Path(temporary) / ".freezestatus"
        state.write_bytes(struct.pack("<I", factory_state))
        rootfs.run_many(
            secure,
            [
                "mkdir /pbpk",
                "mkdir /runonce",
                "set_inode_field / uid 102",
                "set_inode_field / gid 102",
                "set_inode_field / mode 040770",
                "set_inode_field /pbpk uid 102",
                "set_inode_field /pbpk gid 102",
                "set_inode_field /pbpk mode 040770",
                "set_inode_field /runonce uid 102",
                "set_inode_field /runonce gid 102",
                f'write "{state}" /.freezestatus',
                "set_inode_field /.freezestatus uid 102",
                "set_inode_field /.freezestatus gid 102",
                "set_inode_field /.freezestatus mode 0100660",
            ],
            writable=True,
        )
        copy_sparse(secure, disk, partition.start)


def write_data_partitions(
    disk: BinaryIO,
    partitions: tuple[Partition, ...],
    prepared: Path,
    applications: Path,
    factory_state: int,
) -> None:
    layout = {part.name: part for part in partitions}
    copy_sparse(prepared, disk, layout["rootfs"].start)
    copy_sparse(applications, disk, layout["ebrmain"].start)
    write_secure_partition(disk, layout["secure"], factory_state)
    userstore = layout["UDISK"]
    write_userstore(
        disk, start=userstore.start // 512, end=userstore.end // 512, label=b"PocketBook "
    )
