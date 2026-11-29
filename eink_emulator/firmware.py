"""Import vendor firmware packages into the local firmware catalogue."""

from __future__ import annotations

import gzip
import shutil
import subprocess
import tarfile
import tempfile
import urllib.parse
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from . import ftvdb, kobo
from .catalogue import load_catalogue
from .fit import fit_size
from .images import pocketbook_update, remarkable
from .workspace import DOWNLOADS_ROOT, FIRMWARE_ROOT, ROOT, VERSIONS_ROOT


def carve_ao5_dump(
    package: Path,
    destination: Path,
    *,
    rootfs_size: int,
    rootfs_package: str,
    quickboot: bool = False,
) -> None:
    """Extract stock Amaro/Julep images without importing device data."""

    def fit(data: bytes, offset: int = 0) -> bytes:
        size = fit_size(data[offset : offset + 40], len(data) - offset, package.name)
        return data[offset : offset + size]

    if destination.exists():
        raise SystemExit(f"firmware destination already exists: {destination}")
    required = {"0boot0.img", "p1.img", "p8.img"}
    if quickboot:
        required.add("0boot1.img")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=f".{destination.name}-import-",
        dir=destination.parent,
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


def extract_recovery(package: Path, prepared: Path, definition: dict[str, Any]) -> dict[str, Path]:
    """Extract the catalogue's Kindle recovery artifacts into the staging directory."""
    kindletool = shutil.which("kindletool")
    if not kindletool:
        raise SystemExit("kindletool is required to import Kindle recovery firmware")

    recovery = definition["recovery_import"]
    rootfs_extract = definition.get("rootfs_extract", {})
    required = definition["firmware"]
    if recovery.keys() & rootfs_extract.keys():
        raise ValueError("recovery and rootfs extraction roles overlap")
    if (recovery.keys() | rootfs_extract.keys()) != required.keys():
        raise ValueError("recovery import does not provide every required artifact")
    outputs = {}
    for role, names in required.items():
        if not isinstance(names, list) or len(names) != 1:
            raise ValueError(f"recovery import requires one output name for {role}")
        outputs[role] = prepared / names[0]

    extracted = prepared.parent / "extracted"
    extracted.mkdir()
    subprocess.run([kindletool, "extract", str(package), str(extracted)], check=True)
    for role, relative in recovery.items():
        source, output = extracted / relative, outputs[role]
        if not source.is_file():
            raise ValueError(f"recovery package is missing {role}: {relative}")
        output.parent.mkdir(parents=True, exist_ok=True)
        if source.suffix == ".gz" and output.suffix != ".gz":
            with gzip.open(source, "rb") as compressed, output.open("wb") as target:
                shutil.copyfileobj(compressed, target)
        else:
            shutil.copy2(source, output)
    if rootfs_extract:
        extract_rootfs_firmware(prepared, definition)
    if expected_package := definition.get("rootfs_package"):
        validate_rootfs_package(outputs["rootfs"], expected_package)
    return outputs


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
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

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


def inventory(
    definition: dict[str, Any], directory: Path, roles: set[str] | None = None
) -> list[Artifact]:
    result = []
    for group in ("firmware", "optional_firmware"):
        for role, names in definition.get(group, {}).items():
            if roles is None or role in roles:
                candidates = tuple(directory / name for name in names)
                matches = tuple(path for path in candidates if path.is_file())
                result.append(Artifact(role, group == "firmware", candidates, matches))
    return result


def resolve_artifacts(
    definition: dict[str, Any], directory: Path, roles: set[str] | None = None
) -> tuple[dict[str, Path], list[Artifact]]:
    selected, missing = {}, []
    for item in inventory(definition, directory, roles):
        if len(item.matches) > 1:
            raise ValueError(
                f"ambiguous {item.role} in {directory}: " + ", ".join(map(str, item.matches))
            )
        if item.matches:
            selected[item.role] = item.matches[0]
        elif item.required:
            missing.append(item)
    return selected, missing


def firmware_for(
    model: str,
    definition: dict[str, Any],
    version: str | None = None,
    *,
    roles: set[str] | None = None,
) -> dict[str, Path]:
    selected, missing = resolve_artifacts(definition, firmware_directory(model, version), roles)
    if missing:
        hint = (
            f"Download it again with: eink download --model {model} {version}"
            if version
            else f"See {ROOT / 'docs/firmware.md'}."
        )
        paths = (" or ".join(map(str, item.candidates)) for item in missing)
        raise ValueError("missing required firmware:\n  " + "\n  ".join(paths) + "\n" + hint)
    return selected


