"""Prepare the stock startup scripts shared by Kobo and Tolino firmware."""

import subprocess
from pathlib import Path

from . import rootfs


def recover_root(image: Path, *, force: bool = False) -> None:
    result = subprocess.run([rootfs.find_debugfs().with_name("e2fsck"),
                             "-fp" if force else "-p", image])
    if result.returncode not in (0, 1):
        raise ValueError(f"Could not recover the root filesystem: {image}")


def patch_startup(image: Path, script: str, *before: str, after: str = "") -> None:
    """Insert commands around the stock Hindenburg launch, in the order supplied."""
    launch = "/usr/local/Kobo/hindenburg &"

    def patch(contents: str) -> str:
        if contents.count(launch) != 1:
            raise ValueError(f"Expected one Hindenburg launch in {script}")
        commands = [line for line in before if line + "\n" not in contents]
        commands.append(launch)
        if after and after not in contents:
            commands.append(after.rstrip("\n"))
        return contents.replace(launch, "\n".join(commands))

    rootfs.transform_file(image, script, "0100755", patch)


def install_sideloaded(image: Path) -> str:
    script = "/etc/init.d/eink-sideloaded"
    rootfs.install_overrides(image, "kobo", {script: ("eink-sideloaded", "0100755")})
    return script


def prepare_usb_telnet(image: Path, *, sideloaded: bool = False, after: str = "") -> None:
    script = "/etc/init.d/qemu-usb-network"
    rootfs.install_overrides(image, "kobo-network", {script: ("qemu-usb-network", "0100755")})
    commands = [install_sideloaded(image)] if sideloaded else []
    commands.append(f"PLATFORM=$PLATFORM {script}")
    patch_startup(image, "/etc/init.d/rcS", *commands, after=after)
    rootfs.transform_file(image, "/etc/passwd", "0100644", rootfs.blank_root_password)
