"""Kindle login banner, jailbreak, launcher and package-manager preparation."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from ..workspace import ROOT
from . import rootfs

SOURCES = ROOT / "guest-additions" / "kindle"
DOWNLOADS = SOURCES / "downloads"
OPKG_FEED = "https://katadelos.github.io/eink-opkg-beta"
KINDLETS = {"kindle-4": "1.0", "kindle-touch": "2.0", "kindle-paperwhite-1": "2.0"}
SUPPORTED = set(KINDLETS) | {
    "kindle-paperwhite-2",
    "kindle-basic-2014",
    "kindle-voyage",
    "kindle-paperwhite-3",
    "kindle-oasis-1",
    "kindle-basic-2016",
    "kindle-oasis-2",
    "kindle-paperwhite-4",
    "kindle-kt4",
    "kindle-oasis-3",
}
HARD_FLOAT = {"kindle-paperwhite-4", "kindle-kt4", "kindle-oasis-3"}
# jb.sh ships only kindlepw2 and kindlehf binaries, so it starts at Paperwhite 2.
JBSH_SUPPORTED = (SUPPORTED - set(KINDLETS)) | {
    "kindle-paperwhite-5",
    "kindle-basic-2022",
    "kindle-basic-2024",
    "kindle-basic-2026",
    "kindle-colorsoft",
    "kindle-colorsoft-2",
    "kindle-paperwhite-6",
    "kindle-scribe-1",
    "kindle-scribe-2",
    "kindle-scribe-3",
    "kindle-scribe-colorsoft",
}


def plan(
    model: str,
    *,
    jailbreak: bool,
    kual: bool,
    mrpi: bool,
    jbsh: bool = False,
    no_opkg: bool = False,
    opkg_feed: str | None = None,
    no_motd: bool = False,
) -> dict[str, Any] | None:
    if opkg_feed is not None and no_opkg:
        raise SystemExit("--opkg-feed cannot be combined with --no-opkg")
    if opkg_feed is not None and not model.startswith("kindle-"):
        raise SystemExit("--opkg-feed is only supported by Kindle models")
    opkg = model.startswith("kindle-") and not no_opkg
    motd = model.startswith("kindle-") and not no_motd
    feed = (opkg_feed or OPKG_FEED).rstrip("/")
    if opkg:
        url = urllib.parse.urlsplit(feed)
        if (
            url.scheme not in {"http", "https"}
            or not url.netloc
            or url.query
            or url.fragment
            or any(c.isspace() for c in feed)
        ):
            raise SystemExit("--opkg-feed must be an HTTP(S) feed root without a query or fragment")
    if jbsh:
        if jailbreak or kual or mrpi:
            raise SystemExit("--jbsh cannot be combined with --jailbreak, --kual or --mrpi")
        if model not in JBSH_SUPPORTED:
            raise SystemExit(
                "--jbsh supports Kindle Paperwhite 2 and later; see docs/kindle-addons.md"
            )
        catalogue = json.loads((SOURCES / "assets.json").read_text())
        options = {"model": model, "jbsh": True, "assets": {"jbsh": catalogue["jbsh"]}}
    elif jailbreak or kual or mrpi:
        if model not in SUPPORTED:
            raise SystemExit(
                "Kindle add-ons support Kindle 4 through Oasis 3; see docs/kindle-addons.md"
            )
        kual = kual or mrpi
        selected = {"jailbreak"}
        if model != "kindle-4" or kual:
            selected.add("mkk" if model in KINDLETS else "hotfix")
        if kual:
            selected.add("kual_kindlet" if model in KINDLETS else "kual_booklet")
        if mrpi:
            selected.add("mrpi")
        catalogue = json.loads((SOURCES / "assets.json").read_text())
        options = {
            "model": model,
            "jailbreak": True,
            "kual": kual,
            "mrpi": mrpi,
            "assets": {name: catalogue[name] for name in sorted(selected)},
        }
    elif opkg or motd:
        options = {"model": model, "assets": {}}
    else:
        return None
    if opkg:
        options["opkg"] = {"feed": feed}
    if motd:
        options["motd"] = True
    return options


def verify(asset: dict[str, str], path: Path) -> None:
    if "sha256" in asset and hashlib.sha256(path.read_bytes()).hexdigest() != asset["sha256"]:
        raise SystemExit(f"{path} does not match its pinned SHA-256; delete it and retry")


def download(asset: dict[str, str]) -> Path:
    """Cache a versioned asset; publish it only after a complete download."""
    destination = DOWNLOADS / asset["version"] / asset["url"].rsplit("/", 1)[-1]
    if destination.is_file():
        verify(asset, destination)
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {destination.name}", flush=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            request = urllib.request.Request(asset["url"], headers={"User-Agent": "eink-emulator"})
            with urllib.request.urlopen(request, timeout=60) as response:
                shutil.copyfileobj(response, output)
            output.close()
            verify(asset, temporary)
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
    return destination


def tar_member(archive: Path | bytes, name: str) -> bytes:
    options = {"fileobj": io.BytesIO(archive)} if isinstance(archive, bytes) else {"name": archive}
    with tarfile.open(**options) as source:
        member = source.extractfile(name)
        if member is None:
            raise ValueError(f"missing regular file in asset: {name}")
        return member.read()


def extract_update(package: Path, destination: Path) -> None:
    kindletool = shutil.which("kindletool")
    if not kindletool:
        raise SystemExit(
            "KindleTool is required for booklet/root-helper assets; install it and retry"
        )
    subprocess.run(
        [kindletool, "extract", str(package), str(destination)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )


def write(directory: Path, name: str, contents: bytes, mode: int = 0o644) -> None:
    path = directory / name.lstrip("/")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents)
    path.chmod(mode)


def prepare_opkg(system: Path, options: dict[str, Any]) -> None:
    """Stage the public bootstrap for firmware without modern HTTPS support."""
    if options["model"] not in KINDLETS:
        return
    feed = options["opkg"]["feed"]
    cache = "opkg/" + hashlib.sha256(feed.encode()).hexdigest()[:16]
    for source, destination in (
        ("install.sh", "install.sh"),
        ("bootstrap/kindle5.tar.gz", "bundle.tar.gz"),
    ):
        asset = download({"version": cache, "url": f"{feed}/{source}"})
        write(system, f"/usr/share/eink-addons/opkg/{destination}", asset.read_bytes())
    write(system, "/usr/share/eink-addons/opkg/extra-packages.list", b"")


def prepare_startup(system: Path, options: dict[str, Any], steps: list[str]) -> None:
    """Run selected installers in order and activate the SDK on every boot."""
    if options.get("motd"):
        write(system, "/etc/motd", (SOURCES / "eink-motd").read_bytes())
    if options.get("opkg"):
        prepare_opkg(system, options)
        write(system, "/usr/sbin/qemu-opkg", (SOURCES / "qemu-opkg").read_bytes(), 0o755)
        write(system, "/etc/eink-opkg-feed", (options["opkg"]["feed"] + "\n").encode())
        steps = [*steps, "/usr/sbin/qemu-opkg"]
    write(system, "/etc/eink-addons.json", (json.dumps(options, indent=2) + "\n").encode())
    if not steps:
        return
    write(
        system,
        "/usr/sbin/qemu-kindle-setup",
        ("#!/bin/sh\nset -e\n" + "\n".join(steps) + "\n").encode(),
        0o755,
    )
    if options["model"] == "kindle-4":
        write(
            system,
            "/etc/rc5.d/S92qemu-kindle-addons",
            b"#!/bin/sh\nexec /usr/sbin/qemu-kindle-setup\n",
            0o755,
        )
    else:
        write(
            system,
            "/etc/upstart/qemu-kindle-setup.conf",
            b"""# Finish setup before starting the Kindle framework.
