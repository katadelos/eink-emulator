#!/usr/bin/env python3
"""Build legacy i.MX6 Kindle eMMC user-area images."""

import gzip
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path
from typing import Any

from . import rootfs
from .common import copy_sparse, find_tool
from .fat import write_fat32_headers

SECTOR_SIZE = 512
KERNEL_OFFSET = 0x41000
DIAGS_KERNEL_OFFSET = 0xE41000
# Rootfs, userstore and whole-disk lengths in sectors. Wario and Heisenberg
# leave 48 MiB unpartitioned after the userstore.
LAYOUTS = {
    "oasis-duet": (921600, 2945024, 4194304),
    "wario": (921600, 6385664, 7733248),
    "heisenberg": (921600, 6385664, 7733248),
    "pinot": (716800, 6688768, 7733248),
}
WAVEFORM_STORE_OFFSET = 0x1C41000
WAVEFORM_STORE_SIZE = 3836 * 1024


def make_mbr(partitions) -> bytes:
    mbr = bytearray(SECTOR_SIZE)
    for index, (start, sectors, part_type, bootable) in enumerate(partitions):
        entry = struct.pack(
            "<B3sB3sII",
            0x80 if bootable else 0x00,
            b"\x03\xd0\xff",
            part_type,
            b"\x03\xd0\xff",
            start,
            sectors,
        )
        offset = 446 + index * 16
        mbr[offset : offset + 16] = entry
    mbr[510:512] = b"\x55\xaa"
    return bytes(mbr)


def write_blank_local_partition(disk, output_offset: int) -> None:
    with tempfile.NamedTemporaryFile(prefix="wario-local-", suffix=".img") as image:
        image.truncate(64 * 1024 * 1024)
        image.flush()
        # Match /etc/upstart/filesystems_var_local.conf exactly:
        #   mkfs.ext3 -F -L LocalVars $local
        #   tune2fs -c 0 -i 0 $local
        subprocess.run(
            [find_tool("mke2fs"), "-q", "-t", "ext3", "-F", "-L", "LocalVars", image.name],
            check=True,
        )
        subprocess.run(
            [find_tool("tune2fs"), "-c", "0", "-i", "0", image.name],
            stdout=subprocess.DEVNULL,
            check=True,
        )
        copy_sparse(Path(image.name), disk, output_offset)


def write_userstore(disk, output_offset: int, sectors: int) -> None:
    """Create the nested MBR and empty FAT32 volume used by stock userstore."""
    inner_start = 16
    fat_sectors = sectors - inner_start

    inner_mbr = bytearray(SECTOR_SIZE)
    inner_mbr[446:462] = struct.pack(
        "<B3sB3sII",
        0x00,
        b"\x00\x01\x01",
        0x0B,
        b"\x03\xd0\xff",
        inner_start,
        fat_sectors,
    )
    inner_mbr[510:512] = b"\x55\xaa"
    disk.seek(output_offset)
    disk.write(inner_mbr)

    # /etc/upstart/userstore creates this with mkfs.vfat -F 32 -B 4 -s 16.
    # These are the production geometry values made by each stock firmware's
    # mkfs.vfat -F 32 -B 4 -s 16 invocation. The enlarged reserved area aligns
    # the data region; a generic 32-sector FAT header is not equivalent.
    sectors_per_cluster = 16
    fat_count = 2
    geometry = {
        2945024: (5322, 1435),
        6385664: (2134, 3115),
        6688768: (4002, 3263),
    }
    try:
        reserved, sectors_per_fat = geometry[sectors]
    except KeyError as error:
        raise ValueError("unknown Kindle userstore geometry") from error
    clusters = (fat_sectors - reserved - fat_count * sectors_per_fat) // sectors_per_cluster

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
        32,
        64,
        0,
        fat_sectors,
    )
    struct.pack_into("<IHHIHH", boot, 36, sectors_per_fat, 0, 0, 2, 1, 6)
    boot[66] = 0x29
    struct.pack_into("<I", boot, 67, 0x61B4AEE5)
    boot[71:82] = b"Kindle     "
    boot[82:90] = b"FAT32   "
    boot[510:512] = b"\x55\xaa"

    fs_offset = output_offset + inner_start * SECTOR_SIZE
    write_fat32_headers(disk, fs_offset, boot, free_clusters=clusters - 1, next_cluster=3)
    # A new sparse disk already contains zeroed FAT entries and an empty root.
    for fat_index in range(fat_count):
        disk.seek(fs_offset + (reserved + fat_index * sectors_per_fat) * SECTOR_SIZE)
        disk.write(struct.pack("<III", 0x0FFFFFF8, 0xFFFFFFFF, 0x0FFFFFFF))


