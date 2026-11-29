"""Stock MT8113 boot-area geometry, in 512-byte sectors and firmware role order."""


def partitions(disk_size: int, rootfs_size: int) -> dict[str, tuple[int, int]]:
    root_start = 198656
    root_sectors = rootfs_size // 512
    user_start = root_start + 2 * root_sectors
    return {
        "bl2": (1024, 1024),
        "bootloader": (2048, 2048),
        "nvram": (36864, 2048),
        "boot_image": (38912, 65536),
        "tee": (104448, 8192),
        "hwcfg": (112640, 2048),
        "ntxfw": (114688, 2048),
        "waveform": (116736, 20480),
        "vendor": (137216, 40960),
        "rootfs": (root_start, root_sectors),
        "recoveryfs": (root_start + root_sectors, root_sectors),
        "userdata": (user_start, disk_size // 512 - 33 - user_start),
    }
