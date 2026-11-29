"""Tolino update packages hosted on Kobo's firmware CDN.

Kobo's update service only answers "what follows version X" and publishes no
checksums, so the releases the Tolino builder handles are pinned here. One
package serves every Tolino model; the importer selects the model's kernel.
5.13 removed OpenSSH, which the builder needs for USB SSH, and releases from
5.15 ship a recovery filesystem instead of rootfs.img.
"""

from __future__ import annotations

import shutil
import subprocess
import tarfile
import zipfile
from contextlib import ExitStack
from pathlib import Path

from .fit import fit_size
from .ftvdb import Release, file_digest
from .images import rootfs, tolino

CDN = "https://ereaderfiles.kobo.com/firmwares/kobo12"
TOLINO_RELEASES = (
    Release(
        "5.12.232736",
        232736,
        "2025-10",
        "",
        (f"{CDN}/Oct2025/tolino-qt6-update-5.12.232736/update.tar",),
        sha256="814664e649dfbfbdf85bcfa2bbcc726d0698f81b464c9f8adc1b292c5b2dac37",
    ),
)


def releases() -> list[Release]:
    """Return the pinned Tolino releases, oldest first."""
    return sorted(TOLINO_RELEASES, key=lambda release: release.code)


def stage_update(package: Path, directory: Path, names: set[str]) -> None:
    """Stream only the selected regular files and manifest into a private directory."""
    with ExitStack() as stack:
        if zipfile.is_zipfile(package):
            outer = stack.enter_context(zipfile.ZipFile(package))
            if outer.namelist() != ["update.tar"]:
                raise ValueError("Tolino update zip must contain only update.tar")
            stream = stack.enter_context(outer.open("update.tar"))
        else:
            stream = stack.enter_context(package.open("rb"))
        archive = stack.enter_context(tarfile.open(fileobj=stream, mode="r|"))
        for member in archive:
            name = member.name.removeprefix("./")
            if name in names and member.isfile():
                target = directory / name
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    raise ValueError(f"Tolino update contains more than one {name}")
                with archive.extractfile(member) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output, 1024 * 1024)
    if not (directory / "sha2-256sums").is_file():
        raise ValueError("Tolino update is missing sha2-256sums")


def read_manifest(path: Path, zstd: str) -> dict[str, str]:
    contents = path.read_bytes()
    if contents.startswith(b"\x28\xb5\x2f\xfd"):
        contents = subprocess.run(
            [zstd, "-dq", "--stdout"], input=contents, check=True, capture_output=True
        ).stdout
    manifest = {}
    for line in contents.decode().splitlines():
        digest, _, name = line.partition("\t")
        if name:
            manifest[name.removeprefix("./")] = digest.lower()
    return manifest


def extract_firmware(package: Path, prepared: Path, *, profile: str) -> dict[str, Path]:
    if profile not in tolino.PROFILES:
        raise ValueError(f"unsupported Tolino image profile: {profile}")
    zstd = shutil.which("zstd")
    if not zstd:
        raise ValueError("zstd is required to import Tolino firmware")
    files = {
        "bootloader": "uboot.img",
        "rootfs": "rootfs.img",
        "bl2": "bl2.img",
        "tee": "tee.img",
        "boot_image": f"{profile}/kernel.img",
    }
    # Some updates place these files under the SoC directory.
    candidates = {role: (name, "aud8113tp1/" + name) for role, name in files.items()}
    directory = package
    if not package.is_dir():
        directory = prepared.parent / "compressed"
        names = {name for alternatives in candidates.values() for name in alternatives}
        stage_update(package, directory, names | {"sha2-256sums"})

    checksums = directory / "sha2-256sums"
    manifest = read_manifest(checksums, zstd) if checksums.is_file() else None
    outputs = {}
    for role, alternatives in candidates.items():
        matches = [name for name in alternatives if (directory / name).is_file()]
        if len(matches) != 1:
            raise ValueError(
                f"Tolino update requires exactly one {files[role]}, found {len(matches)}"
            )
        name = matches[0]
        source = directory / name
        if manifest is not None and file_digest(source, "sha256") != manifest.get(name):
            raise ValueError(f"Tolino update {name} does not match its sha2-256sums entry")
        output = prepared / source.name
        subprocess.run([zstd, "-dq", "--sparse", str(source), "-o", str(output)], check=True)
        outputs[role] = output

    for role in ("bootloader", "boot_image", "tee"):
        image = outputs[role]
        with image.open("rb") as stream:
            fit_size(stream.read(40), image.stat().st_size, image.name)
    with outputs["rootfs"].open("rb") as image:
        image.seek(rootfs.EXT_MAGIC_OFFSET)
        if image.read(2) != b"\x53\xef":
            raise ValueError("Tolino rootfs is not an ext filesystem")
    return outputs