def lfn_checksum(short_name: bytes) -> int:
    checksum = 0
    for byte in short_name:
        checksum = ((checksum & 1) << 7) + (checksum >> 1) + byte
        checksum &= 0xFF
    return checksum


def lfn_entries(name: str, short_name: bytes) -> list[bytes]:
    """Return VFAT long-name entries in their on-disk order."""
    chars = list(name.encode("utf-16le"))
    code_units = [chars[i : i + 2] for i in range(0, len(chars), 2)]
    code_units.append([0, 0])
    while len(code_units) % 13:
        code_units.append([0xFF, 0xFF])

    checksum = lfn_checksum(short_name)
    entries = []
    count = len(code_units) // 13
    for ordinal in range(count, 0, -1):
        chunk = code_units[(ordinal - 1) * 13 : ordinal * 13]
        entry = bytearray(32)
        entry[0] = ordinal | (0x40 if ordinal == count else 0)
        entry[11] = 0x0F
        entry[13] = checksum
        encoded = b"".join(bytes(unit) for unit in chunk)
        entry[1:11] = encoded[0:10]
        entry[14:26] = encoded[10:22]
        entry[28:32] = encoded[22:26]
        entries.append(bytes(entry))
    return entries


def fat_dir_entry(short_name: bytes, attributes: int, cluster: int, size: int = 0) -> bytes:
    entry = bytearray(32)
    entry[0:11] = short_name
    entry[11] = attributes
    struct.pack_into("<H", entry, 20, cluster >> 16)
    struct.pack_into("<H", entry, 26, cluster & 0xFFFF)
    struct.pack_into("<I", entry, 28, size)
    return bytes(entry)


def build_epdc_waveform() -> bytes:
    """Create a compressed WRF for the i.MX EPDC's direct-rendering preview."""
    # Every mode points to the same neutral drive sequence.
    modes = 16
    ranges = 2
    sequence = 8 * modes * (1 + ranges)
    body = bytearray(sequence + 8 + 4 * 256)
    for mode in range(modes):
        table = 8 * (modes + mode * ranges)
        struct.pack_into("<Q", body, mode * 8, table)
        struct.pack_into("<QQ", body, table, sequence, sequence)
    struct.pack_into("<II", body, sequence, 4, 0)
    header = bytearray(0x30)
    header[0x08:0x0C] = b"QEMU"
    header[0x10] = 0x07  # Standard Lab126 update mode mapping.
    header[0x14] = 0x3C
    header[0x20:0x24] = b"\x33\0\0\x01"
    header[0x25:0x27] = bytes((modes - 1, ranges - 1))
    header[0x28:0x2A] = b"\xff\xfc"
    waveform = header + bytes((0, 40, 60)) + body
    struct.pack_into("<I", waveform, 4, len(waveform))
    waveform[0x1F] = sum(waveform[0x08:0x1F]) & 255
    waveform[0x2F] = sum(waveform[0x20:0x2F]) & 255
    struct.pack_into("<I", waveform, 0, zlib.crc32(waveform))
    return gzip.compress(waveform, mtime=0)


