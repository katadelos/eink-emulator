"""Display the model catalogue, firmware, saved machines and disk usage."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from .catalogue import load_catalogue, model_definition
from .firmware import firmware_source, installed_versions, inventory
from .qemu import QEMU_IMG
from .storage import disk_info, read_machine
from .workspace import BASES_ROOT, FIRMWARE_ROOT, MACHINES_ROOT, ROOT


def human_size(size: int | None) -> str:
    if size is None:
        return "-"
    value = float(size)
    for suffix in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or suffix == "TiB":
            return f"{value:.0f}{suffix}" if suffix == "B" else f"{value:.1f}{suffix}"
        value /= 1024
    return str(size)


def allocated_size(path: Path) -> int:
    return path.stat().st_blocks * 512


def image_info(path: Path) -> tuple[int | None, str]:
    if not QEMU_IMG.is_file():
        return None, "-"
    try:
        value = disk_info(QEMU_IMG, path)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None, "?"
    return value.get("virtual-size"), Path(value.get("backing-filename") or "-").name


def print_table(headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> None:
    widths = [max(map(len, column)) for column in zip(headers, *rows)]
    rule = tuple("-" * width for width in widths)
    for row in (headers, rule, *rows):
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)))


def machines(_: argparse.Namespace) -> None:
    rows: list[tuple[str, ...]] = []
    for directory in sorted(path for path in MACHINES_ROOT.glob("[!.]*") if path.is_dir()):
        try:
            machine = read_machine(directory.name)
            state = (
                "ready"
                if machine.disk.is_file() and (ROOT / machine.base).is_file()
                else "incomplete"
            )
            allocated = human_size(allocated_size(machine.disk)) if machine.disk.is_file() else "-"
            rows.append(
                (
                    directory.name,
                    machine.model,
                    machine.firmware_version or "-",
                    state,
                    allocated,
                    machine.created[:10],
                )
            )
        except (OSError, ValueError):
            rows.append((directory.name, "?", "-", "invalid", "-", "-"))
    if rows:
        print_table(("NAME", "MODEL", "FIRMWARE", "STATE", "OVERLAY", "CREATED"), rows)
    else:
        print("No machines. Create one with: eink create NAME --model MODEL")
    print_storage_summary()


def print_storage_summary() -> None:
    totals = {"overlays": 0, "bases": 0, "other": 0}
    seen: set[tuple[int, int]] = set()
    for directory in (BASES_ROOT, MACHINES_ROOT):
        for path in directory.rglob("*"):
            if not path.is_file():
                continue
            stat = path.stat()
            identity = (stat.st_dev, stat.st_ino)
            if identity in seen:
                continue
            seen.add(identity)
            group = "other"
            if path.parent == BASES_ROOT and path.suffix == ".qcow2":
                group = "bases"
            elif path.name == "disk.qcow2" and path.parent.parent == MACHINES_ROOT:
                group = "overlays"
            totals[group] += stat.st_blocks * 512
    print(
        f"\nMachine overlays: {human_size(totals['overlays'])}; "
        f"shared bases: {human_size(totals['bases'])}; "
        f"other machine/image files: {human_size(totals['other'])}."
    )
    print(
        f"Total allocated: {human_size(sum(totals.values()))} "
        "(shared bases counted once; excludes imported firmware and build files)."
    )


def images(args: argparse.Namespace) -> None:
    if args.dry_run:
        raise SystemExit("--dry-run requires --prune or --compact")
    paths = sorted(BASES_ROOT.glob("*.qcow2")) + sorted(MACHINES_ROOT.glob("*/disk.qcow2"))
    rows: list[tuple[str, ...]] = []
    for path in paths:
        virtual, backing = image_info(path)
        rows.append(
            (
                str(path.relative_to(ROOT)),
                human_size(virtual),
                human_size(allocated_size(path)),
                backing,
            )
        )
    if rows:
        print_table(("IMAGE", "VIRTUAL", "ALLOCATED", "BACKING"), rows)
    else:
        print("No generated images.")
    print_storage_summary()


def models(_: argparse.Namespace) -> None:
    rows = [
        (
            name,
            value["description"],
            " | ".join(value.get("device_profiles", [])) or "-",
        )
        for name, value in sorted(load_catalogue().items())
    ]
    print_table(("MODEL", "DEVICE", "PROFILES"), rows)


def firmware(_: argparse.Namespace) -> None:
    rows: list[tuple[str, ...]] = []
    catalogue = load_catalogue()
    for model, definition in sorted(catalogue.items()):
        directory = FIRMWARE_ROOT / model
        for item in inventory(definition, directory):
            expected = " | ".join(str(path.relative_to(ROOT)) for path in item.candidates)
            rows.append(
                (
                    model,
                    item.role,
                    "required" if item.required else "optional",
                    item.status,
                    expected,
                )
            )
    print_table(("MODEL", "ARTIFACT", "NEED", "STATUS", "PATH"), rows)
    downloaded = [
        (directory.parent.name, directory.name, status, str(directory.relative_to(ROOT)))
        for model, definition in sorted(catalogue.items())
        for directory, status in installed_versions(model, definition).items()
    ]
    if downloaded:
        print("\nDownloaded firmware versions (use with create --firmware VERSION):")
        print_table(("MODEL", "VERSION", "STATUS", "PATH"), downloaded)


def versions(args: argparse.Namespace) -> None:
    definition = model_definition(args.model)
    source = firmware_source(args.model, definition)
    available = source.releases()
    installed = {
        path.name: status for path, status in installed_versions(args.model, definition).items()
    }
    rows = [
        (
            release.version,
            str(release.code),
            release.uploaded or "-",
            installed.get(release.version, "-"),
        )
        for release in reversed(available)
    ]
    if rows:
        print_table(("VERSION", "BUILD", "RELEASED", "STATUS"), rows)
    else:
        print(f"{source.name} lists no firmware for {args.model}.")
    for version in sorted(installed.keys() - {release.version for release in available}):
        print(f"{version}: {installed[version]}, no longer listed by {source.name}")
