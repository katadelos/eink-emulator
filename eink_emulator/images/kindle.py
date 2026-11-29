"""Prepare one writable rootfs and pass it to the Kindle's disk builder."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import addons, ao5, bellatrix, bellatrix3, imx6_mmc, kindle_gpt, mt8115, rootfs, yoshi

# Each builder owns the stock layout and guest startup for its boards.
BUILDERS = {
    "ao5": ao5.build,
    "bellatrix": bellatrix.build,
    "bellatrix3": bellatrix3.build,
    "mt8115": mt8115.build,
    "oasis-duet": imx6_mmc.build,
    "wario": imx6_mmc.build,
    "heisenberg": imx6_mmc.build,
    **dict.fromkeys(kindle_gpt.BOARDS, kindle_gpt.build),
    "tequila": yoshi.build,
    "celeste": yoshi.build,
    "whitney": yoshi.build,
}

ROOTFS_LIMITS = {
    "bellatrix": bellatrix.ROOTFS_SIZE,
    "jaeger": 512 * 1024**2,
    "stinger": 512 * 1024**2,
    "tequila": yoshi.ROOTFS_SIZE,
    "celeste": yoshi.ROOTFS_SIZE,
    "whitney": yoshi.ROOTFS_SIZE,
}


def build(
    output: Path,
    artifacts: dict[str, Path],
    *,
    definition: dict[str, Any],
    assemble: Callable[[Path, dict[str, Path], dict[str, Any], Path], None],
) -> None:
    builder = definition["builder"]
    with tempfile.TemporaryDirectory(prefix="kindle-rootfs-", dir=output.parent) as temporary:
        prepared = Path(temporary) / "rootfs.img"
        rootfs.copy_source(artifacts["rootfs"], prepared, maximum_size=ROOTFS_LIMITS.get(builder))
        if options := definition.get("addons"):
            addons.install(prepared, options)
        assemble(output, artifacts, definition, prepared)