def write_waveform_store(disk, output_offset: int) -> None:
    """Create the hidden FAT32 store used by /usr/sbin/wfm_mount."""
    payload = build_epdc_waveform()
    sector_size = 1024
    sectors_per_cluster = 16
    total_sectors = WAVEFORM_STORE_SIZE // sector_size
    reserved = 32
    fat_count = 2
    sectors_per_fat = 1
    data_start = reserved + fat_count * sectors_per_fat
    cluster_size = sector_size * sectors_per_cluster
    cluster_count = (total_sectors - data_start) // sectors_per_cluster

    boot = bytearray(sector_size)
    boot[0:3] = b"\xeb\x58\x90"
    boot[3:11] = b"mkdosfs\0"
    struct.pack_into(
        "<HBHBHHBHHHII",
        boot,
        11,
        sector_size,
        sectors_per_cluster,
        reserved,
        fat_count,
        0,
        0,
        0xF8,
        0,
        16,
        0,
        WAVEFORM_STORE_OFFSET // sector_size,
        total_sectors,
    )
    struct.pack_into("<IHHIHH", boot, 36, sectors_per_fat, 0, 0, 2, 1, 6)
    boot[64] = 0x80
    boot[66] = 0x29
    struct.pack_into("<I", boot, 67, 0x57464D31)
    boot[71:82] = b"WAVEFORM   "
    boot[82:90] = b"FAT32   "
    boot[510:512] = b"\x55\xaa"

    fat = bytearray(sector_size)
    struct.pack_into("<III", fat, 0, 0x0FFFFFF8, 0xFFFFFFFF, 0x0FFFFFFF)
    struct.pack_into("<II", fat, 3 * 4, 0x0FFFFFFF, 0x0FFFFFFF)

    root = bytearray(cluster_size)
    directory_short = b"WAVEFO~1   "
    root_entries = lfn_entries("waveform_to_use", directory_short)
    root_entries.append(fat_dir_entry(directory_short, 0x10, 3))
    marker_short = b"DONT_E~1   "
    root_entries.extend(lfn_entries("DONT_ERASE_WFM", marker_short))
    root_entries.append(fat_dir_entry(marker_short, 0x20, 0))
    root[0 : 32 * len(root_entries)] = b"".join(root_entries)

    directory = bytearray(cluster_size)
    waveform_short = b"QEMU_W~1GZ "
    entries = [
        fat_dir_entry(b".          ", 0x10, 3),
        fat_dir_entry(b"..         ", 0x10, 2),
        *lfn_entries("QEMU_SYNTHETIC.wrf.gz", waveform_short),
        fat_dir_entry(waveform_short, 0x20, 4, len(payload)),
    ]
    directory[0 : 32 * len(entries)] = b"".join(entries)

    disk.seek(output_offset)
    disk.write(b"\0" * WAVEFORM_STORE_SIZE)
    # Clusters 2 through 4 hold the root directory, waveform_to_use and the waveform.
    write_fat32_headers(disk, output_offset, boot, free_clusters=cluster_count - 3, next_cluster=5)
    for fat_index in range(fat_count):
        disk.seek(output_offset + (reserved + fat_index * sectors_per_fat) * sector_size)
        disk.write(fat)
    disk.seek(output_offset + data_start * sector_size)
    disk.write(root)
    disk.write(directory)
    disk.write(payload)


def build(
    output: Path, artifacts: dict[str, Path], definition: dict[str, Any], prepared: Path
) -> None:
    board = definition["builder"]
    if board == "oasis-duet":
        rootfs.prepare_oasis(prepared)
    else:
        rootfs.prepare_wario_heisenberg(prepared, group=board)
    kernel = artifacts["kernel"]
    diagnostics_kernel = artifacts.get("diagnostics_kernel")
    diagnostics = artifacts.get("diagnostics")
    root_sectors, user_sectors, disk_sectors = LAYOUTS[definition.get("wario_layout", board)]
    root_start = 65536
    diags_start = root_start + root_sectors
    local_start = diags_start + 131072
    user_start = local_start + 131072
    partitions = [
        (root_start, root_sectors, 0x83, True),
        (diags_start, 131072, 0x83, False),
        (local_start, 131072, 0x83, False),
        (user_start, user_sectors, 0x0B, False),
    ]
    if KERNEL_OFFSET + kernel.stat().st_size > DIAGS_KERNEL_OFFSET:
        raise ValueError("kernel overlaps the diagnostics-kernel slot")
    if (
        diagnostics_kernel
        and DIAGS_KERNEL_OFFSET + diagnostics_kernel.stat().st_size > root_start * SECTOR_SIZE
    ):
        raise ValueError("diagnostics kernel overlaps the partition-1 boundary")
    if prepared.stat().st_size > root_sectors * SECTOR_SIZE:
        raise ValueError("rootfs exceeds the selected layout's p1")
    if diagnostics and diagnostics.stat().st_size != 64 * 1024**2:
        raise ValueError("diagnostics image must be exactly 64 MiB")

    with output.open("w+b") as disk:
        disk.truncate(disk_sectors * SECTOR_SIZE)
        disk.write(make_mbr(partitions))
        copy_sparse(kernel, disk, KERNEL_OFFSET)
        if diagnostics_kernel:
            copy_sparse(diagnostics_kernel, disk, DIAGS_KERNEL_OFFSET)
        copy_sparse(prepared, disk, root_start * SECTOR_SIZE)
        if diagnostics:
            copy_sparse(diagnostics, disk, diags_start * SECTOR_SIZE)
        write_waveform_store(disk, WAVEFORM_STORE_OFFSET)
        write_blank_local_partition(disk, local_start * SECTOR_SIZE)
        write_userstore(disk, user_start * SECTOR_SIZE, user_sectors)
