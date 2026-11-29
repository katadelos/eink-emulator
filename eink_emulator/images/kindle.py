"""Prepare one writable Kindle rootfs and assemble the board's disk."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from . import addons, ao5, bellatrix, bellatrix3, imx6_mmc, kt4, mt8115, oasis, rex, rootfs, tequila, yoshi


def build(output: Path, artifacts: dict[str, Path], definition: dict[str, Any]) -> None:
    builder = definition["builder"]
    board = definition.get("machine_properties", {}).get("board")
    original = artifacts["rootfs"]
    limits = {
        "bellatrix": bellatrix.ROOTFS_SIZE, "jaeger": 512 * 1024**2,
        "stinger": 512 * 1024**2, "celeste": yoshi.ROOTFS_SIZE, "whitney": yoshi.ROOTFS_SIZE,
    }
    with tempfile.TemporaryDirectory(prefix="kindle-rootfs-", dir=output.parent) as temporary:
        prepared = Path(temporary) / "rootfs.img"
        rootfs.copy_source(original, prepared, maximum_size=limits.get(builder))
        if options := definition.get("addons"):
            addons.install(prepared, options)

        if builder == "bellatrix":
            rootfs.prepare_bellatrix(prepared, board=board)
            bellatrix.build(output, board=board, boot_image=artifacts["boot_image"],
                            rootfs_image=prepared,
                            userstore_format="vfat" if board in {"cava", "malbec"} else "ext4")
        elif builder == "bellatrix3":
            bellatrix3.build(output, board=board, boot_image=artifacts["boot_image"],
                             original_rootfs=original, prepared_rootfs=prepared)
        elif builder == "ao5":
            ao5.build(output, board=board, boot_image=artifacts["boot_image"],
                      original_rootfs=original, prepared_rootfs=prepared)
        elif builder == "mt8115":
            mt8115.build(output, platform=definition["image_platform"], boot_image=artifacts["boot_image"],
                         firmware_image=artifacts["aux_firmware"], original_rootfs=original, prepared_root=prepared)
        elif builder in {"wario", "heisenberg"}:
            rootfs.prepare_wario_heisenberg(prepared, group=builder)
            imx6_mmc.build(output, artifacts["kernel"], prepared,
                           layout=definition.get("wario_layout", builder),
                           diagnostics_kernel=artifacts.get("diagnostics_kernel"),
                           diagnostics=artifacts.get("diagnostics"))
        elif builder in {"jaeger", "stinger"}:
            rootfs.prepare_jaeger_stinger(prepared)
            if builder == "jaeger":
                kt4.build(output, boot_image=artifacts["boot_image"], rootfs_image=prepared)
            else:
                oasis.build_zelda(output, boot_image=artifacts["boot_image"], rootfs=prepared)
        elif builder in {"oasis-duet", "oasis-zelda"}:
            rootfs.prepare_oasis(prepared)
            if builder == "oasis-duet":
                imx6_mmc.build(output, artifacts["kernel"], prepared, layout="duet")
            else:
                oasis.build_zelda(output, boot_image=artifacts["boot_image"], rootfs=prepared)
        elif builder in {"celeste", "whitney"}:
            rootfs.prepare_yoshi_touch(prepared, group=builder)
            yoshi.build_touch_image(output, artifacts["kernel"], prepared)
        elif builder == "tequila":
            rootfs.prepare_tequila(prepared)
            tequila.build(output, artifacts["kernel"], prepared)
        elif builder == "rex":
            rootfs.prepare_rex(prepared)
            rex.build(output, boot_image=artifacts["boot_image"], rootfs_image=prepared)
        else:
            raise ValueError(f"unknown Kindle image builder: {builder}")
