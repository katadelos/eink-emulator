"""Write deterministic GPTs for firmware with fixed partition layouts."""

from __future__ import annotations

import struct
import uuid
import zlib
from pathlib import Path
from typing import BinaryIO

SECTOR_SIZE = 512
ENTRY_COUNT = 128
ENTRY_SIZE = 128
LINUX_FS = uuid.UUID("0fc63daf-8483-4772-8e79-3d69d8477de4")


def make_header(
    current: int,
    backup: int,
    entries_lba: int,
    first_usable: int,
    last_usable: int,
    disk_guid: uuid.UUID,
    entries_crc: int,
) -> bytes:
    header = bytearray(SECTOR_SIZE)
    struct.pack_into(
        "<8sIIIIQQQQ16sQIII",
        header,
        0,
        b"EFI PART",
        0x00010000,
        92,
        0,
        0,
        current,
        backup,
        first_usable,
        last_usable,
        disk_guid.bytes_le,
        entries_lba,
        ENTRY_COUNT,
        ENTRY_SIZE,
        entries_crc,
    )
    struct.pack_into("<I", header, 16, zlib.crc32(header[:92]))
    return bytes(header)


def write_tables(disk: BinaryIO, sectors: int, disk_guid: uuid.UUID, entries: bytes) -> None:
    crc = zlib.crc32(entries)
    for current, backup, table_at in ((1, sectors - 1, 2), (sectors - 1, 1, sectors - 33)):
        disk.seek(current * SECTOR_SIZE)
        disk.write(make_header(current, backup, table_at, 34, sectors - 34, disk_guid, crc))
        disk.seek(table_at * SECTOR_SIZE)
        disk.write(entries)


def write_layout(disk: BinaryIO, sectors: int, layout: dict[str, tuple[int, int]], *,
                 namespace: str, partition_guids: dict[str, uuid.UUID] | None = None) -> None:
    prefix = f"eink-emulator-{namespace}"
    entries = bytearray(ENTRY_COUNT * ENTRY_SIZE)
    for index, (name, (start, count)) in enumerate(layout.items()):
        identity = (partition_guids or {}).get(name) or uuid.uuid5(uuid.NAMESPACE_DNS, f"{prefix}-{name}")
        struct.pack_into("<16s16sQQQ72s", entries, index * ENTRY_SIZE, LINUX_FS.bytes_le,
                         identity.bytes_le, start, start + count - 1, 0, name.encode("utf-16-le"))

    mbr = bytearray(SECTOR_SIZE)
    mbr[446:462] = struct.pack("<B3sB3sII", 0, b"\0\x02\0", 0xEE, b"\xff\xff\xff",
                               1, min(sectors - 1, 0xffffffff))
    mbr[510:] = b"\x55\xaa"
    disk.seek(0)
    disk.write(mbr)
    write_tables(disk, sectors, uuid.uuid5(uuid.NAMESPACE_DNS, prefix), entries)


def create_image(path: Path, size: int, *, partitions: list[tuple[str, int]],
                 namespace: str, user_partition: str = "userstore") -> dict[str, tuple[int, int]]:
    """Place the fixed-size partitions from sector 2048 and give the remainder to the user."""
    sectors = size // SECTOR_SIZE
    cursor = 2048
    layout = {}
    for name, byte_size in partitions:
        count = byte_size // SECTOR_SIZE
        layout[name] = (cursor, count)
        cursor += count
    if cursor > sectors - 34:
        raise ValueError("image is too small for the partition layout")
    layout[user_partition] = (cursor, sectors - 33 - cursor)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as disk:
        disk.truncate(size)
        write_layout(disk, sectors, layout, namespace=namespace)
    return layout


def read_layout(path: Path) -> dict[str, tuple[int, int]]:
    with path.open("rb") as image:
        image.seek(SECTOR_SIZE)
        header = image.read(SECTOR_SIZE)
        if header[:8] != b"EFI PART":
            raise SystemExit(f"{path}: not a GPT eMMC image")
        entries_lba, count, entry_size = struct.unpack_from("<QII", header, 72)
        if entry_size < ENTRY_SIZE:
            raise SystemExit(f"{path}: unsupported GPT entry size")
        image.seek(entries_lba * SECTOR_SIZE)
        entries = image.read(count * entry_size)

    layout = {}
    for index in range(count):
        entry = entries[index * entry_size:(index + 1) * entry_size]
        if entry[:16] == bytes(16):
            continue
        start, end = struct.unpack_from("<QQ", entry, 32)
        name = entry[56:128].decode("utf-16-le").rstrip("\0")
        layout[name] = (start, end - start + 1)
    return layout
