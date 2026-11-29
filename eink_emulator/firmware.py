"""Import vendor firmware packages into the local firmware catalogue."""

from __future__ import annotations

import gzip
import urllib.parse
import shutil
import struct
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from . import ftvdb, kobo
from .catalogue import load_catalogue
from .images import pocketbook_update, remarkable, tolino
from .workspace import DOWNLOADS_ROOT, FIRMWARE_ROOT, ROOT, VERSIONS_ROOT


def carve_ao5_dump(
    package: Path, destination: Path, *, rootfs_size: int,
    rootfs_package: str, quickboot: bool = False,
) -> None:
    """Extract stock Amaro/Julep images without importing device data."""
    def fit(data: bytes, offset: int = 0) -> bytes:
        if len(data) < offset + 40:
            raise ValueError("missing FIT header")
        magic, size = struct.unpack_from(">II", data, offset)
        if magic != 0xD00DFEED or not 40 <= size <= len(data) - offset:
            raise ValueError("invalid FIT extent")
        return data[offset:offset + size]

    if destination.exists():
        raise SystemExit(f"firmware destination already exists: {destination}")
    required = {"0boot0.img", "p1.img", "p8.img"}
    if quickboot:
        required.add("0boot1.img")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=f".{destination.name}-import-", dir=destination.parent,
    ) as temporary:
        prepared = Path(temporary) / "prepared"
        prepared.mkdir()
        seen = set()
        with tarfile.open(package, "r|*") as archive:
            for member in archive:
                name = PurePosixPath(member.name).as_posix()
                if name not in required:
                    continue
                if name in seen or not member.isfile():
                    raise ValueError(f"duplicate or non-file partition: {name}")
                seen.add(name)
                with archive.extractfile(member) as source:
                    if name == "p8.img":
                        if member.size != rootfs_size:
                            raise ValueError(f"{name} must be {rootfs_size // 1024**2} MiB")
                        with (prepared / "rootfs.img").open("wb") as output:
                            shutil.copyfileobj(source, output, 8 * 1024**2)
                    elif name == "p1.img":
                        (prepared / "boot.img").write_bytes(fit(source.read()))
                    elif name == "0boot1.img":
                        (prepared / "quickboot.img").write_bytes(fit(source.read(), 0x80000))
                    else:
                        boot = source.read()
                        # MTK eMMC header, signed BL2, and the two inline FITs.
                        if boot[:9] != b"EMMC_BOOT" or len(boot) < 183296:
                            raise ValueError("unrecognized AO5 boot area")
                        (prepared / "bl2.img").write_bytes(boot[:183296])
                        (prepared / "u-boot.bin").write_bytes(fit(boot, 0x80000))
                        (prepared / "tee.img").write_bytes(fit(boot, 0x180000))
        missing = required - seen
        if missing:
            raise ValueError("missing partitions: " + ", ".join(sorted(missing)))
        validate_rootfs_package(prepared / "rootfs.img", rootfs_package)
        prepared.replace(destination)


def import_recovery(
    *,
    package: Path,
    destination: Path,
    definition: dict[str, Any],
) -> dict[str, Path]:
    """Extract and atomically install a model's Kindle recovery artifacts."""
    kindletool = shutil.which("kindletool")
    if not kindletool:
        raise SystemExit("kindletool is required to import Kindle recovery firmware")
    if not package.is_file():
        raise SystemExit(f"firmware package does not exist: {package}")
    if destination.exists():
        raise SystemExit(f"firmware destination already exists: {destination}")

    import_spec = definition.get("recovery_import")
    if not isinstance(import_spec, dict):
        raise SystemExit("this model does not support recovery-package import")

    required = definition.get("firmware", {})
    rootfs_extract = definition.get("rootfs_extract", {})
    if set(import_spec) & set(rootfs_extract):
        raise SystemExit("recovery and rootfs extraction roles overlap")
    if set(import_spec) | set(rootfs_extract) != set(required):
        raise SystemExit("recovery import does not provide every required artifact")
    for role, candidates in required.items():
        if not isinstance(candidates, list) or len(candidates) != 1:
            raise SystemExit(f"recovery import requires one output name for {role}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=f".{destination.name}-import-", dir=destination.parent
    ) as temporary:
        workspace = Path(temporary)
        extracted = workspace / "extracted"
        prepared = workspace / "prepared"
        extracted.mkdir()
        prepared.mkdir()

        subprocess.run(
            [kindletool, "extract", str(package), str(extracted)],
            check=True,
        )

        installed: dict[str, Path] = {}
        for role, relative_source in import_spec.items():
            source = extracted / relative_source
            if not source.is_file():
                raise SystemExit(
                    f"recovery package is missing {role}: {relative_source}"
                )
            output_name = required[role][0]
            output = prepared / output_name
            output.parent.mkdir(parents=True, exist_ok=True)
            if source.suffix == ".gz" and output.suffix != ".gz":
                with gzip.open(source, "rb") as compressed, output.open("wb") as target:
                    shutil.copyfileobj(compressed, target)
            else:
                shutil.copy2(source, output)
            installed[role] = destination / output_name

        if rootfs_extract:
            extract_rootfs_firmware(prepared, definition)
            installed.update({
                role: destination / required[role][0] for role in rootfs_extract
            })

        if expected_package := definition.get("rootfs_package"):
            validate_rootfs_package(prepared / required["rootfs"][0], expected_package)

        prepared.replace(destination)
    return installed


