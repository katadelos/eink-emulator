"""Stock firmware formats shared by PocketBook image families."""

import struct
from pathlib import Path

SUNXI_FILES = {
    ord("u"): ("bootloader", "u-boot.img"),
    ord("k"): ("kernel", "uImage"),
    ord("c"): ("recoveryfs", "updatefs"),
    ord("r"): ("rootfs", "rootfs.img"),
    ord("e"): ("applications", "applications.img"),
}


def validate_uimage(kernel: Path) -> None:
    with kernel.open("rb") as stream:
        header = stream.read(64)
    if (
        len(header) != 64
        or header[:4] != b"\x27\x05\x19\x56"
        or struct.unpack_from(">I", header, 12)[0] + 64 != kernel.stat().st_size
    ):
        raise ValueError(f"{kernel}: expected a complete vendor uImage")


def validate_sunxi_boot(artifacts: dict[str, Path]) -> None:
    loader = artifacts["bootloader"]
    with loader.open("rb") as stream:
        header = stream.read(64)
    if (
        len(header) != 64
        or header[:13] != b"sunxi-package"
        or struct.unpack_from("<I", header, 16)[0] != 0x89119800
        or struct.unpack_from("<I", header, 36)[0] != loader.stat().st_size
    ):
        raise ValueError(f"{loader}: expected a complete vendor Sunxi boot package")
    validate_uimage(artifacts["kernel"])


def validate_filesystems(artifacts: dict[str, Path], *, root_size: int, app_size: int) -> None:
    for role, limit in (("rootfs", root_size), ("applications", app_size)):
        image = artifacts[role]
        size = image.stat().st_size
        with image.open("rb") as stream:
            stream.seek(1024)
            superblock = stream.read(1024)
        if len(superblock) != 1024 or superblock[56:58] != b"\x53\xef" or size > limit:
            raise ValueError(f"{image}: expected an ext filesystem that fits the {role} partition")
        (blocks,) = struct.unpack_from("<I", superblock, 4)
        (shift,) = struct.unpack_from("<I", superblock, 24)
        if not blocks or shift > 2 or blocks * (1024 << shift) > size:
            raise ValueError(f"{image}: truncated {role} filesystem")
