"""PocketBook B300 updates and native GPT/eMMC images."""

from __future__ import annotations

import struct
import subprocess
import tempfile
import uuid
from pathlib import Path

from . import gpt, rootfs
from . import pocketbook_sunxi as sunxi
from .common import atomic_output, copy_sparse
from .pocketbook_b288 import (
    Board,
    FactoryMonitor,
    IOCPatch,
    factory_font_cache_seed,
    offline_factory_seed,
    prepare_ioc_applications,
)
from .pocketbook_firmware import SUNXI_FILES, validate_filesystems, validate_sunxi_boot
from .pocketbook_sunxi import DISK_SIZE, MIB

# U-Boot mounts root at p4; rcS/fstab and the IOC require p1/p2/p3/p5/p6.
# Unlike B288, the raw environment/IOC area occupies a single partition.
# GPT reserves its final 33 sectors after the user volume.
PARTITIONS = (
    sunxi.Partition("boot", 2, 36 * MIB, 24 * MIB, 0x83),
    sunxi.Partition("env", 3, 61 * MIB, 15 * MIB, 0x83),
    sunxi.Partition("rootfs", 4, 77 * MIB, 47 * MIB, 0x83),
    sunxi.Partition("ebrmain", 5, 125 * MIB, 511 * MIB, 0x83),
    sunxi.Partition("secure", 6, 637 * MIB, 15 * MIB, 0x83),
    sunxi.Partition("UDISK", 1, 768 * MIB, DISK_SIZE - 768 * MIB - 33 * 512, 0x0C),
)
IMPORT_FILES = SUNXI_FILES
BOARDS = {
    "pocketbook-634k3": Board(
        b"PocketBook634k3",
        88,
        "",
        0xA6C12675,
        True,
        ("Photo", "Downloads"),
        True,
        offline_factory=True,
    ),
    "pocketbook-700k3": Board(
        b"PocketBook700k3",
        87,
        "",
        0xA6C12675,
        True,
        ("Photo", "Downloads"),
        True,
        offline_factory=True,
    ),
    "pocketbook-743k3": Board(
        b"PocketBook743k3",
        86,
        "",
        0xA6C12675,
        True,
        ("Photo", "Downloads"),
        True,
        offline_factory=True,
    ),
}
IOC_PATCHES = {
    "pocketbook-634k3": IOCPatch(
        "6.10.2544",
        216257638,
        128698,
        bytes.fromhex("3b672bf1"),
        bytes.fromhex("38672bf1"),
        file_offset=0xEEA8,
        compression=3,
        literal=bytes.fromhex(
            "d26035afbc52e488945958f3b0e1f42d3b672bf1" "d45a7bab6fcda81710945234f33534a5"
        ),
    ),
    "pocketbook-700k3": IOCPatch(
        "6.10.2359",
        216251226,
        128696,
        bytes.fromhex("63f43e04"),
        bytes.fromhex("60f43e04"),
        file_offset=0xEEA8,
        compression=3,
        literal=bytes.fromhex(
            "feb30f22486f042434c80ebe70d4b11763f43e04" "cc66eafcd3a674fdd4e9041463183c48"
        ),
    ),
    "pocketbook-743k3": IOCPatch(
        "6.10.2854",
        216266204,
        128698,
        bytes.fromhex("abfe0223"),
        bytes.fromhex("a8fe0223"),
        file_offset=0xEEA8,
        compression=3,
        literal=bytes.fromhex(
            "d67d83f3f483724c74be7cecbc159abeabfe0223" "a0cc2c841f16a679a470b8b1372d9045"
        ),
    ),
}
FACTORY_MONITORS = {
    b"PocketBook634k3": FactoryMonitor(1079104, 0x10493C, 0, 0x1000, 0x104E50, 0x158AC),
    # This release needs one file-alignment page inserted before its RW tail.
    # Its virtual addresses and native instructions retain their original values.
    b"PocketBook700k3": FactoryMonitor(1079104 + 4096, 0x104DA4, 0, 0x1000, 0x105E50, 0x158CC),
    b"PocketBook743k3": FactoryMonitor(1079104, 0x10493C, 0, 0x1000, 0x104E50, 0x158AC),
}


def validate_firmware(artifacts: dict[str, Path], *, model: str) -> None:
    validate_sunxi_boot(artifacts)
    validate_filesystems(artifacts, root_size=PARTITIONS[2].size, app_size=PARTITIONS[3].size)


def write_partition_tables(disk, *, model: str) -> None:
    """Write native GPT numbering and the bootloader's redundant Sunxi table."""
    sectors = DISK_SIZE // 512
    mbr = bytearray(512)
    mbr[446:462] = sunxi.partition_entry(0xEE, 512, DISK_SIZE - 512)
    mbr[510:] = b"\x55\xaa"
    disk.seek(0)
    disk.write(mbr)
    entries = bytearray(128 * 128)
    namespace = uuid.uuid5(uuid.NAMESPACE_DNS, model)
    for name, number, start, size, kind in PARTITIONS:
        type_id = uuid.UUID(
            "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7"
            if kind in (6, 12)
            else "0fc63daf-8483-4772-8e79-3d69d8477de4"
        )
        struct.pack_into(
            "<16s16sQQQ72s",
            entries,
            (number - 1) * 128,
            type_id.bytes_le,
            uuid.uuid5(namespace, name).bytes_le,
            start // 512,
            (start + size) // 512 - 1,
            0,
            name.encode("utf-16-le"),
        )
    gpt.write_tables(disk, sectors, namespace, entries)
    sunxi.write_sunxi_table(disk, PARTITIONS)


