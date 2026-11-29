"""Select a catalogue model's disk builder and the inputs to its base image."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from . import (
    elipsa2e,
    forma,
    kindle,
    kobo,
    kobo_sd,
    pocketbook_update,
    remarkable,
    remarkablepp,
    tolino,
)


@dataclass(frozen=True)
class ImageBuilder:
    build: Callable[[Path, dict[str, Path]], None]
    sources: tuple[str, ...]
    overrides: tuple[str, ...] = ()
    additions: tuple[str, ...] = ()


MT8113_SOURCES = ("mt8113", "kobo_startup", "fat", "bellatrix_waveform", "ntx_waveform")


def image_builder(model: str, definition: dict[str, Any]) -> ImageBuilder:
    key = definition["builder"]
    sideloaded = definition.get("sideloaded", False)
    if sideloaded and not definition.get("supports_sideloaded"):
        raise ValueError(f"--sideloaded is not supported by {model}")
    sideload_hooks = ("kobo",) if sideloaded else ()

    if key in kindle.BUILDERS:
        return ImageBuilder(
            partial(kindle.build, definition=definition, assemble=kindle.BUILDERS[key]),
            (
                "kindle*",
                "addons",
                "ao5",
                "bellatrix*",
                "imx6_mmc",
                "mt8115",
                "scribe_waveform*",
                "yoshi",
                "fat",
                "gpt",
            ),
            ("kindle", "network", *definition.get("rootfs_overrides", [key])),
            ("kindle", "dropbear", "ssh"),
        )
    if key in pocketbook_update.FAMILIES:
        family = pocketbook_update.FAMILIES[key]
        return ImageBuilder(partial(family.build, model=model), ("pocketbook*", "fat", "gpt"))
    if key == "disk-copy":
        return ImageBuilder(kobo.build, ("kobo", "kobo_startup"), ("kobo-network",))
    if key == "kobo-sd":
        return ImageBuilder(
            partial(kobo_sd.build, model=model, sideloaded=sideloaded),
            ("kobo_sd", "kobo_startup", "fat"),
            ("kobo-network", *sideload_hooks),
        )
    if key == "forma":
        return ImageBuilder(
            partial(forma.build, sideloaded=sideloaded),
            ("forma", "kobo_startup", "fat"),
            ("kobo-network", *sideload_hooks),
        )
    if key == "elipsa2e":
        return ImageBuilder(
            partial(elipsa2e.build, sideloaded=sideloaded),
            ("elipsa2e", *MT8113_SOURCES),
            ("elipsa2e", *sideload_hooks),
        )
    if key == "tolino":
        return ImageBuilder(
            partial(tolino.build, profile=definition["image_profile"]),
            ("tolino", "gpt", *MT8113_SOURCES),
            ("tolino",),
        )
    if key in {"remarkable1", "remarkable2"}:
        return ImageBuilder(partial(remarkable.build, model=key), ("remarkable",))
    if key == "remarkablepp":
        return ImageBuilder(remarkablepp.build, ("remarkablepp", "gpt"))
    raise ValueError(f"unknown image builder: {key}")
