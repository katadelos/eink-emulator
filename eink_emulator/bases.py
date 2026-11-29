"""Fingerprint image inputs and build shared, read-only base disks."""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .images import addons, build_raw_image
from .qemu import QEMU_IMG, qemu_system, require_qemu_tools
from .ssh import ensure_login_key
from .storage import base_families, write_base, write_json
from .workspace import BASES_ROOT, BUILD_ROOT, ROOT

# Modules used only by one family. Unlisted and newly added helpers are
# shared inputs, so extracting a helper cannot silently leave a stale base.
FAMILY_MODULES = {
    "kindle": {"addons", "ao5", "bellatrix", "bellatrix3", "imx6_mmc", "kindle", "kindle_gpt",
               "mt8115", "scribe_waveform", "scribe_waveform_partition", "yoshi"},
    "kobo": {"elipsa2e", "forma", "kobo", "kobo_sd"},
    "pocketbook": {"pocketbook", "pocketbook_a13", "pocketbook_b288", "pocketbook_b300", "pocketbook_update",
                   "pocketbook_firmware", "pocketbook_sunxi"},
    "remarkable": {"remarkable", "remarkablepp"},
    "tolino": {"tolino"},
}


def builder_inputs(model: str, definition: dict[str, Any]) -> Iterator[Path]:
    family = model.split("-", 1)[0]
    other_modules = set().union(*(modules for name, modules in FAMILY_MODULES.items() if name != family))
    library = ROOT / "eink_emulator" / "images"
    for path in library.rglob("*.py"):
        top = Path(path.relative_to(library).parts[0]).stem
        if top not in other_modules:
            yield path

    groups = set(definition.get("rootfs_overrides", [definition["builder"]]))
    if family == "kindle":
        groups.update(("kindle", "network"))
    elif family == "kobo" and definition["builder"] != "elipsa2e":
        groups.add("kobo-network")
    if definition.get("sideloaded"):
        groups.add("kobo")
    directories = [ROOT / "guest-overrides" / group for group in groups]
    if family == "kindle":
        directories.extend(ROOT / "guest-additions" / group for group in ("kindle", "dropbear", "ssh"))
    for directory in directories:
        for path in directory.rglob("*"):
            if (path.is_file() and path.suffix.lower() != ".md" and path.name != "LICENSE"
                    and not path.is_relative_to(addons.DOWNLOADS)):
                yield path
    if definition["network"].get("usb", {}).get("service") == "ssh":
        yield ROOT / "eink_emulator" / "ssh.py"


def fingerprint_image(model: str, definition: dict[str, Any], artifacts: dict[str, Path]) -> str:
    digest = hashlib.sha256(json.dumps(definition, sort_keys=True).encode())
    for path in sorted(builder_inputs(model, definition)):
        digest.update(str(path.relative_to(ROOT)).encode())
        digest.update(path.read_bytes())
    for role, path in sorted(artifacts.items()):
        digest.update(role.encode())
        digest.update(path.name.encode())
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(8 * 1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def ensure_base(model: str, definition: dict[str, Any], artifacts: dict[str, Path]) -> tuple[Path, str]:
    if definition["network"].get("usb", {}).get("service") == "ssh":
        artifacts = artifacts | {"ssh_authorized_keys": ensure_login_key()}
    fingerprint = fingerprint_image(model, definition, artifacts)
    base = BASES_ROOT / f"{model}-{fingerprint[:16]}.qcow2"
    metadata = base.with_suffix(".json")
    require_qemu_tools(qemu_system(definition))
    if base.is_file() and metadata.is_file():
        return base, fingerprint

    BASES_ROOT.mkdir(parents=True, exist_ok=True)
    staging_root = BUILD_ROOT / "tmp"
    staging_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"{model}-", dir=staging_root) as temporary:
        raw = Path(temporary) / "disk.raw"
        source = build_raw_image(model, definition, artifacts, raw)
        families = base_families(ROOT, QEMU_IMG, model=model)
        parents = families.get((model, source.stat().st_size), [])
        write_base(QEMU_IMG, source, "raw", base, backing=parents[0] if parents else None)
    write_json(metadata, {
        "created": datetime.now(timezone.utc).isoformat(),
        "firmware": {role: path.name for role, path in sorted(artifacts.items())},
        "fingerprint": fingerprint,
        "format": "qcow2",
        "model": model,
    })
    return base, fingerprint