start on starting framework
task
console output
exec /usr/sbin/qemu-kindle-setup
""",
        )


def kindlet_keystore(kindlet: bytes, existing: bytes, work: Path) -> bytes:
    """Trust the original KUAL signatures, including the renewed 2025 certs."""
    for executable in ("keytool", "openssl"):
        if not shutil.which(executable):
            raise SystemExit(f"{executable} is required to prepare the KUAL Kindlet keystore")
    keystore = work / "developer.keystore"
    keystore.write_bytes(existing)
    with zipfile.ZipFile(io.BytesIO(kindlet)) as archive:
        for alias in ("dntest", "ditest", "dktest"):
            signature = archive.read(f"META-INF/{alias.upper()}.RSA")
            result = subprocess.run(
                ["openssl", "pkcs7", "-inform", "DER", "-print_certs"],
                input=signature,
                capture_output=True,
                check=True,
            )
            certificate = work / f"{alias}.pem"
            certificate.write_bytes(result.stdout)
            common = ["-keystore", str(keystore), "-storepass", "password", "-alias", alias]
            for command in (
                ["keytool", "-delete", *common],
                ["keytool", "-importcert", "-noprompt", *common, "-file", str(certificate)],
            ):
                subprocess.run(
                    command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
                )
    return keystore.read_bytes()


def install_root_files(image: Path, system: Path, *, check: str) -> None:
    """Add staged files to the writable rootfs and verify the installed payload."""
    commands = []
    for path in sorted(system.rglob("*")):
        destination = "/" + path.relative_to(system).as_posix()
        if path.is_dir():
            # debugfs can leave an allocated inode pointing to a free block
            # when mkdir tries to link a directory name that already exists.
            if not rootfs.file_exists(image, destination):
                commands.append(f"mkdir {destination}")
        else:
            commands.extend(
                [
                    f"rm {destination}",
                    f'write "{path}" {destination}',
                    f"set_inode_field {destination} mode {0o100000 | (path.stat().st_mode & 0o7777):07o}",
                    f"set_inode_field {destination} uid 0",
                    f"set_inode_field {destination} gid 0",
                ]
            )
    rootfs.run_many(image, commands, writable=True)
    # debugfs does not propagate allocation failures through its exit code.
    checks = [system / check.lstrip("/")]
    checks.extend(sorted((system / "usr/share/eink-addons/opkg").glob("*")))
    verified = [system.parent / f"verify-{index}.bin" for index in range(len(checks))]
    rootfs.run_many(
        image,
        [f'dump /{path.relative_to(system)} "{copy}"' for path, copy in zip(checks, verified)],
    )
    for path, copy in zip(checks, verified):
        if not copy.is_file() or copy.read_bytes() != path.read_bytes():
            raise SystemExit("cannot write add-on payload to rootfs (check free filesystem space)")


def install_jbsh(image: Path, options: dict[str, Any]) -> None:
    """Install the pinned jb.sh and a job that runs it before the first framework start."""
    script = download(options["assets"]["jbsh"])
    with tempfile.TemporaryDirectory(prefix="eink-jbsh-", dir=image.parent) as temporary:
        system = Path(temporary) / "root"
        write(system, "/usr/share/eink-addons/jb.sh", script.read_bytes(), 0o755)
        write(system, "/usr/sbin/qemu-jbsh", (SOURCES / "qemu-jbsh").read_bytes(), 0o755)
        # jb.sh reboots only so the framework rereads what it installed.
        write(
            system,
            "/usr/share/eink-addons/jbsh-shims/reboot",
            b"#!/bin/sh\ntouch /var/local/eink-addons/jbsh-reboot\n",
            0o755,
        )
        prepare_startup(system, options, ["/usr/sbin/qemu-jbsh"])
        install_root_files(image, system, check="/usr/share/eink-addons/jb.sh")


def install(image: Path, options: dict[str, Any]) -> None:
    """Install add-ons into the writable rootfs before board-specific edits."""
    if options.get("jbsh"):
        install_jbsh(image, options)
        return
    if not options.get("jailbreak"):
        with tempfile.TemporaryDirectory(prefix="eink-addons-", dir=image.parent) as temporary:
            system = Path(temporary) / "root"
            prepare_startup(system, options, [])
            check = "/usr/sbin/qemu-opkg" if options.get("opkg") else "/etc/motd"
            install_root_files(image, system, check=check)
        return
    model = options["model"]
    assets = {name: download(asset) for name, asset in options["assets"].items()}
    with tempfile.TemporaryDirectory(prefix="eink-addons-", dir=image.parent) as temporary:
        work = Path(temporary)
        system, data = work / "root", work / "data"
        system.mkdir()
        data.mkdir()
        key = tar_member(assets["jailbreak"], "K4_JailBreak/src/payload/jailbreak.pem")
        write(system, "/etc/uks/pubdevkey01.pem", key)
        for flag in ("MNTUS_EXEC", "PRE_GM_DEBUGGING_FEATURES_ENABLED__REMOVE_AT_GMC"):
            write(system, flag, b"")
        if "mkk" in assets:
            prefix = "DevCerts/src/install/"
            if model != "kindle-4":
                write(
                    data,
                    "/var/local/mkk/gandalf",
                    tar_member(assets["mkk"], prefix + "gandalf"),
                    0o4755,
                )
            if options["kual"]:
                kindlet = tar_member(assets["kual_kindlet"], f"KUAL-KDK-{KINDLETS[model]}.azw2")
                write(data, f"/mnt/us/documents/KUAL-KDK-{KINDLETS[model]}.azw2", kindlet)
                keystore = kindlet_keystore(
                    kindlet, tar_member(assets["mkk"], prefix + "developer.keystore"), work
                )
                write(data, "/var/local/java/keystore/developer.keystore", keystore)
                write(data, "/var/local/mkk/developer.keystore", keystore)
                write(
                    system,
                    "/opt/amazon/ebook/lib/json_simple-1.1.jar",
                    tar_member(assets["mkk"], prefix + "json_simple-1.1.jar"),
                )
        if "hotfix" in assets:
            unpacked = work / "hotfix"
            extract_update(assets["hotfix"], unpacked)
            arch = "armhf" if model in HARD_FLOAT else "armel"
            write(
                data,
                "/var/local/mkk/gandalf",
                tar_member(unpacked / "kmc.tar", f"./{arch}/bin/gandalf"),
                0o4755,
            )
        if "kual_booklet" in assets:
            package = work / "kual.bin"
            package.write_bytes(
                tar_member(assets["kual_booklet"], "Update_KUALBooklet_c6ac782_install.bin")
            )
            unpacked = work / "kual"
            extract_update(package, unpacked)
            write(
                system,
                "/opt/amazon/ebook/booklet/KUALBooklet.jar",
                (unpacked / "KUALBooklet.jar").read_bytes(),
            )
            sql = (unpacked / "appreg.install.sql").read_bytes()
            if model == "kindle-voyage":
                sql += (unpacked / "whispertouch.install.sql").read_bytes()
            write(system, "/usr/share/eink-addons/appreg.install.sql", sql)
            write(data, "/mnt/us/documents/KUAL.kual", b"")
        if "mrpi" in assets:
            with zipfile.ZipFile(assets["mrpi"]) as archive:
                for entry in archive.infolist():
                    path = PurePosixPath(entry.filename)
                    if not entry.filename.startswith("extensions/"):
                        continue
                    if ".." in path.parts:
                        raise ValueError("unsafe MRPI archive path")
                    if entry.is_dir():
                        (data / "mnt/us" / path).mkdir(parents=True, exist_ok=True)
                        continue
                    mode = (entry.external_attr >> 16) & 0o777
                    write(data, "/mnt/us/" + entry.filename, archive.read(entry), mode or 0o644)
            (data / "mnt/us/mrpackages").mkdir(parents=True)
        write(
            system,
            "/usr/sbin/qemu-kindle-addons",
            (SOURCES / "qemu-kindle-addons").read_bytes(),
            0o755,
        )
        payload = system / "usr/share/eink-addons/data.tar.gz"
        payload.parent.mkdir(parents=True, exist_ok=True)
        for directory in data.rglob("*"):
            if directory.is_dir():
                directory.chmod(0o755)
        with tarfile.open(payload, "w:gz", format=tarfile.USTAR_FORMAT) as archive:

            def root_owner(info: tarfile.TarInfo) -> tarfile.TarInfo:
                info.uid = info.gid = 0
                info.uname = info.gname = "root"  # noqa: V101 (tar header fields)
                return info

            for path in sorted(data.iterdir()):
                archive.add(path, arcname=path.name, filter=root_owner)
        prepare_startup(system, options, ["/usr/sbin/qemu-kindle-addons"])
        install_root_files(image, system, check="/usr/share/eink-addons/data.tar.gz")
