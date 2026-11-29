"""Create, reset and delete persistent machine overlays."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .bases import ensure_base
from .catalogue import parse_profile
from .firmware import firmware_for, install_version
from .images import image_builder
from .launch import RuntimePaths
from .qemu import QEMU_IMG
from .qmp import qmp_status
from .storage import (
    Machine,
    create_overlay,
    image_references,
    machine_directory,
    open_files,
    read_machine,
    unused_bases,
    write_json,
)
from .workspace import MACHINES_ROOT, ROOT


def create_machine(
    name: str, model: str, definition: dict[str, Any], *, profile: str | None, firmware: str | None
) -> Machine:
    profile = parse_profile(profile, definition)
    target = machine_directory(name)
    if target.exists():
        raise ValueError(f"machine already exists: {name}")
    builder = image_builder(model, definition)
    if firmware:
        version, artifacts = install_version(model, definition, firmware)
    else:
        version, artifacts = None, firmware_for(model, definition)
    base, fingerprint = ensure_base(model, definition, artifacts, builder)

    MACHINES_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{name}-", dir=MACHINES_ROOT) as staging:
        temporary = Path(staging)
        disk = temporary / "disk.qcow2"
        create_overlay(QEMU_IMG, disk, base)
        manifest = {
            "base": str(base.relative_to(ROOT)),
            "created": datetime.now(timezone.utc).isoformat(),
            "firmware_fingerprint": fingerprint,
            "format": 1,
            "model": model,
            "name": name,
        }
        if addons := definition.get("addons"):
            manifest["addons"] = addons
        if profile:
            manifest["profile"] = profile
        if version:
            manifest["firmware_version"] = version
        write_json(temporary / "machine.json", manifest)
        temporary.replace(target)
    return read_machine(name)


def check_machine_files(machine: Machine, *, excluding: Path, files: list[Path]) -> set[Path]:
    """Check the files being replaced or removed and return the other disks' references."""
    name = machine.directory.name
    socket = RuntimePaths.for_machine(machine.directory).qmp
    if socket.exists() and qmp_status(socket) is not None:
        raise ValueError(f"machine is still running: {name}")
    references = image_references(ROOT, QEMU_IMG, excluding=excluding)
    if any(path.resolve() in references for path in files):
        raise ValueError(f"another disk depends on machine {name}")
    if open_files(files):
        raise ValueError(f"machine files are still in use: {name}")
    return references


def delete_machine(machine: Machine, *, dry_run: bool) -> list[Path]:
    directory = machine.directory
    if directory.is_symlink():
        raise ValueError(f"refusing to delete a symlinked machine directory: {directory}")
    files = [path for path in directory.rglob("*") if path.is_file()]
    references = check_machine_files(machine, excluding=directory.resolve(), files=files)
    bases = unused_bases(ROOT, references)
    if not dry_run:
        shutil.rmtree(directory)
    return bases


def reset_machine(machine: Machine, *, dry_run: bool) -> None:
    disk = machine.disk
    if machine.directory.is_symlink() or disk.is_symlink():
        raise ValueError(
            f"refusing to reset a symlinked machine directory or disk: {machine.directory.name}"
        )
    if not disk.is_file():
        raise ValueError(f"machine disk is missing: {disk}")
    base = ROOT / machine.base
    if not base.is_file():
        raise ValueError(f"machine base is missing: {base}")
    if not QEMU_IMG.is_file():
        raise ValueError("QEMU image tool is not built; run eink build")
    # A snapshot inside this machine can still depend on the overlay.
    check_machine_files(machine, excluding=disk, files=[disk])
    subprocess.run(
        [str(QEMU_IMG), "info", "--backing-chain", str(base)], check=True, stdout=subprocess.DEVNULL
    )
    if dry_run:
        return

    fd, name = tempfile.mkstemp(prefix=".reset-", suffix=".qcow2", dir=machine.directory)
    os.close(fd)
    temporary = Path(name)
    try:
        create_overlay(QEMU_IMG, temporary, base)
        subprocess.run([str(QEMU_IMG), "check", "-q", "-f", "qcow2", str(temporary)], check=True)
        if open_files([disk]):
            raise ValueError(f"machine disk is still in use: {machine.directory.name}")
        temporary.replace(disk)
    finally:
        temporary.unlink(missing_ok=True)