def era_monitor_layout_seed() -> str:
    """Insert one aligned file page while preserving every ELF virtual address."""
    source = "/ebrmain/cramfs/bin/monitor.app"
    target = "/tmp/qemu-pocketbook-monitor-layout.app"
    tail, shift = 0x104E50, 4096
    # File-offset fields: e_shoff; RW/DYNAMIC/TLS/RELRO p_offset; section sh_offset.
    # The section table itself moves with the RW tail, so its patch addresses move.
    offsets = (
        (0x20, 0x1072B8),
        (0xB8, 0x104E50),
        (0xD8, 0x104EF0),
        (0x118, 0x104E50),
        (0x158, 0x104E50),
        (0x107598, 0x104E50),
        (0x1075C0, 0x104E50),
        (0x1075E8, 0x104E54),
        (0x107610, 0x104E58),
        (0x107638, 0x104EF0),
        (0x107660, 0x105000),
        (0x107688, 0x1053D0),
        (0x1076B0, 0x107150),
        (0x1076D8, 0x107150),
        (0x107700, 0x107187),
        (0x107728, 0x1071C0),
    )
    commands = [
        f'[ "$(wc -c < {source})" -eq 1079104 ] || exit 1\n',
        "qemu_layout_bytes() {\n",
        f'    dd if={source} bs=1 skip="$1" count="$2" 2>/dev/null '
        "| hexdump -v -e '1/1 \"%02x\"'\n",
        "}\n",
    ]
    guards = (
        (0, bytes.fromhex("7f454c46010101000000000000000000")),
        (0x94, struct.pack("<8I", 1, 0, 0, 0, 0x104DA4, 0x104DA4, 5, 4096)),
        (0xB4, struct.pack("<8I", 1, tail, 0x105E50, 0x105E50, 0x2300, 0x2FA4, 6, 4096)),
        (0x2A, struct.pack("<5H", 32, 10, 40, 29, 28)),
    ) + tuple((offset, struct.pack("<I", value)) for offset, value in offsets)
    for offset, expected in guards:
        commands.append(
            f'[ "$(qemu_layout_bytes {offset} {len(expected)})" = '
            f"{expected.hex()} ] || exit 1\n"
        )
    commands.extend(
        (
            f"cp {source} {target} || exit 1\n",
            f"dd if={source} of={target} bs=1 skip={tail} seek={tail + shift} "
            "conv=notrunc 2>/dev/null || exit 1\n",
            f"dd if=/dev/zero of={target} bs=1 seek={tail} count={shift} "
            "conv=notrunc 2>/dev/null || exit 1\n",
        )
    )
    for offset, value in offsets:
        replacement = "".join(f"\\{byte:03o}" for byte in struct.pack("<I", value + shift))
        address = offset + (shift if offset >= tail else 0)
        commands.append(
            f"printf '%b' '{replacement}' | dd of={target} bs=1 "
            f"seek={address} conv=notrunc 2>/dev/null || exit 1\n"
        )
    return "".join(commands)


