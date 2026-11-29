"""Assemble Tolino MT8113 storage from a stock firmware update.

The update supplies U-Boot, Linux and the root filesystem. Factory calibration
partitions are absent; the hardware configuration and waveform below are
explicit emulator fixtures, not a recovered physical-device image.
"""

from __future__ import annotations

import re
import struct
import tempfile
import uuid
from pathlib import Path

from ..ssh import ensure_login_key
from . import bellatrix_waveform, gpt, kobo_startup, mt8113, ntx_waveform, rootfs
from .common import atomic_output, write_payload
from .fat import write_userstore

MIB = 1024**2
DISK_SIZE = 4 * 1024**3
ROOTFS_SIZE = 1024 * MIB
ROOT_UUID = uuid.UUID("936e1662-2b63-435d-859d-1b9e5a838335")
SPA_FIELDS = {
    1: 12,  # No page-button keypad
    7: 14,  # Cypress CYTT21X touch
    9: 30,
    10: 6,  # MT8113T + SY7636; 6-inch panel
    11: 0,  # No accelerometer
    14: 14,  # PR-284983N 1500 mAh battery
    16: 3,  # 512 MiB RAM
    31: 5,  # 1448 x 1072 panel timing
}
PROFILES = {
    "monza": {
        "model": "tolino-vision-color",
        "colour": True,
        "fields": {
            0: 111,  # E70T00 (E70T04 PCB family)
            1: 26,  # Page-up/page-down buttons
            7: 19,  # EKTH6 touch
            9: 31,
            10: 36,  # MT8113T + JD9930; 7-inch panel
            11: 6,  # KX122 accelerometer
            14: 26,  # EVE188595QH 2050 mAh battery
            16: 4,  # 1 GiB RAM
            31: 16,  # 1680 x 1264 panel timing
            64: 8,
            72: 2,
            76: 1,  # CFA enabled, Kaleido 3, rotation 0
        },
    },
    "spa-bw": {
        "model": "tolino-shine-5",
        "colour": False,
        "fields": SPA_FIELDS | {0: 113},  # E60T00/E60T04
    },
    "spa-colour": {
        "model": "tolino-shine-color",
        "colour": True,
        "fields": SPA_FIELDS | {0: 113, 64: 8, 72: 2, 76: 1},
    },
    "spa-tpv-bw": {
        "model": "tolino-shine-5-tpv",
        "colour": False,
        # E60V00 uses the DT's LM3697 main backlight, not the NTX LM3630
        # calibration-table route. The stock hwcfg utility has no LM3697 enum.
        "fields": SPA_FIELDS | {0: 160, 32: 0, 38: 0, 45: 0},
    },
}

# Stock fstab and U-Boot use these GPT names. The public update supplies
# a 1 GiB rootfs and no recovery payload.
LAYOUT = mt8113.partitions(DISK_SIZE, ROOTFS_SIZE)
GPT_NAMES = {
    "bootloader": "UBOOT",
    "boot_image": "boot_a",
    "tee": "tee_a",
    "rootfs": "system_a",
    "recoveryfs": "recovery",
}


def prepare_root(source: Path, output: Path, *, profile: str) -> None:
    """Prepare a disposable stock rootfs copy for console and keyed USB SSH."""
    rootfs.copy_source(source, output, maximum_size=ROOTFS_SIZE)
    rootfs.transform_file(output, "/etc/shadow", "0100600", rootfs.blank_root_password)
    rootfs.install_overrides(
        image=output,
        group="tolino",
        replacements={
            "/etc/init.d/qemu-usb-network": ("etc/init.d/qemu-usb-network", "0100755"),
        },
    )

    def ssh_config(contents: str) -> str:
        contents, count = re.subn(
            r"(?m)^AuthorizedKeysFile\s+.*$",
            "AuthorizedKeysFile /etc/eink-ssh/authorized_keys",
            contents,
        )
        if count != 1:
            raise ValueError("Unrecognized Tolino SSH authorized-keys configuration")
        contents = re.sub(
            r"(?m)^#?PasswordAuthentication\s+.*$", "PasswordAuthentication no", contents
        )
        return contents

    def ssh_startup(contents: str) -> str:
        guard = "if [ -e /mnt/onboard/.kobo/ssh-enabled ] || [ -e /etc/dev-image ]; then"
        if contents.count(guard) != 1:
            raise ValueError("Unrecognized Tolino SSH enablement guard")
        return contents.replace(guard, "if [ -s /etc/eink-ssh/authorized_keys ]; then")

    def display_startup(contents: str) -> str:
        needle = "/usr/local/Kobo/pickel init"
        if contents.count(needle) != 1:
            raise ValueError("Unrecognized Tolino display initialization")
        # The update omits the physical panel's CFA calibration LUT. Select
        # the stock driver's built-in conversion for its ABGR32 framebuffer.
        return contents.replace(
            needle,
            needle
            + (
                "\n# QEMU: use uncalibrated built-in CFA conversion.\n"
                "printf 'NTX_SF\\n' > /sys/devices/platform/14000000.hwtcon/cfa_mode"
            ),
        )

    kobo_startup.patch_startup(output, "/etc/rc.local", "/etc/init.d/qemu-usb-network")
    if PROFILES[profile]["colour"]:
        rootfs.transform_file(output, "/etc/init.d/display-init.sh", "0100755", display_startup)
    rootfs.transform_file(output, "/etc/ssh/sshd_config", "0100600", ssh_config)
    rootfs.transform_file(output, "/etc/default/ssh", "0100644", ssh_startup)
    key = ensure_login_key()
    rootfs.run_many(
        output,
        [
            "mkdir /etc/eink-ssh",
            "set_inode_field /etc/eink-ssh mode 040700",
            "set_inode_field /etc/eink-ssh uid 0",
            "set_inode_field /etc/eink-ssh gid 0",
            f'write "{key}" /etc/eink-ssh/authorized_keys',
            "set_inode_field /etc/eink-ssh/authorized_keys mode 0100600",
            "set_inode_field /etc/eink-ssh/authorized_keys uid 0",
            "set_inode_field /etc/eink-ssh/authorized_keys gid 0",
        ],
        writable=True,
    )


