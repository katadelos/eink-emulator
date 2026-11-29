"""Fingerprint image inputs and build shared, read-only base disks."""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .images import ImageBuilder, addons
from .qemu import QEMU_IMG, qemu_system, require_qemu_tools
from .ssh import ensure_login_key
from .storage import base_families, write_base, write_json
from .workspace import BASES_ROOT, BUILD_ROOT, ROOT


def builder_inputs(builder: ImageBuilder) -> Iterator[Path]:
    library = ROOT / "eink_emulator" / "images"
    for name in ("__init__", "common", "rootfs", *builder.sources):
        yield from library.glob(f"{name}.py")

    directories = [ROOT / "guest-overrides" / group for group in builder.overrides]
    directories.extend(ROOT / "guest-additions" / group for group in builder.additions)
    for directory in directories:
        for path in directory.rglob("*"):
            if (
                path.is_file()
                and path.suffix.lower() != ".md"
                and path.name != "LICENSE"
                and not path.is_relative_to(addons.DOWNLOADS)
            ):
                yield path


def fingerprint_image(
    builder: ImageBuilder, definition: dict[str, Any], artifacts: dict[str, Path]
) -> str:
    digest = hashlib.sha256(json.dumps(definition, sort_keys=True).encode())
    inputs = set(builder_inputs(builder))
    if "ssh_authorized_keys" in artifacts:
        inputs.add(ROOT / "eink_emulator" / "ssh.py")
    for path in sorted(inputs):
        digest.update(str(path.relative_to(ROOT)).encode())
        digest.update(path.read_bytes())
    for role, path in sorted(artifacts.items()):
        digest.update(role.encode())
        digest.update(path.name.encode())
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(8 * 1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def ensure_base(
    model: str, definition: dict[str, Any], artifacts: dict[str, Path], builder: ImageBuilder
) -> tuple[Path, str]:
    if definition["network"].get("usb", {}).get("service") == "ssh":
        artifacts = artifacts | {"ssh_authorized_keys": ensure_login_key()}
    fingerprint = fingerprint_image(builder, definition, artifacts)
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
        builder.build(raw, artifacts)
        families = base_families(ROOT, QEMU_IMG, model=model)
        parents = families.get((model, raw.stat().st_size), [])
        write_base(QEMU_IMG, raw, "raw", base, backing=parents[0] if parents else None)
    write_json(
        metadata,
        {
            "created": datetime.now(timezone.utc).isoformat(),
            "firmware": {role: path.name for role, path in sorted(artifacts.items())},
            "fingerprint": fingerprint,
            "format": "qcow2",
            "model": model,
        },
    )
    return base, fingerprint