def validate_rootfs_package(image: Path, expected: str) -> None:
    """Distinguish retail boards that share a recovery platform directory."""
    from .images.rootfs import run

    with tempfile.TemporaryDirectory(prefix="eink-firmware-identity-") as temporary:
        version = Path(temporary) / "version.txt"
        run(image, f"dump /etc/version.txt {version}")
        if not version.is_file() or expected not in version.read_text().splitlines():
            raise SystemExit(f"firmware rootfs does not identify the selected board ({expected})")


def extract_rootfs_firmware(directory: Path, definition: dict[str, Any]) -> None:
    """Read peripheral images without modifying the AVB-protected rootfs."""
    from .images.rootfs import run_many

    def quote(value: str) -> str:
        # debugfs has its own command parser; these are never shell commands.
        return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'

    required = definition["firmware"]
    outputs = []
    commands = []
    for role, guest_path in definition["rootfs_extract"].items():
        output = directory / required[role][0]
        output.parent.mkdir(parents=True, exist_ok=True)
        commands.append(f"dump {quote(guest_path)} {quote(str(output.resolve()))}")
        outputs.append((role, guest_path, output))
    run_many(directory / required["rootfs"][0], commands)
    # debugfs can return success for a missing guest pathname.
    for role, guest_path, output in outputs:
        if not output.is_file() or not output.stat().st_size:
            raise SystemExit(f"rootfs is missing {role}: {guest_path}")


def firmware_directory(model: str, version: str | None = None) -> Path:
    return VERSIONS_ROOT / model / version if version else FIRMWARE_ROOT / model


@dataclass(frozen=True)
class Artifact:
    role: str
    required: bool
    candidates: tuple[Path, ...]
    matches: tuple[Path, ...]

    @property
    def status(self) -> str:
        if not self.matches:
            return "missing"
        return "present" if len(self.matches) == 1 else "ambiguous"


def inventory(definition: dict[str, Any], directory: Path, roles: set[str] | None = None) -> list[Artifact]:
    result = []
    for group in ("firmware", "optional_firmware"):
        for role, names in definition.get(group, {}).items():
            if roles is None or role in roles:
                candidates = tuple(directory / name for name in names)
                matches = tuple(path for path in candidates if path.is_file())
                result.append(Artifact(role, group == "firmware", candidates, matches))
    return result


def firmware_for(model: str, definition: dict[str, Any], version: str | None = None,
                 *, roles: set[str] | None = None) -> dict[str, Path]:
    artifacts = inventory(definition, firmware_directory(model, version), roles)
    missing = []
    selected = {}
    for item in artifacts:
        if len(item.matches) > 1:
            raise ValueError(f"multiple files supplied for {model} {item.role}: " + ", ".join(map(str, item.matches)))
        if item.matches:
            selected[item.role] = item.matches[0]
        elif item.required:
            missing.append(" or ".join(map(str, item.candidates)))
    if missing:
        hint = f"Download it again with: eink download --model {model} {version}" if version else f"See {ROOT / 'docs/firmware.md'}."
        raise ValueError("missing required firmware:\n  " + "\n  ".join(missing) + "\n" + hint)
    return selected


def version_status(definition: dict[str, Any], directory: Path) -> str:
    for item in inventory(definition, directory):
        if len(item.matches) > 1 or (item.required and not item.matches):
            return "incomplete"
    return "installed"


