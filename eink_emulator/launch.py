"""Resolve boot firmware and render QEMU arguments for instances and checkpoints."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .catalogue import parse_profile
from .firmware import firmware_for
from .qemu import qemu_system
from .storage import Machine


@dataclass(frozen=True)
class RuntimePaths:
    qmp: Path
    serial: Path
    serial_log: Path

    @classmethod
    def for_machine(cls, directory: Path) -> RuntimePaths:
        prefix = directory / directory.name
        return cls(
            prefix.with_suffix(".qmp.sock"),
            prefix.with_suffix(".serial.sock"),
            prefix.with_suffix(".serial.log"),
        )


@dataclass(frozen=True)
class LaunchOptions:
    ssh_port: int = 2222
    wifi_ssh_port: int = 2223
    telnet_port: int = 2323
    usb_adb_port: int | None = None
    serial_socket: bool = False
    qmp_socket: bool = False


def port(value: int) -> int:
    if not 1 <= value <= 65535:
        raise ValueError("forwarded port must be between 1 and 65535")
    return value


def drive_cache(path: Path) -> str:
    """Use writeback on btrfs, where writethrough's per-write fsync stalls boot."""
    try:
        result = subprocess.run(
            ["stat", "-f", "-c", "%T", str(path)],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return "writethrough"
    return "writeback" if result.stdout.strip() == "btrfs" else "writethrough"


def console_args(
    definition: dict[str, Any], runtime: RuntimePaths, options: LaunchOptions
) -> list[str]:
    serial_index = definition.get("serial_index", 0)
    command = ["-serial", "null"] * serial_index
    if definition.get("dual_serial_console"):
        chardev = (
            f"socket,id=console,path={runtime.serial},server=on,wait=off,mux=on,logfile={runtime.serial_log}"
            if options.serial_socket
            else "stdio,id=console,mux=on,signal=off"
        )
        command.extend(
            [
                "-chardev",
                chardev,
                "-mon",
                "chardev=console,mode=readline",
                "-serial",
                "chardev:console",
                "-serial",
                "chardev:console",
            ]
        )
    elif options.serial_socket:
        command.extend(
            [
                "-chardev",
                f"socket,id=serial{serial_index},path={runtime.serial},server=on,wait=off,logfile={runtime.serial_log}",
                "-serial",
                f"chardev:serial{serial_index}",
                "-monitor",
                "none",
            ]
        )
    else:
        command.extend(["-serial", "mon:stdio"])
    if options.qmp_socket:
        command.extend(["-qmp", f"unix:{runtime.qmp},server=on,wait=off"])
    return command


@dataclass(frozen=True)
class HostForward:
    netdev: str
    port: int
    guest_address: str
    guest_port: int

    def qemu_option(self, override: int | None = None) -> str:
        host = port(self.port if override is None else override)
        return f",hostfwd=tcp:127.0.0.1:{host}-{self.guest_address}:{self.guest_port}"


def host_forwards(network: dict[str, Any], options: LaunchOptions) -> list[HostForward]:
    rules = []
    if usb := network.get("usb"):
        telnet = usb["service"] == "telnet"
        host = options.telnet_port if telnet else options.ssh_port
        rules.append(HostForward("usb", port(host), "192.168.15.244", 23 if telnet else 22))
    if network.get("wifi"):
        host = options.wifi_ssh_port if usb else options.ssh_port
        rules.append(HostForward("wifi", port(host), "", 22))
    return rules


def network_args(
    network: dict[str, Any], options: LaunchOptions, forwards: dict[str, str]
) -> list[str]:
    command = []
    if wifi := network.get("wifi"):
        command.extend(
            [
                "-netdev",
                "user,id=wifi" + forwards["wifi"],
                "-global",
                f"{wifi['device']}.{wifi.get('netdev_property', 'netdev')}=wifi",
            ]
        )
    if usb := network.get("usb"):
        controller = usb["device"]
        command.extend(
            [
                "-netdev",
                (
                    "user,id=usb,net=192.168.15.0/24,"
                    "host=192.168.15.201,dns=192.168.15.3,"
                    "dhcpstart=192.168.15.244" + forwards["usb"]
                ),
                "-global",
                f"{controller}.netdev=usb",
                "-global",
                f"{controller}.mac=ee:19:00:00:00:00",
            ]
        )
    if options.usb_adb_port is not None:
        controller = network.get("usb", {}).get("device")
        if controller not in {"mt8110", "mt8113"}:
            raise ValueError("USB ADB forwarding requires an MT8110 or MT8113 model")
        adb_port = port(options.usb_adb_port)
        command.extend(
            [
                "-chardev",
                f"socket,id=usb-adb,host=127.0.0.1,port={adb_port},server=on,wait=off",
                "-global",
                f"{controller}.usb-adb=usb-adb",
            ]
        )
    return command


def display_args(headless: bool, vnc: str | None) -> list[str]:
    if headless:
        return ["-display", "none"]
    if vnc:
        return ["-vnc", vnc]
    if sys.platform == "darwin":
        return ["-display", "cocoa,show-cursor=on"]
    return []


def launch_command(
    machine: Machine,
    definition: dict[str, Any],
    *,
    runtime: RuntimePaths,
    options: LaunchOptions,
    disk: Path | None = None,
    firmware_dir: Path | None = None,
    forwards: dict[str, str] | None = None,
) -> tuple[list[str], dict[str, Path]]:
    """Build the command and return the host firmware files needed to run it."""
    if not machine.disk.is_file():
        raise ValueError(f"machine disk is missing: {machine.disk}")
    boot_method = definition.get("boot_method", "bios")
    try:
        boot_role = {"bios": "bootloader", "kernel": "kernel"}[boot_method]
    except KeyError:
        raise ValueError(f"unsupported firmware boot method: {boot_method}") from None
    properties = definition.get("machine_firmware_properties", {})
    roles = {boot_role, *properties.values()}
    missing = roles - definition["firmware"].keys()
    if missing:
        raise ValueError(
            f"model catalogue has undefined runtime firmware roles: {', '.join(sorted(missing))}"
        )
    sources = firmware_for(machine.model, definition, machine.firmware_version, roles=roles)
    artifacts = sources
    if firmware_dir is not None:
        artifacts = {role: firmware_dir / path.name for role, path in sources.items()}
        if len(set(artifacts.values())) != len(set(sources.values())):
            raise ValueError("runtime firmware files share a basename")
    cache = drive_cache(machine.disk)
    machine_options = [definition["qemu_machine"]]
    machine_options.extend(
        f"{key}={value}" for key, value in definition.get("machine_properties", {}).items()
    )
    machine_options.extend(f"{key}={artifacts[role]}" for key, role in properties.items())
    if profile := parse_profile(machine.profile, definition):
        machine_options.append(f"device-profile={profile}")
    command = [str(qemu_system(definition))]
    if accel := definition.get("accel"):
        command.extend(["-accel", accel])
    if icount := definition.get("icount"):
        # Keep short stock clockevent deadlines tied to guest execution.
        command.extend(["-icount", icount])
    command.extend(
        [
            "-name",
            machine.directory.name,
            "-machine",
            ",".join(machine_options),
            "-m",
            definition["memory"],
            f"-{boot_method}",
            str(artifacts[boot_role]),
            # The emulated card advertises no write cache. Complete writes durably,
            # except on btrfs where writethrough stalls the first boot.
            "-drive",
            f"file={disk or machine.disk},if=sd,index={definition['drive_index']},format=qcow2,cache={cache}",
        ]
    )
    command.extend(console_args(definition, runtime, options))
    if not definition.get("allow_reboot"):
        command.append("-no-reboot")
    network = definition["network"]
    if forwards is None:
        forwards = {rule.netdev: rule.qemu_option() for rule in host_forwards(network, options)}
    command.extend(network_args(network, options, forwards))
    return command, sources
