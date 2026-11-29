"""Select the image builder for a catalogue model."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import elipsa2e, forma, kindle, kobo, kobo_sd, pocketbook_update, remarkable, remarkablepp, tolino


def build_raw_image(model: str, definition: dict[str, Any], artifacts: dict[str, Path], output: Path) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    builder = definition["builder"]
    if model.startswith("kindle-"):
        kindle.build(output, artifacts, definition)
    elif model in kobo_sd.BOARDS:
        kobo_sd.build(output, artifacts, model=model, sideloaded=definition.get("sideloaded", False))
    elif builder == "disk-copy":
        kobo.build(artifacts["disk"], output)
    elif builder == "forma":
        forma.build(output, artifacts, sideloaded=definition.get("sideloaded", False))
    elif builder == "elipsa2e":
        elipsa2e.build(output, artifacts, sideloaded=definition.get("sideloaded", False))
    elif builder == "tolino":
        tolino.build(output, artifacts, profile=definition["image_profile"])
    elif model in pocketbook_update.FAMILIES:
        pocketbook_update.FAMILIES[model].build(output, artifacts, model=model)
    elif builder in {"remarkable1", "remarkable2"}:
        remarkable.build(output, artifacts, model=builder)
    elif builder == "remarkablepp":
        remarkablepp.build(output, artifacts)
    else:
        raise ValueError(f"unknown image builder: {builder}")
    return output
