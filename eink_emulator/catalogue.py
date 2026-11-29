"""Device catalogue lookup and hardware profile selection."""

from __future__ import annotations

import json
from typing import Any

from .workspace import ROOT

CATALOGUE = ROOT / "models.json"


def load_catalogue() -> dict[str, dict[str, Any]]:
    try:
        value = json.loads(CATALOGUE.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"cannot read model catalogue: {error}")
    if not isinstance(value, dict):
        raise ValueError("model catalogue must contain an object")
    return value


def model_definition(name: str) -> dict[str, Any]:
    catalogue = load_catalogue()
    try:
        return catalogue[name]
    except KeyError:
        raise ValueError(f"unknown model '{name}' (choose from: {', '.join(sorted(catalogue))})")


def parse_profile(value: str | None, definition: dict[str, Any]) -> str | None:
    supported = definition.get("device_profiles", [])
    if not supported:
        if value:
            raise ValueError("--profile is not supported by this model")
        return None
    if not value:
        raise ValueError(
            "--profile is required for this model (choose from: " + ", ".join(supported) + ")"
        )
    if value not in supported:
        raise ValueError(f"unsupported profile '{value}' (choose from: {', '.join(supported)})")
    return value