def version_status(definition: dict[str, Any], directory: Path) -> str:
    for item in inventory(definition, directory):
        if len(item.matches) > 1 or (item.required and not item.matches):
            return "incomplete"
    return "installed"


def installed_versions(model: str, definition: dict[str, Any]) -> dict[Path, str]:
    return {
        path: version_status(definition, path)
        for path in sorted((VERSIONS_ROOT / model).glob("[!.]*"))
        if path.is_dir()
    }


def extract_package(
    model: str, definition: dict[str, Any], package: Path, prepared: Path
) -> dict[str, Path]:
    """Write the firmware files to prepared. Its parent holds temporary extraction files."""
    builder = definition["builder"]
    if not (package.is_file() or (builder == "tolino" and package.is_dir())):
        raise ValueError(f"firmware package does not exist: {package}")
    if builder == "tolino":
        return kobo.extract_firmware(package, prepared, profile=definition["image_profile"])
    if model in pocketbook_update.FAMILIES:
        return pocketbook_update.extract_update(package, prepared, model=model)
    if builder in {"remarkable1", "remarkable2", "remarkablepp"}:
        return remarkable.extract_update(package, prepared, model=builder)
    if "recovery_import" in definition:
        return extract_recovery(package, prepared, definition)
    raise ValueError(f"firmware package import is not supported for {model}")


def import_package(
    model: str,
    definition: dict[str, Any],
    package: Path,
    destination: Path,
    *,
    missing: list[str] | None = None,
) -> dict[str, Path]:
    """Publish a validated import, or fill missing roles in an existing version."""
    if missing is None and destination.exists():
        raise ValueError(f"firmware destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=f".{model}-import-", dir=destination.parent
    ) as temporary:
        prepared = Path(temporary) / "firmware"
        prepared.mkdir()
        files = extract_package(model, definition, package, prepared)
        roles = files.keys() if missing is None else missing
        installed = {role: destination / files[role].relative_to(prepared) for role in roles}
        if missing is None:
            prepared.rename(destination)
        else:
            # Existing roles may contain local modifications.
            for role, target in installed.items():
                target.parent.mkdir(parents=True, exist_ok=True)
                files[role].replace(target)
    return installed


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
            "Kobo",
            "tolino",
            kobo.releases,
        )
    if not downloadable(definition):
        supported = sorted(name for name, value in load_catalogue().items() if downloadable(value))
        raise ValueError(
            f"firmware downloads are not supported for {model} (supported: {', '.join(supported)})"
        )
    package = definition["ftvdb_package"]
    return FirmwareSource(
        "FTVDB",
        package,
        lambda: ftvdb.releases(package),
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
        + ", ".join(release.version for release in reversed(available))
        + ")"
    )


def install_version(
    model: str, definition: dict[str, Any], version: str
) -> tuple[str, dict[str, Path]]:
    """Return the resolved version and its files, importing any missing firmware."""
    source = firmware_source(model, definition)
    release = resolve_release(model, source, version) if version == "latest" else None
    if release is not None:
        version = release.version
    elif not ftvdb.valid_version(version):
        raise ValueError(
            f"invalid firmware version {version!r} (expected a version such as 5.20.1, or 'latest')"
        )
    destination = firmware_directory(model, version)
    selected = {}
    missing = None
    if destination.exists():
        if not destination.is_dir():
            raise ValueError(f"firmware destination is not a directory: {destination}")
        selected, absent = resolve_artifacts(definition, destination)
        missing = [item.role for item in absent]
        if not missing:
            if release is not None:
                print(
                    f"latest {definition['description']} firmware is {version} (already installed)"
                )
            return version, selected

    if release is None:
        release = resolve_release(model, source, version)
    suffix = Path(urllib.parse.urlparse(release.urls[0]).path).suffix or ".bin"
    cached = ftvdb.fetch(release, DOWNLOADS_ROOT / f"{source.package}-{release.version}{suffix}")
    print(f"Importing firmware {release.version} into {destination.relative_to(ROOT)}", flush=True)
    installed = import_package(model, definition, cached, destination, missing=missing)
    cached.unlink()
    return version, selected | installed
