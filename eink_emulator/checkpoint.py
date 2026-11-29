"""Prepare a portable copy of a saved machine for checkpoint capture."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import asdict
from pathlib import Path

from .catalogue import model_definition
from .launch import HostForward, LaunchOptions, RuntimePaths, host_forwards, launch_command
from .qemu import QEMU_IMG
from .storage import Machine, storage_lock, write_json

FORMAT = 2


def qemu_version(binary: Path) -> str:
    return subprocess.check_output([str(binary), "--version"], text=True).splitlines()[0]


def plan_capture(
    machine: Machine, *, ssh_port: int, wifi_ssh_port: int, telnet_port: int
) -> tuple[dict, dict[str, Path]]:
    """Return the portable manifest and the host firmware files it needs."""
    definition = model_definition(machine.model)
    options = LaunchOptions(
        ssh_port=ssh_port,
        wifi_ssh_port=wifi_ssh_port,
        telnet_port=telnet_port,
        serial_socket=True,
        qmp_socket=True,
    )
    # Keep portable firmware and socket paths in the saved QEMU arguments.
    # The display is chosen separately for each host at launch.
    runtime_root = Path("{runtime}")
    paths = RuntimePaths(
        runtime_root / "qmp.sock", runtime_root / "serial.sock", runtime_root / "serial.log"
    )
    forwards = host_forwards(definition["network"], options)
    command, sources = launch_command(
        machine,
        definition,
        runtime=paths,
        options=options,
        disk=Path("{disk}"),
        firmware_dir=Path("{bundle}/firmware"),
        forwards={rule.netdev: "{" + rule.netdev + "_forward}" for rule in forwards},
    )
    manifest = {
        "format": FORMAT,
        "status": "booting",
        "model": machine.model,
        "profile": machine.profile,
        "arch": definition.get("qemu_arch", "arm"),
        "qemu_version": qemu_version(Path(command[0])),
        "arguments": command[1:],
        "host_forwards": [asdict(rule) for rule in forwards],
    }
    return manifest, sources


def bundle_arguments(
    manifest: dict,
    bundle: Path,
    runtime: Path,
    *,
    forwards: bool = True,
    ssh_port: int | None = None,
    wifi_ssh_port: int | None = None,
) -> list[str]:
    values = {"bundle": str(bundle), "runtime": str(runtime), "disk": str(runtime / "disk.qcow2")}
    overrides = {"usb": ssh_port, "wifi": wifi_ssh_port}
    for saved in manifest["host_forwards"]:
        rule = HostForward(**saved)
        values[rule.netdev + "_forward"] = (
            rule.qemu_option(overrides[rule.netdev]) if forwards else ""
        )
    return [argument.format_map(values) for argument in manifest["arguments"]]


def prepare_bundle(bundle: Path, disk: Path, sources: dict[str, Path], manifest: dict) -> Path:
    """Copy the disk and its boot firmware into a new bundle and return the capture directory."""
    # convert locks the source and produces a standalone copy of the disk.
    with storage_lock():
        bundle.mkdir(parents=True)
        try:
            runtime = bundle / "capture"
            runtime.mkdir()
            subprocess.run(
                [str(QEMU_IMG), "convert", "-O", "qcow2", str(disk), str(runtime / "disk.qcow2")],
                check=True,
            )
            firmware = bundle / "firmware"
            firmware.mkdir()
            for source in set(sources.values()):
                shutil.copy2(source, firmware / source.name)
            write_json(bundle / "checkpoint.json", manifest)
        except BaseException:
            shutil.rmtree(bundle)
            raise
    return runtime
