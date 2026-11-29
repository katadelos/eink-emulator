"""Read PocketBookUpdate containers and dispatch to the board's image family."""

from __future__ import annotations

import gzip
import shutil
import struct
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import BinaryIO, NamedTuple

from . import pocketbook, pocketbook_a13, pocketbook_b288, pocketbook_b300

FAMILIES = {
    model: family
    for family in (pocketbook, pocketbook_a13, pocketbook_b288, pocketbook_b300)
    for model in family.BOARDS
}
HEADER_SIZE = 1024


def unpack_container(package: Path, work: Path) -> Path:
    if zipfile.is_zipfile(package):
        with zipfile.ZipFile(package) as archive:
            members = [entry for entry in archive.infolist() if not entry.is_dir()
                       and Path(entry.filename).name.upper() == "SWUPDATE.BIN"]
            if len(members) != 1:
                raise ValueError("PocketBook update ZIP must contain one SWUPDATE.BIN")
            package = work / "SWUPDATE.BIN"
            with archive.open(members[0]) as source, package.open("wb") as target:
                shutil.copyfileobj(source, target)
    with package.open("rb") as source:
        if source.read(2) != b"\x1f\x8b":
            return package
    expanded = work / "update.bin"
    with gzip.open(package, "rb") as source, expanded.open("wb") as target:
        shutil.copyfileobj(source, target)
    return expanded


class Section(NamedTuple):
    tag: int
    offset: int
    size: int


def read_sections(source: BinaryIO, length: int, model: str, board_id: bytes) -> list[Section]:
    header = source.read(HEADER_SIZE)
    if len(header) != HEADER_SIZE or header[:16] != b"PocketBookUpdate":
        raise ValueError("PocketBook update has an invalid header")
    if (header[16:36].split(b"\0", 1)[0] != board_id or
            model == "pocketbook-512" and header[36:48].split(b"\0", 1)[0] != b"D512.15.7"):
        raise ValueError(f"PocketBook update is not for {model}")
    sections = []
    for tag, _, relative, size in struct.iter_unpack("<4I", header[0x100:]):
        if not tag:
            break
        offset = HEADER_SIZE + relative
        if not size or offset + size > length:
            raise ValueError("PocketBook update section lies outside its container")
        sections.append(Section(tag, offset, size))
    else:
        raise ValueError("PocketBook update section table has no terminator")
    ordered = sorted(sections, key=lambda section: section.offset)
    if any(left.offset + left.size > right.offset for left, right in zip(ordered, ordered[1:])):
        raise ValueError("PocketBook update contains overlapping sections")
    return sections


class SectionReader:
    """Bound reads to one payload, including gzip's reads past the final member."""

    def __init__(self, source: BinaryIO, section: Section):
        source.seek(section.offset)
        self.source = source
        self.remaining = section.size

    def read(self, size: int = -1) -> bytes:
        count = self.remaining if size < 0 else min(size, self.remaining)
        data = self.source.read(count)
        if count and not data:
            raise ValueError("PocketBook update has a truncated payload")
        self.remaining -= len(data)
        return data


def import_update(package: Path, destination: Path, *, model: str) -> dict[str, Path]:
    family = FAMILIES[model]
    board = family.BOARDS[model]
    if not package.is_file():
        raise ValueError(f"firmware package does not exist: {package}")
    if destination.exists():
        raise ValueError(f"firmware destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{model}-import-", dir=destination.parent) as temporary:
        work = Path(temporary)
        try:
            container = unpack_container(package, work)
        except zipfile.BadZipFile as error:
            raise ValueError(f"{package}: invalid PocketBook update ZIP: {error}") from error
        prepared = work / "prepared"
        prepared.mkdir()
        installed = {}
        with container.open("rb") as source:
            sections = read_sections(source, container.stat().st_size, model, board.update_model)
            for stage, section in enumerate(sections):
                source.seek(section.offset)
                if family is pocketbook and section.tag == ord("@") and stage in board.logo_sources:
                    try:
                        installed.update(pocketbook.extract_logos(
                            source.read(section.size), prepared, board.logo_sources[stage], board,
                        ))
                    except (tarfile.TarError, KeyError) as error:
                        raise ValueError(f"{model}: invalid logo archive in update stage {stage}: {error}") from error
                if section.tag not in family.IMPORT_FILES:
                    continue
                role, name = family.IMPORT_FILES[section.tag]
                if role in installed:
                    raise ValueError(f"PocketBook update repeats its {role} payload")
                compressed = family is not pocketbook and section.size >= 2 and source.read(2) == b"\x1f\x8b"
                reader = SectionReader(source, section)
                installed[role] = prepared / name
                with installed[role].open("wb") as target:
                    if compressed:
                        with gzip.GzipFile(fileobj=reader, mode="rb") as expanded:
                            shutil.copyfileobj(expanded, target)
                    else:
                        shutil.copyfileobj(reader, target)
        missing = {role for role, _ in family.IMPORT_FILES.values()} - installed.keys()
        if missing:
            raise ValueError(f"PocketBook update is missing: {', '.join(sorted(missing))}")
        family.validate_firmware(installed, model=model)
        prepared.replace(destination)
    return {role: destination / path.name for role, path in installed.items()}