def installed_versions(model: str, definition: dict[str, Any]) -> dict[Path, str]:
    return {path: version_status(definition, path)
            for path in sorted((VERSIONS_ROOT / model).glob("[!.]*")) if path.is_dir()}


def import_package(model: str, definition: dict[str, Any], package: Path, destination: Path) -> dict[str, Path]:
    builder = definition["builder"]
    if model in pocketbook_update.FAMILIES:
        return pocketbook_update.import_update(package, destination, model=model)
    if builder in {"remarkable1", "remarkable2", "remarkablepp"}:
        return remarkable.import_update(package, destination, model=builder)
    if builder == "tolino":
        return tolino.import_update(package, destination, profile=definition["image_profile"])
    if "recovery_import" in definition:
        return import_recovery(package=package, destination=destination, definition=definition)
    raise ValueError(f"firmware package import is not supported for {model}")


@dataclass(frozen=True)
class FirmwareSource:
    """Where a model's downloadable releases are listed and how they import."""

    name: str
    package: str
    releases: Callable[[], list[ftvdb.Release]]


def downloadable(definition: dict[str, Any]) -> bool:
    return definition["builder"] == "tolino" or bool(
        definition.get("ftvdb_package") and "recovery_import" in definition
    )


def firmware_source(model: str, definition: dict[str, Any]) -> FirmwareSource:
    if definition["builder"] == "tolino":
        # One update serves every Tolino; the importer picks the model's kernel.
        return FirmwareSource(
            "Kobo", "tolino", kobo.releases,
        )
    if not downloadable(definition):
        supported = sorted(name for name, value in load_catalogue().items() if downloadable(value))
        raise ValueError(f"firmware downloads are not supported for {model} (supported: {', '.join(supported)})")
    package = definition["ftvdb_package"]
    return FirmwareSource(
        "FTVDB", package, lambda: ftvdb.releases(package),
    )


def resolve_release(model: str, source: FirmwareSource, version: str) -> ftvdb.Release:
    available = source.releases()
    if not available:
        raise ValueError(f"{source.name} lists no firmware for {model}")
    if version == "latest":
        return available[-1]
    for release in available:
        if release.version == version:
            return release
    raise ValueError(
        f"{source.name} has no {version} release for {model} (available: "
        + ", ".join(release.version for release in reversed(available)) + ")"
    )


def install_version(model: str, definition: dict[str, Any], version: str) -> str:
    """Use a complete installed version offline, or fetch and import its release."""
    source = firmware_source(model, definition)
    latest = version == "latest"
    release = None
    if latest:
        release = resolve_release(model, source, version)
        version = release.version
    elif not ftvdb.valid_version(version):
        raise ValueError(f"invalid firmware version {version!r} (expected a version such as 5.20.1, or 'latest')")
    destination = firmware_directory(model, version)
    missing = []
    if destination.exists():
        if not destination.is_dir():
            raise ValueError(f"firmware destination is not a directory: {destination}")
        for item in inventory(definition, destination):
            if item.status == "ambiguous":
                raise ValueError(f"ambiguous {item.role} in {destination}: " + ", ".join(map(str, item.matches)))
            if item.required and not item.matches:
                missing.append(item)
        if not missing:
            if latest:
                print(f"latest {definition['description']} firmware is {version} (already installed)")
            return version

    if release is None:
        release = resolve_release(model, source, version)
    suffix = Path(urllib.parse.urlparse(release.urls[0]).path).suffix or ".bin"
    cached = ftvdb.fetch(release, DOWNLOADS_ROOT / f"{source.package}-{release.version}{suffix}")
    print(f"Importing firmware {release.version} into {destination.relative_to(ROOT)}", flush=True)
    if missing:
        # Repair only missing roles. Existing files can include local modifications.
        with tempfile.TemporaryDirectory(prefix=".repair-", dir=destination.parent) as temporary:
            staged = Path(temporary) / "firmware"
            fresh = import_package(model, definition, cached, staged)
            for item in missing:
                source_path = fresh[item.role]
                target = destination / source_path.relative_to(staged)
                target.parent.mkdir(parents=True, exist_ok=True)
                source_path.replace(target)
        firmware_for(model, definition, release.version)
    else:
        import_package(model, definition, cached, destination)
    cached.unlink()
    return release.version
