"""QEMU build orchestration used by the command-line interface."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .workspace import ROOT

QEMU_ROOT = ROOT / "qemu"
QEMU_BUILD = QEMU_ROOT / "build"
QEMU_SYSTEMS = {arch: QEMU_BUILD / f"qemu-system-{arch}" for arch in ("arm", "aarch64")}
QEMU_IMG = QEMU_BUILD / "qemu-img"
TARGETS = tuple(path.name for path in (*QEMU_SYSTEMS.values(), QEMU_IMG))


def run(command: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    subprocess.run(command, cwd=cwd, env=env, check=True)


def configure() -> None:
    environment = os.environ.copy()
    for variable, candidate in (("AR", "/usr/bin/ar"), ("RANLIB", "/usr/bin/ranlib")):
        if Path(candidate).is_file():
            environment[variable] = candidate
    run(
        [
            "./configure",
            "--target-list=arm-softmmu,aarch64-softmmu",
            "--disable-docs",
            "--disable-werror",
            "--enable-slirp",
            "--disable-pvg",
            "-Dforce_fallback_for=slirp",
            "-Dqom_cast_debug=false",
            "-Db_lto=true",
        ],
        cwd=QEMU_ROOT,
        env=environment,
    )


def sign_macos_binaries() -> None:
    xattr = shutil.which("xattr")
    codesign = shutil.which("codesign")
    if not codesign:
        raise SystemExit("codesign is required to prepare QEMU on macOS")
    for target in TARGETS:
        binary = QEMU_BUILD / target
        if xattr:
            for attribute in ("com.apple.FinderInfo", "com.apple.ResourceFork"):
                subprocess.run(
                    [xattr, "-d", attribute, str(binary)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
        run([codesign, "--force", "--sign", "-", str(binary)])


def build() -> None:
    """Initialise, configure, and build only the QEMU targets this project uses."""
    run(["git", "-C", str(ROOT), "submodule", "update", "--init", "qemu"])
    if not (QEMU_BUILD / "build.ninja").is_file():
        configure()
    run(["ninja", "-C", str(QEMU_BUILD), *TARGETS])
    if sys.platform == "darwin":
        sign_macos_binaries()


def qemu_system(definition: dict[str, Any]) -> Path:
    arch = definition.get("qemu_arch", "arm")
    try:
        return QEMU_SYSTEMS[arch]
    except KeyError:
        raise ValueError(f"unsupported QEMU architecture in model catalogue: {arch}")


def require_qemu_tools(qemu: Path) -> None:
    if not qemu.is_file() or not QEMU_IMG.is_file():
        print("QEMU is not built; building it now.")
        build()
    if not qemu.is_file() or not QEMU_IMG.is_file():
        raise ValueError("QEMU build completed without the required executables")
