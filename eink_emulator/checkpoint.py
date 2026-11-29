"""Prepare a portable copy of a saved machine for checkpoint capture."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from .catalogue import model_definition
from .launch import LaunchOptions, RuntimePaths, boot_firmware, drive_cache, launch_command
from .qemu import QEMU_IMG
from .storage import Machine, storage_lock, write_json
from .workspace import BUILD_ROOT


def qemu_version(binary: Path) -> str:
    return subprocess.check_output([str(binary), "--version"], text=True).splitlines()[0]


def plan_capture(machine: Machine, *, ssh_port: int, wifi_ssh_port: int,
                 telnet_port: int) -> tuple[dict, dict[str, Path]]:
    """Return the portable manifest and the host firmware files it needs."""
    definition = model_definition(machine.model)
    sources = boot_firmware(machine, definition)
    options = LaunchOptions(ssh_port=ssh_port, wifi_ssh_port=wifi_ssh_port,
                            telnet_port=telnet_port, serial_socket=True, qmp_socket=True)
    # Keep portable firmware and socket paths in the saved QEMU arguments.
    # The display is chosen separately for each host at launch.
    runtime_root = Path("{runtime}")
    paths = RuntimePaths(runtime_root / "qmp.sock", runtime_root / "serial.sock", runtime_root / "serial.log")
    artifacts = {role: Path("{bundle}/firmware") / path.name for role, path in sources.items()}
    if len(set(artifacts.values())) != len(set(sources.values())):
        raise ValueError("runtime firmware files share a basename")
    command = launch_command(machine, definition, artifacts=artifacts, disk=Path("{disk}"),
                             cache=drive_cache(machine.disk), runtime=paths, options=options)
    manifest = {
        "format": 1, "status": "booting", "model": machine.model,
        "profile": machine.profile, "arch": definition.get("qemu_arch", "arm"),
        "qemu_version": qemu_version(Path(command[0])), "arguments": command[1:],
    }
    return manifest, sources


def prepare_bundle(bundle: Path, disk: Path, sources: dict[str, Path], manifest: dict) -> Path:
    """Copy the disk and its boot firmware into a new bundle and return the capture directory."""
    # convert locks the source and produces a standalone copy of the disk.
    with storage_lock(BUILD_ROOT):
        bundle.mkdir(parents=True)
        try:
            runtime = bundle / "capture"
            runtime.mkdir()
            subprocess.run([str(QEMU_IMG), "convert", "-O", "qcow2",
                            str(disk), str(runtime / "disk.qcow2")], check=True)
            firmware = bundle / "firmware"
            firmware.mkdir()
            for source in set(sources.values()):
                shutil.copy2(source, firmware / source.name)
            write_json(bundle / "checkpoint.json", manifest)
        except BaseException:
            shutil.rmtree(bundle)
            raise
    return runtime
