"""Create, inventory, and launch e-ink emulator machines."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import ftvdb
from .bases import ensure_base
from .catalogue import load_catalogue, model_definition, parse_profile
from .extensions import LocalCommand, discover_commands
from .firmware import (
    firmware_directory, firmware_for, firmware_source, import_package,
    install_version, installed_versions, inventory,
)
from .images import addons
from .qemu import QEMU_IMG, QEMU_SYSTEMS, build as build_qemu, qemu_system, require_qemu_tools
from .ssh import LOGIN_KEY
from .storage import (
    base_families,
    disk_info,
    image_references,
    open_files,
    storage_lock,
    unused_bases,
    write_base,
    write_json,
)

from .workspace import BASES_ROOT, BUILD_ROOT, FIRMWARE_ROOT, MACHINES_ROOT, ROOT

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def fail(message: str) -> None:
    raise SystemExit(message)


def validate_name(name: str) -> None:
    if not NAME_RE.fullmatch(name):
        fail("machine name must start with a lowercase letter or digit and contain only lowercase letters, digits, '-' or '_'")


def run_checked(command: list[str], **kwargs: Any) -> None:
    subprocess.run(command, check=True, **kwargs)


def machine_directory(name: str) -> Path:
    validate_name(name)
    return MACHINES_ROOT / name


def command_create(args: argparse.Namespace) -> None:
    definition = model_definition(args.model)
    if args.sideloaded:
        if definition["builder"] not in {"aurahd", "forma", "elipsa2e"}:
            fail("--sideloaded is only supported by Kobo Aura HD, Forma and Elipsa 2E")
        definition["sideloaded"] = True
    addon_plan = addons.plan(args.model, jailbreak=args.jailbreak, kual=args.kual,
                             mrpi=args.mrpi, jbsh=args.jbsh, no_opkg=args.no_opkg,
                             opkg_feed=args.opkg_feed, no_motd=args.no_motd)
    if addon_plan:
        definition["addons"] = addon_plan
    profile = parse_profile(args.profile, definition)
    target = machine_directory(args.name)
    if target.exists():
        fail(f"machine already exists: {args.name}")
    version = install_version(args.model, definition, args.firmware) if args.firmware else None
    artifacts = firmware_for(args.model, definition, version)
    base, fingerprint = ensure_base(args.model, definition, artifacts)

    MACHINES_ROOT.mkdir(parents=True, exist_ok=True)
    temporary = MACHINES_ROOT / f".{args.name}.tmp-{os.getpid()}"
    temporary.mkdir()
    try:
        disk = temporary / "disk.qcow2"
        relative_base = os.path.relpath(base, temporary)
        run_checked([str(QEMU_IMG), "create", "-f", "qcow2", "-F", "qcow2", "-b", relative_base, str(disk)])
        manifest = {
            "base": str(base.relative_to(ROOT)),
            "created": datetime.now(timezone.utc).isoformat(),
            "firmware_fingerprint": fingerprint,
            "format": 1,
            "model": args.model,
            "name": args.name,
        }
        if addon_plan:
            manifest["addons"] = addon_plan
        if profile:
            manifest["profile"] = profile
        if version:
            manifest["firmware_version"] = version
        write_json(temporary / "machine.json", manifest)
        temporary.replace(target)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    print(f"created {args.name} ({definition['description']}" + (f", firmware {version})" if version else ")"))
    print(f"run it with: eink run {args.name}")
    if addon_plan and addon_plan.get("jbsh"):
        print("jb.sh runs during the first boot, before the framework starts")
    if addon_plan and addon_plan.get("opkg"):
        print(f"opkg and its default packages install on first boot from {addon_plan['opkg']['feed']}")
    if definition["network"].get("usb", {}).get("service") == "ssh":
        print(f"SSH over USB: ssh -i {shlex.quote(str(LOGIN_KEY))} -p 2222 root@127.0.0.1")
        print("SSH over Wi-Fi: port 2223 on the Kindle-QEMU network")


def read_machine(name: str) -> tuple[Path, dict[str, Any]]:
    directory = machine_directory(name)
    manifest = directory / "machine.json"
    try:
        value = json.loads(manifest.read_text())
    except FileNotFoundError:
        fail(f"machine not found: {name}")
    except json.JSONDecodeError as error:
        fail(f"invalid machine manifest for {name}: {error}")
    return directory, value


def port(value: int) -> int:
    if not 1 <= value <= 65535:
        fail("SSH port must be between 1 and 65535")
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


def launch_command(args: argparse.Namespace) -> list[str]:
    directory, manifest = read_machine(args.name)
    model = manifest.get("model")
    definition = model_definition(model)
    # Only files passed directly to QEMU are required to launch a saved disk.
    boot_method = definition.get("boot_method", "bios")
    if boot_method not in {"bios", "kernel"}:
        fail(f"unsupported firmware boot method: {boot_method}")
    boot_role = "kernel" if boot_method == "kernel" else "bootloader"
    runtime_roles = {boot_role, *definition.get("machine_firmware_properties", {}).values()}
    if model == "kindle-paperwhite-4":
        runtime_roles.update({"storage_bios", "falcon_bios"})
    missing_roles = runtime_roles - definition["firmware"].keys()
    if missing_roles:
        fail(f"model catalogue has undefined runtime firmware roles: {', '.join(sorted(missing_roles))}")
    runtime_definition = definition | {
        "firmware": {
            role: candidates for role, candidates in definition["firmware"].items()
            if role in runtime_roles
        },
    }
    version = manifest.get("firmware_version")
    if version is not None and not (isinstance(version, str) and ftvdb.valid_version(version)):
        fail(f"invalid firmware version in machine manifest: {args.name}")
    artifacts = firmware_for(model, runtime_definition, version)
    disk = directory / "disk.qcow2"
    if not disk.is_file():
        fail(f"machine disk is missing: {disk}")
    machine_options = [definition["qemu_machine"]]
    machine_options.extend(
        f"{property_name}={value}"
        for property_name, value in definition.get("machine_properties", {}).items()
    )
    for property_name, artifact_role in definition.get(
        "machine_firmware_properties", {}
    ).items():
        try:
            machine_options.append(f"{property_name}={artifacts[artifact_role]}")
        except KeyError:
            fail(
                f"model catalogue maps machine property '{property_name}' "
                f"to missing firmware role '{artifact_role}'"
            )
    supported_profiles = definition.get("device_profiles", [])
    if supported_profiles:
        profile = manifest.get("profile")
        if profile not in supported_profiles:
            fail(f"machine profile is missing or invalid: {args.name}")
        machine_options.append(f"device-profile={profile}")
    if model == "kindle-paperwhite-4":
        machine_options.extend([
            f"storage-bios={artifacts['storage_bios']}",
            f"falcon-bios={artifacts['falcon_bios']}",
        ])
    command = [str(qemu_system(definition))]
    if accel := definition.get("accel"):
        command.extend(["-accel", accel])
    if icount := definition.get("icount"):
        # Keep short stock clockevent deadlines tied to guest execution.
        command.extend(["-icount", icount])
    command.extend([
        "-name", args.name,
        "-machine", ",".join(machine_options),
        "-m", definition["memory"],
        f"-{boot_method}", str(artifacts[boot_role]),
        # The emulated card advertises no write cache. Complete writes durably,
        # except on btrfs where writethrough stalls the first boot.
        "-drive", f"file={disk},if=sd,index={definition['drive_index']},format=qcow2,cache={drive_cache(disk)}",
    ])
    runtime = runtime_paths(directory)
    serial_index = definition.get("serial_index", 0)
    for _ in range(serial_index):
        command.extend(["-serial", "null"])
    if model in {"kobo-mini", "kobo-touch", "kobo-glo", "kobo-aura-hd"}:
        chardev = (
            f"socket,id=console,path={runtime['serial']},server=on,wait=off,mux=on,logfile={runtime['serial_log']}"
            if args.serial_socket
            else "stdio,id=console,mux=on,signal=off"
        )
        command.extend([
            "-chardev", chardev,
            "-mon", "chardev=console,mode=readline",
            "-serial", "chardev:console",
            "-serial", "chardev:console",
        ])
    elif args.serial_socket:
        command.extend([
            "-chardev",
            f"socket,id=serial{serial_index},path={runtime['serial']},server=on,wait=off,logfile={runtime['serial_log']}",
            "-serial", f"chardev:serial{serial_index}",
            "-monitor", "none",
        ])
    else:
        command.extend(["-serial", "mon:stdio"])
    if args.qmp_socket:
        command.extend(["-qmp", f"unix:{runtime['qmp']},server=on,wait=off"])
    if not definition.get("allow_reboot"):
        command.append("-no-reboot")
    network = definition["network"]
    if wifi := network.get("wifi"):
        ssh_port = port(args.wifi_ssh_port if "usb" in network else args.ssh_port)
        command.extend([
            "-netdev", f"user,id=wifi,hostfwd=tcp:127.0.0.1:{ssh_port}-:22",
            "-global", f"{wifi['device']}.{wifi.get('netdev_property', 'netdev')}=wifi",
        ])
    if usb := network.get("usb"):
        controller = usb["device"]
        if usb["service"] == "telnet":
            forwarded_port = port(args.telnet_port)
            guest_port = 23
        else:
            forwarded_port = port(args.ssh_port)
            guest_port = 22
        command.extend([
            "-netdev",
            (
                "user,id=usb,net=192.168.15.0/24,"
                "host=192.168.15.201,dns=192.168.15.3,"
                "dhcpstart=192.168.15.244,"
                f"hostfwd=tcp:127.0.0.1:{forwarded_port}-192.168.15.244:{guest_port}"
            ),
            "-global", f"{controller}.netdev=usb",
            "-global", f"{controller}.mac=ee:19:00:00:00:00",
        ])
    if args.usb_adb_port is not None:
        controller = network.get("usb", {}).get("device")
        if controller not in {"mt8110", "mt8113"}:
            fail("USB ADB forwarding requires an MT8110 or MT8113 model")
        adb_port = port(args.usb_adb_port)
        command.extend([
            "-chardev",
            f"socket,id=usb-adb,host=127.0.0.1,port={adb_port},server=on,wait=off",
            "-global", f"{controller}.usb-adb=usb-adb",
        ])
    if args.headless:
        command.extend(["-display", "none"])
    elif args.vnc:
        command.extend(["-vnc", args.vnc])
    elif sys.platform == "darwin":
        command.extend(["-display", "cocoa,show-cursor=on"])
    return command + list(args.qemu_args)


def runtime_paths(directory: Path) -> dict[str, Path]:
    name = directory.name
    return {
        "qmp": directory / f"{name}.qmp.sock",
        "serial": directory / f"{name}.serial.sock",
        "serial_log": directory / f"{name}.serial.log",
    }


def qmp_status(path: Path) -> dict[str, Any] | None:
    client = socket.socket(socket.AF_UNIX)
    client.settimeout(1.0)
    try:
        client.connect(str(path))
    except (FileNotFoundError, ConnectionRefusedError):
        client.close()
        return None
    except OSError as error:
        client.close()
        fail(f"cannot inspect existing QMP socket {path}: {error}")

    stream = client.makefile("rwb", buffering=0)
    try:
        greeting = json.loads(stream.readline())
        if "QMP" not in greeting:
            fail(f"unexpected data on existing QMP socket: {path}")
        for request_id, command in enumerate(("qmp_capabilities", "query-status"), 1):
            stream.write(json.dumps({"execute": command, "id": request_id}).encode() + b"\n")
            while True:
                response = json.loads(stream.readline())
                if response.get("id") != request_id:
                    continue
                if "error" in response:
                    fail(f"existing QMP socket rejected {command}: {response['error']}")
                if command == "query-status":
                    result = response.get("return")
                    return result if isinstance(result, dict) else {}
                break
    except (OSError, TimeoutError, json.JSONDecodeError) as error:
        fail(f"existing QMP socket is unresponsive: {path}: {error}")
    finally:
        stream.close()
        client.close()
    return {}


def attach_existing(directory: Path, status: dict[str, Any]) -> None:
    state = status.get("status", "running")
    print(f"{directory.name} is already {state}; reusing the existing QEMU process.")
    runtime = runtime_paths(directory)
    print(f"QMP: python3 {shlex.quote(str(ROOT / 'scripts/eink-qmp.py'))} --machine {directory.name} status")
    if runtime["serial"].exists():
        print(f"serial socket: {runtime['serial']}")
    else:
        print("serial remains attached to the original eink run process")


def command_run(args: argparse.Namespace) -> None:
    directory, manifest = read_machine(args.name)
    runtime = runtime_paths(directory)
    if not args.dry_run:
        status = qmp_status(runtime["qmp"])
        if status is not None:
            attach_existing(directory, status)
            return

    command = launch_command(args)
    if args.dry_run:
        print(shlex.join(command))
        return
    definition = model_definition(manifest.get("model"))
    qemu = qemu_system(definition)
    if args.qmp_socket:
        runtime["qmp"].unlink(missing_ok=True)
        print(f"QMP: python3 {shlex.quote(str(ROOT / 'scripts/eink-qmp.py'))} --machine {directory.name} status")
    if args.serial_socket:
        if runtime["serial"].exists():
            fail(
                f"serial socket path already exists: {runtime['serial']}\n"
                "Remove it only after confirming that no QEMU process is using it."
            )
        if runtime["serial_log"].exists():
            runtime["serial_log"].replace(
                runtime["serial_log"].with_suffix(".log.previous")
            )
        print(f"serial socket: {runtime['serial']}")
    if args.qmp_socket or args.serial_socket:
        sys.stdout.flush()
    require_qemu_tools(qemu)
    os.execv(command[0], command)


def command_qemu(args: argparse.Namespace) -> None:
    if not args.qemu_args:
        fail("QEMU arguments are required after '--'")
    qemu = QEMU_SYSTEMS[args.arch]
    command = [str(qemu), *args.qemu_args]
    if args.dry_run:
        print(shlex.join(command))
        return
    require_qemu_tools(qemu)
    os.execv(command[0], command)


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
    backing = value.get("backing-filename") or "-"
    return value.get("virtual-size"), Path(backing).name if backing != "-" else backing


def print_table(headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> None:
    widths = [len(header) for header in headers]
    for row in rows:
        widths = [max(width, len(cell)) for width, cell in zip(widths, row)]
    print("  ".join(header.ljust(width) for header, width in zip(headers, widths)))
    print("  ".join("-" * width for width in widths))
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)))


def command_list(_: argparse.Namespace) -> None:
    rows: list[tuple[str, ...]] = []
    if MACHINES_ROOT.is_dir():
        for directory in sorted(path for path in MACHINES_ROOT.iterdir() if path.is_dir() and not path.name.startswith(".")):
            try:
                manifest = json.loads((directory / "machine.json").read_text())
                disk = directory / "disk.qcow2"
                state = "ready" if disk.is_file() and (ROOT / manifest["base"]).is_file() else "incomplete"
                allocated = human_size(allocated_size(disk)) if disk.is_file() else "-"
                rows.append((directory.name, str(manifest.get("model", "?")), str(manifest.get("firmware_version", "-")),
                             state, allocated, str(manifest.get("created", "-"))[:10]))
            except (OSError, KeyError, json.JSONDecodeError):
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
    print(f"\nMachine overlays: {human_size(totals['overlays'])}; "
          f"shared bases: {human_size(totals['bases'])}; "
          f"other machine/image files: {human_size(totals['other'])}.")
    print(f"Total allocated: {human_size(sum(totals.values()))} "
          "(shared bases counted once; excludes imported firmware and build files).")


def prune_bases(paths: list[Path], *, dry_run: bool) -> None:
    allocated = sum(allocated_size(path) for path in paths)
    for path in paths:
        if not dry_run:
            path.unlink()
            path.with_suffix(".json").unlink(missing_ok=True)
        print(f"{'would remove' if dry_run else 'removed'} {path.relative_to(ROOT)}")
    action = "Would reclaim" if dry_run else "Reclaimed"
    print(f"{action} {human_size(allocated)} from {len(paths)} unused base images.")


def command_delete(args: argparse.Namespace) -> None:
    directory, _ = read_machine(args.name)
    if directory.is_symlink():
        fail(f"refusing to delete a symlinked machine directory: {directory}")
    qmp = runtime_paths(directory)["qmp"]
    if qmp.exists() and qmp_status(qmp) is not None:
        fail(f"machine is still running: {args.name}; stop it before deleting it")
    references = image_references(ROOT, QEMU_IMG, excluding=directory.resolve())
    files = [path for path in directory.rglob("*") if path.is_file()]
    if any(path.resolve() in references for path in files):
        fail(f"another disk depends on machine {args.name}; cannot delete it")
    if open_files(files):
        fail(f"machine files are still in use: {args.name}; stop it before deleting it")
    bases = unused_bases(ROOT, references)
    if not args.dry_run:
        shutil.rmtree(directory)
    print(f"{'would delete' if args.dry_run else 'deleted'} machine {args.name}")
    prune_bases(bases, dry_run=args.dry_run)


def command_reset(args: argparse.Namespace) -> None:
    directory, manifest = read_machine(args.name)
    disk = directory / "disk.qcow2"
    if directory.is_symlink() or disk.is_symlink():
        fail(f"refusing to reset a symlinked machine directory or disk: {args.name}")
    if not disk.is_file():
        fail(f"machine disk is missing: {disk}")
    base_name = manifest.get("base")
    if not isinstance(base_name, str) or not base_name:
        fail(f"machine manifest has no valid base: {args.name}")
    base = ROOT / base_name
    if not base.is_file():
        fail(f"machine base is missing: {base}")
    if not QEMU_IMG.is_file():
        fail("QEMU image tool is not built; run eink build")
    qmp = runtime_paths(directory)["qmp"]
    if qmp.exists() and qmp_status(qmp) is not None:
        fail(f"machine is still running: {args.name}; stop it before resetting it")
    if open_files([disk]):
        fail(f"machine disk is still in use: {args.name}; stop it before resetting it")
    # Exclude only the disk: snapshots inside this directory must also block
    # replacement when they depend on the current overlay's contents.
    references = image_references(ROOT, QEMU_IMG, excluding=disk)
    if disk.resolve() in references:
        fail(f"another disk depends on machine {args.name}; cannot reset it")
    # Check the complete prepared-image chain, including with --dry-run.
    run_checked([str(QEMU_IMG), "info", "--backing-chain", str(base)], stdout=subprocess.DEVNULL)
    if args.dry_run:
        print(f"would reset {args.name} to {base_name}, discarding all guest changes")
        return

    fd, name = tempfile.mkstemp(prefix=".reset-", suffix=".qcow2", dir=directory)
    os.close(fd)
    temporary = Path(name)
    try:
        relative_base = os.path.relpath(base.resolve(), directory.resolve())
        run_checked([str(QEMU_IMG), "create", "-q", "-f", "qcow2", "-F", "qcow2",
                     "-b", relative_base, str(temporary)])
        run_checked([str(QEMU_IMG), "check", "-q", "-f", "qcow2", str(temporary)])
        if open_files([disk]):
            fail(f"machine disk is still in use: {args.name}; stop it before resetting it")
        temporary.replace(disk)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"reset {args.name} to its prepared image; all guest changes discarded")
    print(f"run it with: eink run {args.name}")


def command_images(args: argparse.Namespace) -> None:
    if args.dry_run and not (args.prune or args.compact):
        fail("--dry-run requires --prune or --compact")
    if args.compact:
        command_compact(args)
        return
    if args.prune:
        references = image_references(ROOT, QEMU_IMG)
        prune_bases(unused_bases(ROOT, references), dry_run=args.dry_run)
        return
    paths = sorted(BASES_ROOT.glob("*.qcow2")) if BASES_ROOT.is_dir() else []
    if MACHINES_ROOT.is_dir():
        paths.extend(sorted(MACHINES_ROOT.glob("*/disk.qcow2")))
    rows: list[tuple[str, ...]] = []
    for path in paths:
        virtual, backing = image_info(path)
        rows.append((str(path.relative_to(ROOT)), human_size(virtual), human_size(allocated_size(path)), backing))
    if rows:
        print_table(("IMAGE", "VIRTUAL", "ALLOCATED", "BACKING"), rows)
    else:
        print("No generated images.")
    print_storage_summary()


def command_repair_ssh(args: argparse.Namespace) -> None:
    from .ssh_repair import repair_disk

    try:
        repair_disk(QEMU_IMG, args.source.resolve(), args.output.resolve())
    except ValueError as error:
        fail(str(error))
    print(f"Repaired disk: {args.output}")
    print("Cold-boot this disk. Saved RAM from the source disk cannot be restored with it.")


def command_compact(args: argparse.Namespace) -> None:
    families = base_families(ROOT, QEMU_IMG)
    pairs = [(path, paths[0]) for paths in families.values() for path in paths[1:]]
    if not args.dry_run and open_files([path for path, _ in pairs]):
        fail("shared bases are in use; stop their machines before compacting")
    reclaimed = 0
    for path, backing in pairs:
        if args.dry_run:
            print(f"would layer {path.name} on {backing.name}")
            continue
        before = allocated_size(path)
        write_base(QEMU_IMG, path, "qcow2", path, backing=backing)
        saved = before - allocated_size(path)
        reclaimed += saved
        print(f"{path.name}: reclaimed {human_size(saved)}", flush=True)
    if args.dry_run:
        print(f"Would compact {len(pairs)} base images; exact savings require comparing disk contents.")
    else:
        print(f"Reclaimed {human_size(reclaimed)} from shared base images.")
        print_storage_summary()


def command_models(_: argparse.Namespace) -> None:
    rows = [
        (
            name,
            value["description"],
            " | ".join(value.get("device_profiles", [])) or "-",
        )
        for name, value in sorted(load_catalogue().items())
    ]
    print_table(("MODEL", "DEVICE", "PROFILES"), rows)


def command_firmware(_: argparse.Namespace) -> None:
    rows: list[tuple[str, ...]] = []
    catalogue = load_catalogue()
    for model, definition in sorted(catalogue.items()):
        directory = FIRMWARE_ROOT / model
        for item in inventory(definition, directory):
            expected = " | ".join(str(path.relative_to(ROOT)) for path in item.candidates)
            rows.append((model, item.role, "required" if item.required else "optional", item.status, expected))
    print_table(("MODEL", "ARTIFACT", "NEED", "STATUS", "PATH"), rows)
    downloaded = [
        (directory.parent.name, directory.name, status, str(directory.relative_to(ROOT)))
        for model, definition in sorted(catalogue.items())
        for directory, status in installed_versions(model, definition).items()
    ]
    if downloaded:
        print("\nDownloaded firmware versions (use with create --firmware VERSION):")
        print_table(("MODEL", "VERSION", "STATUS", "PATH"), downloaded)


def command_versions(args: argparse.Namespace) -> None:
    definition = model_definition(args.model)
    source = firmware_source(args.model, definition)
    available = source.releases()
    installed = {path.name: status for path, status in installed_versions(args.model, definition).items()}
    rows = [
        (release.version, str(release.code), release.uploaded or "-",
         installed.get(release.version, "-"))
        for release in reversed(available)
    ]
    if rows:
        print_table(("VERSION", "BUILD", "RELEASED", "STATUS"), rows)
    else:
        print(f"{source.name} lists no firmware for {args.model}.")
    for version in sorted(installed.keys() - {release.version for release in available}):
        print(f"{version}: {installed[version]}, no longer listed by {source.name}")


def command_download(args: argparse.Namespace) -> None:
    definition = model_definition(args.model)
    version = install_version(args.model, definition, args.version)
    print(f"{definition['description']} firmware {version}: {firmware_directory(args.model, version).relative_to(ROOT)}")
    profiles = definition.get("device_profiles", [])
    profile = f" --profile {profiles[0]}" if profiles else ""
    print(f"create a machine with: eink create NAME --model {args.model}{profile} --firmware {version}")


def command_import(args: argparse.Namespace) -> None:
    definition = model_definition(args.model)
    package = Path(args.package).resolve()
    destination = FIRMWARE_ROOT / args.model
    installed = import_package(args.model, definition, package, destination)
    print(f"imported {definition['description']} firmware:")
    for role, path in installed.items():
        print(f"  {role}: {path.relative_to(ROOT)}")


def parser(extensions: dict[str, LocalCommand] | None = None) -> argparse.ArgumentParser:
    if extensions is None:
        extensions = discover_commands(ROOT)
    root = argparse.ArgumentParser(prog="eink", description=__doc__)
    root.add_argument("--version", action="version", version="%(prog)s 0.1.0")
    commands = root.add_subparsers(dest="command", required=True)

    build = commands.add_parser("build", help="build QEMU and its image tool")
    build.set_defaults(handler=lambda _: build_qemu())

    models = commands.add_parser("models", help="list supported models")
    models.set_defaults(handler=command_models)

    firmware = commands.add_parser("firmware", help="show required bring-your-own firmware")
    firmware.set_defaults(handler=command_firmware)

    import_package = commands.add_parser(
        "import", help="import a vendor firmware update package or extracted Tolino update"
    )
    import_package.add_argument("package")
    import_package.add_argument("--model", required=True)
    import_package.set_defaults(handler=command_import)

    versions = commands.add_parser("versions", help="list firmware versions available for download")
    versions.add_argument("--model", required=True)
    versions.set_defaults(handler=command_versions)

    download = commands.add_parser("download", help="download and import a firmware version from FTVDB or Kobo")
    download.add_argument("version", help="firmware version, such as 5.20.1, or 'latest'")
    download.add_argument("--model", required=True)
    download.set_defaults(handler=command_download)

    create = commands.add_parser("create", help="create a persistent machine")
    create.add_argument("name")
    create.add_argument("--model", required=True)
    create.add_argument("--profile", help="hardware profile; required for models that expose profiles")
    create.add_argument(
        "--firmware", metavar="VERSION",
        help="use a specific firmware version (or 'latest'), downloading it if needed",
    )
    create.add_argument(
        "--sideloaded", action="store_true",
        help="initialize Kobo Aura HD, Forma or Elipsa 2E in offline sideloaded mode, skipping setup",
    )
    create.add_argument("--jailbreak", action="store_true", help="prepare Kindle developer update key, debug/exec flags and root helper")
    create.add_argument("--kual", action="store_true", help="pre-install pinned KUAL (includes --jailbreak)")
    create.add_argument("--mrpi", action="store_true", help="pre-install pinned MRPI (includes --kual and --jailbreak)")
    create.add_argument("--jbsh", action="store_true",
                        help="jailbreak with the pinned jb.sh during the first boot (Paperwhite 2 and later)")
    create.add_argument("--no-opkg", "-no-opkg", action="store_true",
                        help="skip opkg and its default packages on Kindle")
    create.add_argument("--opkg-feed", metavar="URL",
                        help=f"opkg feed root for Kindle (default: {addons.OPKG_FEED})")
    create.add_argument("--no-motd", action="store_true",
                        help="keep the stock Kindle login message instead of the emulator banner")
    create.set_defaults(handler=command_create)

    delete = commands.add_parser("delete", help="delete a stopped machine and prune unused shared bases")
    delete.add_argument("name")
    delete.add_argument("--dry-run", action="store_true", help="show what would be removed")
    delete.set_defaults(handler=command_delete)

    reset = commands.add_parser("reset", help="discard guest changes and restore a stopped machine's prepared image")
    reset.add_argument("name")
    reset.add_argument("--dry-run", action="store_true", help="show the reset without changing the machine")
    reset.set_defaults(handler=command_reset)

    run = commands.add_parser("run", help="launch a persistent machine")
    run.add_argument("name")
    run.add_argument("--headless", action="store_true", help="disable graphical output")
    run.add_argument("--vnc", metavar="ENDPOINT", help="use QEMU's VNC display")
    run.add_argument("--ssh-port", type=int, default=2222, help="host USB SSH port, or Wi-Fi SSH port on Wi-Fi-only models (default: 2222)")
    run.add_argument("--wifi-ssh-port", type=int, default=2223, help="host Wi-Fi SSH port when USB networking is also configured (default: 2223)")
    run.add_argument("--telnet-port", type=int, default=2323, help="host USB telnet forwarding port for Kobos (default: 2323)")
    run.add_argument("--usb-adb-port", type=int, help="host localhost port for an MT8110/MT8113 USB ADB function")
    run.add_argument("--serial-socket", action="store_true", help="redirect serial to an instance-scoped Unix socket and log instead of this terminal")
    run.add_argument("--qmp-socket", action="store_true", help="expose QMP on an instance-scoped Unix socket")
    run.add_argument("--dry-run", action="store_true", help="print the QEMU command")
    run.set_defaults(handler=command_run)

    qemu = commands.add_parser("qemu", help="launch an ephemeral raw QEMU machine")
    qemu.add_argument("--arch", choices=sorted(QEMU_SYSTEMS), default="arm")
    qemu.add_argument("--dry-run", action="store_true", help="print the QEMU command")
    qemu.set_defaults(handler=command_qemu)

    machines = commands.add_parser("list", help="list persistent machines")
    machines.set_defaults(handler=command_list)

    repair = commands.add_parser("repair-ssh", help="copy a stopped QCOW2 disk and install the current SSH login key")
    repair.add_argument("source", type=Path)
    repair.add_argument("output", type=Path, help="new standalone QCOW2 disk for cold boot")
    repair.set_defaults(handler=command_repair_ssh)

    images = commands.add_parser("images", help="list every generated disk image")
    maintenance = images.add_mutually_exclusive_group()
    maintenance.add_argument("--prune", action="store_true", help="remove shared bases no longer used by workspace disks")
    maintenance.add_argument("--compact", action="store_true", help="deduplicate stopped base revisions using shared backing images")
    images.add_argument("--dry-run", action="store_true", help="preview --prune or --compact without changing images")
    images.set_defaults(handler=command_images)
    for name, command in extensions.items():
        commands.add_parser(name, help=command.help, add_help=False)
    return root


def main() -> None:
    try:
        extensions = discover_commands(ROOT)
        arguments = parser(extensions)
        if len(sys.argv) > 1 and sys.argv[1] in extensions:
            script = extensions[sys.argv[1]].script
            os.execv(sys.executable, [sys.executable, str(script), *sys.argv[2:]])
    except (OSError, ValueError, argparse.ArgumentError) as error:
        fail(str(error))
    args, extra = arguments.parse_known_args()
    if extra:
        if args.command not in {"qemu", "run"} or extra[0] != "--":
            fail("unrecognized arguments: " + " ".join(extra))
        extra = extra[1:]
    args.qemu_args = extra
    try:
        changes_storage = args.command in {"create", "delete", "reset", "download", "repair-ssh"} or (
            args.command == "images" and (args.prune or args.compact)
        )
        with storage_lock(BUILD_ROOT) if changes_storage else nullcontext():
            args.handler(args)
    except (OSError, ValueError, EOFError) as error:
        fail(str(error))
    except subprocess.CalledProcessError as error:
        fail(f"command failed with exit status {error.returncode}: {shlex.join(error.cmd)}")
    except KeyboardInterrupt:
        fail("interrupted")


if __name__ == "__main__":
    main()