def prepare_root(source: Path, output: Path, board: Board, *, applications: Path) -> None:
    rootfs.copy_source(source, output, maximum_size=PARTITIONS[2].size)
    with output.open("r+b") as stream:
        stream.truncate(PARTITIONS[2].size)
    subprocess.run(
        [str(rootfs.find_debugfs().with_name("resize2fs")), str(output)],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    font_cache = factory_font_cache_seed(applications)
    monitor_source = "/ebrmain/cramfs/bin/monitor.app"
    layout = ""
    if board.update_model == b"PocketBook700k3":
        layout = era_monitor_layout_seed()
        monitor_source = "/tmp/qemu-pocketbook-monitor-layout.app"
    factory = offline_factory_seed(
        board, monitor=FACTORY_MONITORS[board.update_model], source=monitor_source
    )

    def seed(contents: str) -> str:
        devpts = "mount -t devpts devpts /dev/pts\n"
        if contents.count(devpts) != 1:
            raise ValueError("PocketBook B300 has an unexpected devpts mount")
        # Native devtmpfs hides the root image's /dev directory at boot.
        contents = contents.replace(devpts, "mkdir -p /dev/pts\n" + devpts)
        mali = "insmod /lib/modules/mali.ko\n"
        if contents.count(mali) != 1:
            raise ValueError("PocketBook B300 has an unexpected Mali startup")
        # Optional 3D acceleration is independent of the CPU/e-paper UI path.
        contents = contents.replace(mali, "")
        marker = "\ncd /ebrmain\n"
        if contents.count(marker) != 1:
            raise ValueError("PocketBook B300 has an unexpected startup script")
        return contents.replace(
            marker,
            (
                "\nmount -t vfat -o rw,umask=0000,iocharset=utf8 /dev/user_int /mnt/ext1 || exit 1\n"
                "if [ ! -f /mnt/ext1/system/.qemu-factory-content ]; then\n"
                "    tar xzf /ebrmain/fsimage.tar.gz --exclude=system/adobe/fonts -C /mnt/ext1 || exit 1\n"
                "    mkdir -p /mnt/ext1/system/adobe/fonts /mnt/ext1/Photo /mnt/ext1/Downloads || exit 1\n"
                "    cp -L /ebrmain/adobefonts/* /mnt/ext1/system/adobe/fonts/ || exit 1\n"
                + font_cache
                + "    touch /mnt/ext1/system/.qemu-factory-content || exit 1\n"
                "    sync\n"
                "fi\n"
                "mount -o bind /dev/null /sys/power/state || exit 1\n" + layout + factory + marker
            ),
        )

    rootfs.transform_file(output, "/etc/init.d/rcS", "0100755", seed)


def prepare_boot(output: Path, artifacts: dict[str, Path], board: Board) -> None:
    # The original U-Boot uses ext4load mmc 2:2, including for recovery.
    # Its ext reader accepts this ext2 volume without a journal or modern features.
    with output.open("wb") as stream:
        stream.truncate(PARTITIONS[0].size)
    subprocess.run(
        [
            str(rootfs.find_debugfs().with_name("mke2fs")),
            "-q",
            "-t",
            "ext2",
            "-F",
            "-L",
            "BOOT",
            "-O",
            "none,filetype,sparse_super",
            str(output),
        ],
        check=True,
    )
    with tempfile.TemporaryDirectory(prefix="pocketbook-b300-boot-") as temporary:
        work = Path(temporary)
        hardware = work / "hwconfig"
        hardware.write_bytes(struct.pack("<Q", (board.platform_index << 4) | 0x0A))
        waveform = artifacts.get("waveform", work / "default.awf")
        if "waveform" not in artifacts:
            waveform.write_bytes(build_waveform())
        files = (
            (artifacts["kernel"], "uImage"),
            (artifacts["recoveryfs"], "updatefs"),
            (hardware, "hwconfig"),
            (waveform, "default.awf"),
        )
        rootfs.run_many(
            output,
            [
                command
                for source, name in files
                for command in (
                    f'write "{source}" /{name}',
                    f"set_inode_field /{name} mode 0100644",
                )
            ],
            writable=True,
        )


def build_waveform() -> bytes:
    """Native AWF tables for all sixteen gray levels and all update modes."""
    waveform = bytearray(0xE0)
    waveform[1:8] = b"B300K3\0"
    waveform[0x80:0x82] = bytes((0, 85))
    frames = bytearray()
    for frame in range(16):
        for old5 in range(32):
            for new5 in range(32):
                old, new = old5 >> 1, new5 >> 1
                frames.append((1 if old > new else 2) if frame < abs(new - old) else 0)

    def mode(lead: int) -> int:
        start = len(waveform)
        waveform.extend(struct.pack("<32I", *([128] * 32)))
        waveform.extend(struct.pack("<HH", 16 + lead, 0))
        waveform.extend(bytes(1024 * lead))
        waveform.extend(frames)
        return start

    # A newly enabled pipe decodes once before the native IRQ publishes its new
    # index. Prime it with a neutral frame and retain the trailing neutral frame
    # for the extra end scans. A2 skips floor(DU_frames * 65 / 100), so 32 leading
    # neutral frames in its 48-frame table leave one guard plus the 16-frame body.
    ordinary, du = mode(1), mode(32)
    struct.pack_into(
        "<16I", waveform, 0xA0, *(du if index == 3 else ordinary for index in range(16))
    )
    return bytes(waveform)


def build(output: Path, artifacts: dict[str, Path], *, model: str) -> None:
    board = BOARDS[model]
    validate_firmware(artifacts, model=model)
    prepared = output.with_name("prepared-rootfs.img")
    prepare_root(artifacts["rootfs"], prepared, board, applications=artifacts["applications"])
    applications = output.with_name("prepared-applications.img")
    prepare_ioc_applications(
        artifacts["applications"],
        applications,
        model=model,
        patch=IOC_PATCHES[model],
        maximum_size=PARTITIONS[3].size,
    )
    boot = output.with_name("boot.img")
    prepare_boot(boot, artifacts, board)
    with atomic_output(output) as staging, staging.open("w+b") as disk:
        disk.truncate(DISK_SIZE)
        write_partition_tables(disk, model=model)
        sunxi.write_bootloader(disk, artifacts["bootloader"])
        copy_sparse(boot, disk, PARTITIONS[0].start)
        sunxi.write_data_partitions(disk, PARTITIONS, prepared, applications, board.factory_state)
