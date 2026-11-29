"""Build a compact Forma eMMC from the live-device partition dumps."""
from __future__ import annotations

import shutil
import struct
import zlib
from pathlib import Path

from . import kobo_startup, rootfs
from .common import atomic_output
from .fat import write_userstore

DISK_SIZE = 2 * 1024**3
ROOT_START = 49152
RECOVERY_START = 573441
USER_START = 1097730
ENV_OFFSET = 768 * 1024
ENV_SIZE = 8192


def prepare_root(source: Path, output: Path, *, sideloaded: bool) -> None:
    rootfs.copy_source(source, output, maximum_size=(RECOVERY_START - ROOT_START) * 512)
    # Recover the journal from the live dump before changing any inodes.
    kobo_startup.recover_root(output)
    rootfs.run(output, 'rm /etc/udev.tgz', writable=True)
    kobo_startup.prepare_usb_telnet(output, sideloaded=sideloaded)


def build(output: Path, artifacts: dict[str, Path], *, sideloaded: bool = False) -> None:
    region = artifacts['boot_region'].read_bytes()
    if len(region) != ROOT_START * 512 or region[510:512] != b'\x55\xaa':
        raise ValueError('Forma requires the complete 24 MiB boot-region dump')
    for index, expected in enumerate((ROOT_START, RECOVERY_START, USER_START)):
        if struct.unpack_from('<I', region, 446 + 16 * index + 8)[0] != expected:
            raise ValueError('Unexpected Forma partition layout')
    env = region[ENV_OFFSET:ENV_OFFSET + ENV_SIZE]
    if zlib.crc32(env[4:]) != struct.unpack_from('<I', env)[0]:
        raise ValueError('Forma boot region has an invalid U-Boot environment')
    prepared = output.with_name('prepared-rootfs.img')
    prepare_root(artifacts['rootfs'], prepared, sideloaded=sideloaded)
    with atomic_output(output) as staging, staging.open('wb') as disk:
        disk.truncate(DISK_SIZE)
        disk.write(region)
        disk.seek(446 + 2 * 16 + 12)
        disk.write(struct.pack('<I', DISK_SIZE // 512 - USER_START))
        for source, start, limit in ((prepared, ROOT_START, RECOVERY_START),
                                     (artifacts['recoveryfs'], RECOVERY_START, USER_START)):
            if source.stat().st_size > (limit - start) * 512:
                raise ValueError(f'{source.name} does not fit its Forma partition')
            disk.seek(start * 512)
            with source.open('rb') as stream:
                shutil.copyfileobj(stream, disk)
        write_userstore(disk, start=USER_START, end=DISK_SIZE // 512)
