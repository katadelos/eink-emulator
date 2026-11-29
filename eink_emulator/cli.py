"""Create, inventory, and launch e-ink emulator machines."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path

from .bases import ensure_base
from .catalogue import load_catalogue, model_definition, parse_profile
from .extensions import LocalCommand, discover_commands
from .firmware import (
    firmware_directory, firmware_for, firmware_source, import_package,
    install_version, installed_versions, inventory,
)
from .images import addons
from .launch import LaunchOptions, RuntimePaths, boot_firmware, display_args, drive_cache, launch_command
from .qemu import QEMU_IMG, QEMU_SYSTEMS, build as build_qemu, require_qemu_tools
from .qmp import QMPError, qmp_status
from .ssh import LOGIN_KEY
from .storage import (
    base_families, create_overlay, disk_info, image_references, machine_directory,
    open_files, read_machine, storage_lock, unused_bases, write_base, write_json,
)
from .workspace import BASES_ROOT, BUILD_ROOT, FIRMWARE_ROOT, MACHINES_ROOT, ROOT


def fail(message: str) -> None:
    raise SystemExit(message)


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
        create_overlay(QEMU_IMG, disk, base)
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


def command_run(args: argparse.Namespace) -> None:
    machine = read_machine(args.name)
    runtime = RuntimePaths.for_machine(machine.directory)
    qmp_hint = f"QMP: python3 {shlex.quote(str(ROOT / 'scripts/eink-qmp.py'))} --machine {args.name} status"
    if not args.dry_run:
        status = qmp_status(runtime.qmp)
        if status is not None:
            print(f"{args.name} is already {status.get('status', 'running')}; reusing the existing QEMU process.")
            print(qmp_hint)
            if runtime.serial.exists():
                print(f"serial socket: {runtime.serial}")
            else:
                print("serial remains attached to the original eink run process")
            return

    definition = model_definition(machine.model)
    options = LaunchOptions(ssh_port=args.ssh_port, wifi_ssh_port=args.wifi_ssh_port,
                            telnet_port=args.telnet_port, usb_adb_port=args.usb_adb_port,
                            serial_socket=args.serial_socket, qmp_socket=args.qmp_socket)
    command = launch_command(machine, definition, artifacts=boot_firmware(machine, definition),
                             disk=machine.disk, cache=drive_cache(machine.disk), runtime=runtime, options=options)
    command.extend(display_args(args.headless, args.vnc))
    command.extend(args.qemu_args)
    if args.dry_run:
        print(shlex.join(command))
        return
    if args.qmp_socket:
        runtime.qmp.unlink(missing_ok=True)
        print(qmp_hint)
    if args.serial_socket:
        if runtime.serial.exists():
            fail(f"serial socket path already exists: {runtime.serial}\n"
                 "Remove it only after confirming that no QEMU process is using it.")
        if runtime.serial_log.exists():
            runtime.serial_log.replace(runtime.serial_log.with_suffix(".log.previous"))
        print(f"serial socket: {runtime.serial}")
    if args.qmp_socket or args.serial_socket:
        sys.stdout.flush()
    require_qemu_tools(Path(command[0]))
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
        for directory in sorted(path for path in MACHINES_ROOT.glob("[!.]*") if path.is_dir()):
            try:
                machine = read_machine(directory.name)
                state = "ready" if machine.disk.is_file() and (ROOT / machine.base).is_file() else "incomplete"
                allocated = human_size(allocated_size(machine.disk)) if machine.disk.is_file() else "-"
                rows.append((directory.name, machine.model, machine.firmware_version or "-", state, allocated, machine.created[:10]))
            except (OSError, ValueError):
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
    directory = read_machine(args.name).directory
    if directory.is_symlink():
        fail(f"refusing to delete a symlinked machine directory: {directory}")
    qmp = RuntimePaths.for_machine(directory).qmp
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
    machine = read_machine(args.name)
    directory = machine.directory
    disk = machine.disk
    if directory.is_symlink() or disk.is_symlink():
        fail(f"refusing to reset a symlinked machine directory or disk: {args.name}")
    if not disk.is_file():
        fail(f"machine disk is missing: {disk}")
    base_name = machine.base
    base = ROOT / base_name
    if not base.is_file():
        fail(f"machine base is missing: {base}")
    if not QEMU_IMG.is_file():
        fail("QEMU image tool is not built; run eink build")
    qmp = RuntimePaths.for_machine(directory).qmp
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
    subprocess.run([str(QEMU_IMG), "info", "--backing-chain", str(base)], check=True, stdout=subprocess.DEVNULL)
    if args.dry_run:
        print(f"would reset {args.name} to {base_name}, discarding all guest changes")
        return

    fd, name = tempfile.mkstemp(prefix=".reset-", suffix=".qcow2", dir=directory)
    os.close(fd)
    temporary = Path(name)
    try:
        create_overlay(QEMU_IMG, temporary, base)
        subprocess.run([str(QEMU_IMG), "check", "-q", "-f", "qcow2", str(temporary)], check=True)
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
    if args.compact or args.prune:
        with storage_lock(BUILD_ROOT):
            if args.compact:
                command_compact(args)
            else:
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

    repair_disk(QEMU_IMG, args.source.resolve(), args.output.resolve())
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


def parser(extensions: dict[str, LocalCommand]) -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="eink", description=__doc__)
    root.add_argument("--version", action="version", version="%(prog)s 0.1.0")
    root.set_defaults(lock_storage=False)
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
    download.set_defaults(handler=command_download, lock_storage=True)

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
    create.set_defaults(handler=command_create, lock_storage=True)

    delete = commands.add_parser("delete", help="delete a stopped machine and prune unused shared bases")
    delete.add_argument("name")
    delete.add_argument("--dry-run", action="store_true", help="show what would be removed")
    delete.set_defaults(handler=command_delete, lock_storage=True)

    reset = commands.add_parser("reset", help="discard guest changes and restore a stopped machine's prepared image")
    reset.add_argument("name")
    reset.add_argument("--dry-run", action="store_true", help="show the reset without changing the machine")
    reset.set_defaults(handler=command_reset, lock_storage=True)

    run = commands.add_parser("run", help="launch a persistent machine")
    run.add_argument("name")
    display = run.add_mutually_exclusive_group()
    display.add_argument("--headless", action="store_true", help="disable graphical output")
    display.add_argument("--vnc", metavar="ENDPOINT", help="use QEMU's VNC display")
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
    repair.set_defaults(handler=command_repair_ssh, lock_storage=True)

    images = commands.add_parser("images", help="list every generated disk image")
    maintenance = images.add_mutually_exclusive_group()
    maintenance.add_argument("--prune", action="store_true", help="remove shared bases no longer used by workspace disks")
    maintenance.add_argument("--compact", action="store_true", help="deduplicate stopped base revisions using shared backing images")
    images.add_argument("--dry-run", action="store_true", help="preview --prune or --compact without changing images")
    images.set_defaults(handler=command_images)
    for name, command in extensions.items():
        commands.add_parser(name, help=command.help, add_help=False)
    return root


def dispatch(argv: list[str]) -> None:
    extensions = discover_commands(ROOT)
    arguments = parser(extensions)
    if argv and argv[0] in extensions:
        script = extensions[argv[0]].script
        os.execv(sys.executable, [sys.executable, str(script), *argv[1:]])

    extra = []
    if argv and argv[0] in {"run", "qemu"} and "--" in argv:
        boundary = argv.index("--")
        argv, extra = argv[:boundary], argv[boundary + 1:]
    args = arguments.parse_args(argv)
    args.qemu_args = extra
    with storage_lock(BUILD_ROOT) if args.lock_storage else nullcontext():
        args.handler(args)


def main() -> None:
    try:
        dispatch(sys.argv[1:])
    except (OSError, ValueError, QMPError, EOFError, argparse.ArgumentError) as error:
        fail(str(error))
    except subprocess.CalledProcessError as error:
        fail(f"command failed with exit status {error.returncode}: {shlex.join(error.cmd)}")
    except KeyboardInterrupt:
        fail("interrupted")


if __name__ == "__main__":
    main()