def ntx_bin(payload: bytes) -> bytes:
    """Wrap an NTX payload in the stock 512-byte storage header."""
    header = bytearray(512)
    header[496:500] = b"\xff\xf5\xaf\xff"
    struct.pack_into("<I", header, 504, len(payload))
    return bytes(header) + payload


def hardware_config(*, profile: str) -> bytes:
    """Synthetic board identity using stock ntx_hwconfig enums."""
    payload = bytearray(110)
    payload[:16] = b"HW CONFIG v3.8\0" + bytes([77])
    fields = {
        4: 17,
        5: 11,  # MT8113T Wi-Fi / Bluetooth
        8: 3,
        12: 2,  # Capacitive touch; no auxiliary MCU
        13: 33,
        17: 2,  # Tolino branding; eMMC
        19: 2,
        20: 25,  # ext4, p10 system / p11 recovery
        27: 16,
        28: 1,
        29: 12,  # MT8113T, customer UI, LPDDR4
        32: 1,  # Frontlight present
        38: 4,
        44: 6,
        45: 2,
        46: 6,  # LM3630 lighting, BD71828 PMIC/RTC
    } | PROFILES[profile]["fields"]
    for field, value in fields.items():
        payload[16 + field] = value
    image = bytearray(4096)
    image[: 512 + len(payload)] = ntx_bin(payload)
    # Deliberately synthetic identity; no device-specific secret or calibration.
    serial = b"SN-TQEMU0000000001"
    image[2048 : 2048 + len(serial)] = serial
    return bytes(image)


def empty_ntx_firmware() -> bytes:
    """A complete NTX container with no factory calibration entries."""
    header = struct.pack("<10s36sH4B", b"{NTXFW-->", b"SYNTHETIC_EMPTY_EMULATOR", 0, 0, 0, 0, 0)
    return ntx_bin(header + b"<--NTXFW}\0")


def build_waveform(output: Path, *, profile: str) -> None:
    """Create the mounted HWTCON waveform fixture; no panel calibration."""
    waveform = bytearray(bellatrix_waveform.build_waveform("elipsa2e"))
    name = f"SYNTHETIC_{PROFILES[profile]['model'].upper().replace('-', '_')}_EMULATOR_ONLY"
    waveform[:0x50] = name.encode("ascii").ljust(0x50, b"\0")
    # The shared driver uses 0x72 for CFA (including GCC16/GLRC16) and 0x58
    # for monochrome panels; Elipsa's 0x59 has no entry in its mode table.
    waveform[0x50] = 0x72 if PROFILES[profile]["colour"] else 0x58
    ntx_waveform.write_partition(output, waveform, LAYOUT["waveform"][1] * 512)


def build(output: Path, artifacts: dict[str, Path], *, profile: str) -> None:
    if profile not in PROFILES:
        raise ValueError(f"unsupported Tolino image profile: {profile}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".tolino-prepared-", dir=output.parent) as temporary:
        directory = Path(temporary)
        prepared, waveform = directory / "rootfs.img", directory / "waveform.img"
        prepare_root(artifacts["rootfs"], prepared, profile=profile)
        build_waveform(waveform, profile=profile)
        with atomic_output(output) as staging, staging.open("w+b") as disk:
            disk.truncate(DISK_SIZE)
            layout = {GPT_NAMES.get(role, role): extent for role, extent in LAYOUT.items()}
            gpt.write_layout(
                disk,
                DISK_SIZE // 512,
                layout,
                namespace=PROFILES[profile]["model"],
                partition_guids={"system_a": ROOT_UUID},
            )
            sources = {
                "bootloader": artifacts["bootloader"],
                "boot_image": artifacts["boot_image"],
                "bl2": artifacts["bl2"],
                "tee": artifacts["tee"],
                "rootfs": prepared,
                "waveform": waveform,
                "hwcfg": hardware_config(profile=profile),
                "ntxfw": empty_ntx_firmware(),
            }
            for role, source in sources.items():
                write_payload(disk, LAYOUT[role], source)
            start, sectors = LAYOUT["userdata"]
            write_userstore(disk, start=start, end=start + sectors)
