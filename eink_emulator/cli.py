"""Create, inventory, and launch e-ink emulator machines."""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from . import listing
from .catalogue import model_definition
from .extensions import LocalCommand, discover_commands
from .firmware import firmware_directory, import_package, install_version
from .images import addons
from .instances import create_machine, delete_machine, reset_machine
from .launch import LaunchOptions, RuntimePaths, display_args, launch_command
from .listing import allocated_size, human_size, print_storage_summary
from .qemu import QEMU_IMG, QEMU_SYSTEMS, require_qemu_tools
from .qemu import build as build_qemu
from .qmp import QMPError, qmp_status
from .ssh import LOGIN_KEY
from .storage import (
    base_families,
    image_references,
    open_files,
    read_machine,
    storage_lock,
    unused_bases,
    write_base,
)
from .workspace import FIRMWARE_ROOT, ROOT


@storage_lock()
def command_create(args: argparse.Namespace) -> None:
    definition = model_definition(args.model)
    if args.sideloaded:
        definition["sideloaded"] = True
    addon_plan = addons.plan(
        args.model,
        jailbreak=args.jailbreak,
        kual=args.kual,
        mrpi=args.mrpi,
        jbsh=args.jbsh,
        no_opkg=args.no_opkg,
        opkg_feed=args.opkg_feed,
        no_motd=args.no_motd,
    )
    if addon_plan:
        definition["addons"] = addon_plan
    machine = create_machine(
        args.name, args.model, definition, profile=args.profile, firmware=args.firmware
    )
    version = f", firmware {machine.firmware_version}" if machine.firmware_version else ""
    print(f"created {args.name} ({definition['description']}{version})")
    print(f"run it with: eink run {args.name}")
    if addon_plan and addon_plan.get("jbsh"):
        print("jb.sh runs during the first boot, before the framework starts")
    if addon_plan and addon_plan.get("opkg"):
        print(
            f"opkg and its default packages install on first boot from {addon_plan['opkg']['feed']}"
        )
    if definition["network"].get("usb", {}).get("service") == "ssh":
        print(f"SSH over USB: ssh -i {shlex.quote(str(LOGIN_KEY))} -p 2222 root@127.0.0.1")
        print("SSH over Wi-Fi: port 2223 on the Kindle-QEMU network")


def command_run(args: argparse.Namespace) -> None:
    machine = read_machine(args.name)
    runtime = RuntimePaths.for_machine(machine.directory)
    qmp_hint = f"QMP: python3 {shlex.quote(str(ROOT / 'scripts/eink-qmp.py'))} --machine {args.name} status"
    status = None if args.dry_run else qmp_status(runtime.qmp)
    if status is not None:
        print(
            f"{args.name} is already {status.get('status', 'running')}; reusing the existing QEMU process."
        )
        print(qmp_hint)
        if runtime.serial.exists():
            print(f"serial socket: {runtime.serial}")
        else:
            print("serial remains attached to the original eink run process")
        return

    definition = model_definition(machine.model)
    options = LaunchOptions(
        ssh_port=args.ssh_port,
        wifi_ssh_port=args.wifi_ssh_port,
        telnet_port=args.telnet_port,
        usb_adb_port=args.usb_adb_port,
        serial_socket=args.serial_socket,
        qmp_socket=args.qmp_socket,
    )
    command, _ = launch_command(machine, definition, runtime=runtime, options=options)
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
            raise SystemExit(
                f"serial socket path already exists: {runtime.serial}\n"
                "Remove it only after confirming that no QEMU process is using it."
            )
        if runtime.serial_log.exists():
            runtime.serial_log.replace(runtime.serial_log.with_suffix(".log.previous"))
        print(f"serial socket: {runtime.serial}")
    exec_qemu(command)


def command_qemu(args: argparse.Namespace) -> None:
    if not args.qemu_args:
        raise SystemExit("QEMU arguments are required after '--'")
    qemu = QEMU_SYSTEMS[args.arch]
    command = [str(qemu), *args.qemu_args]
    if args.dry_run:
        print(shlex.join(command))
        return
    exec_qemu(command)


def exec_qemu(command: list[str]) -> None:
    require_qemu_tools(Path(command[0]))
    sys.stdout.flush()
    os.execv(command[0], command)


def prune_bases(paths: list[Path], *, dry_run: bool) -> None:
    allocated = sum(allocated_size(path) for path in paths)
    for path in paths:
        if not dry_run:
            path.unlink()
            path.with_suffix(".json").unlink(missing_ok=True)
        print(f"{'would remove' if dry_run else 'removed'} {path.relative_to(ROOT)}")
    action = "Would reclaim" if dry_run else "Reclaimed"
    print(f"{action} {human_size(allocated)} from {len(paths)} unused base images.")


@storage_lock()
def command_delete(args: argparse.Namespace) -> None:
    bases = delete_machine(read_machine(args.name), dry_run=args.dry_run)
    print(f"{'would delete' if args.dry_run else 'deleted'} machine {args.name}")
    prune_bases(bases, dry_run=args.dry_run)


@storage_lock()
def command_reset(args: argparse.Namespace) -> None:
    machine = read_machine(args.name)
    reset_machine(machine, dry_run=args.dry_run)
    if args.dry_run:
        print(f"would reset {args.name} to {machine.base}, discarding all guest changes")
    else:
        print(f"reset {args.name} to its prepared image; all guest changes discarded")
        print(f"run it with: eink run {args.name}")


@storage_lock()
def command_prune(args: argparse.Namespace) -> None:
    references = image_references(ROOT, QEMU_IMG)
    prune_bases(unused_bases(ROOT, references), dry_run=args.dry_run)


@storage_lock()
def command_repair_ssh(args: argparse.Namespace) -> None:
    from .ssh_repair import repair_disk

    repair_disk(QEMU_IMG, args.source.resolve(), args.output.resolve())
    print(f"Repaired disk: {args.output}")
    print("Cold-boot this disk. Saved RAM from the source disk cannot be restored with it.")


@storage_lock()
def command_compact(args: argparse.Namespace) -> None:
    families = base_families(ROOT, QEMU_IMG)
    pairs = [(path, paths[0]) for paths in families.values() for path in paths[1:]]
    if not args.dry_run and open_files([path for path, _ in pairs]):
        raise SystemExit("shared bases are in use; stop their machines before compacting")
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
        print(
            f"Would compact {len(pairs)} base images; exact savings require comparing disk contents."
        )
    else:
        print(f"Reclaimed {human_size(reclaimed)} from shared base images.")
        print_storage_summary()


@storage_lock()
def command_download(args: argparse.Namespace) -> None:
    definition = model_definition(args.model)
    version, _ = install_version(args.model, definition, args.version)
    print(
        f"{definition['description']} firmware {version}: {firmware_directory(args.model, version).relative_to(ROOT)}"
    )
    profiles = definition.get("device_profiles", [])
    profile = f" --profile {profiles[0]}" if profiles else ""
    print(
        f"create a machine with: eink create NAME --model {args.model}{profile} --firmware {version}"
    )


@storage_lock()
def command_import(args: argparse.Namespace) -> None:
    definition = model_definition(args.model)
    package = args.package.resolve()
    destination = FIRMWARE_ROOT / args.model
    installed = import_package(args.model, definition, package, destination)
    print(f"imported {definition['description']} firmware:")
    for role, path in installed.items():
        print(f"  {role}: {path.relative_to(ROOT)}")


def parser(extensions: dict[str, LocalCommand]) -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="eink", description=__doc__)
    root.add_argument("--version", action="version", version="%(prog)s 0.1.0")
    commands = root.add_subparsers(dest="command", required=True)

    def command(
        name: str, handler: Callable[[argparse.Namespace], None], help_text: str
    ) -> argparse.ArgumentParser:
        subparser = commands.add_parser(name, help=help_text)
        subparser.set_defaults(handler=handler)
        return subparser

    command("build", lambda _: build_qemu(), "build QEMU and its image tool")
    command("models", listing.models, "list supported models")
    command("firmware", listing.firmware, "show required bring-your-own firmware")
    importer = command(
        "import",
        command_import,
        "import a vendor firmware update package or extracted Tolino update",
    )
    importer.add_argument("package", type=Path)
    importer.add_argument("--model", required=True)

    versions = command(
        "versions", listing.versions, "list firmware versions available for download"
    )
    versions.add_argument("--model", required=True)

    download = command(
        "download", command_download, "download and import a firmware version from FTVDB or Kobo"
    )
    download.add_argument("version", help="firmware version, such as 5.20.1, or 'latest'")
    download.add_argument("--model", required=True)

    create = command("create", command_create, "create a persistent machine")
    create.add_argument("name")
    create.add_argument("--model", required=True)
    create.add_argument(
        "--profile", help="hardware profile; required for models that expose profiles"
    )
    create.add_argument(
        "--firmware",
        metavar="VERSION",
        help="use a specific firmware version (or 'latest'), downloading it if needed",
    )
    create.add_argument(
        "--sideloaded",
        action="store_true",
        help="skip account setup on Kobo models that support offline sideloaded mode",
    )
    create.add_argument(
        "--jailbreak",
        action="store_true",
        help="prepare Kindle developer update key, debug/exec flags and root helper",
    )
    create.add_argument(
        "--kual", action="store_true", help="pre-install pinned KUAL (includes --jailbreak)"
    )
    create.add_argument(
        "--mrpi",
        action="store_true",
        help="pre-install pinned MRPI (includes --kual and --jailbreak)",
    )
    create.add_argument(
        "--jbsh",
        action="store_true",
        help="jailbreak with the pinned jb.sh during the first boot (Paperwhite 2 and later)",
    )
    create.add_argument(
        "--no-opkg",
        "-no-opkg",
        action="store_true",
        help="skip opkg and its default packages on Kindle",
    )
    create.add_argument(
        "--opkg-feed",
        metavar="URL",
        help=f"opkg feed root for Kindle (default: {addons.OPKG_FEED})",
    )
    create.add_argument(
        "--no-motd",
        action="store_true",
        help="keep the stock Kindle login message instead of the emulator banner",
    )

    delete = command(
        "delete", command_delete, "delete a stopped machine and prune unused shared bases"
    )
    delete.add_argument("name")
    delete.add_argument("--dry-run", action="store_true", help="show what would be removed")

    reset = command(
        "reset",
        command_reset,
        "discard guest changes and restore a stopped machine's prepared image",
    )
    reset.add_argument("name")
    reset.add_argument(
        "--dry-run", action="store_true", help="show the reset without changing the machine"
    )

    run = command("run", command_run, "launch a persistent machine")
    run.add_argument("name")
    display = run.add_mutually_exclusive_group()
    display.add_argument("--headless", action="store_true", help="disable graphical output")
    display.add_argument("--vnc", metavar="ENDPOINT", help="use QEMU's VNC display")
    run.add_argument(
        "--ssh-port",
        type=int,
        default=2222,
        help="host USB SSH port, or Wi-Fi SSH port on Wi-Fi-only models (default: 2222)",
    )
    run.add_argument(
        "--wifi-ssh-port",
        type=int,
        default=2223,
        help="host Wi-Fi SSH port when USB networking is also configured (default: 2223)",
    )
    run.add_argument(
        "--telnet-port",
        type=int,
        default=2323,
        help="host USB telnet forwarding port for Kobos (default: 2323)",
    )
    run.add_argument(
        "--usb-adb-port", type=int, help="host localhost port for an MT8110/MT8113 USB ADB function"
    )
    run.add_argument(
        "--serial-socket",
        action="store_true",
        help="redirect serial to an instance-scoped Unix socket and log instead of this terminal",
    )
    run.add_argument(
        "--qmp-socket", action="store_true", help="expose QMP on an instance-scoped Unix socket"
    )
    run.add_argument("--dry-run", action="store_true", help="print the QEMU command")

    qemu = command("qemu", command_qemu, "launch an ephemeral raw QEMU machine")
    qemu.add_argument("--arch", choices=sorted(QEMU_SYSTEMS), default="arm")
    qemu.add_argument("--dry-run", action="store_true", help="print the QEMU command")

    command("list", listing.machines, "list persistent machines")

    repair = command(
        "repair-ssh",
        command_repair_ssh,
        "copy a stopped QCOW2 disk and install the current SSH login key",
    )
    repair.add_argument("source", type=Path)
    repair.add_argument("output", type=Path, help="new standalone QCOW2 disk for cold boot")

    images = command("images", listing.images, "list every generated disk image")
    maintenance = images.add_mutually_exclusive_group()
    maintenance.add_argument(
        "--prune",
        dest="handler",
        action="store_const",
        const=command_prune,
        help="remove shared bases no longer used by workspace disks",
    )
    maintenance.add_argument(
        "--compact",
        dest="handler",
        action="store_const",
        const=command_compact,
        help="deduplicate stopped base revisions using shared backing images",
    )
    images.add_argument(
        "--dry-run",
        action="store_true",
        help="preview --prune or --compact without changing images",
    )
    for name, extension in extensions.items():
        commands.add_parser(name, help=extension.help, add_help=False)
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
        argv, extra = argv[:boundary], argv[boundary + 1 :]
    args = arguments.parse_args(argv)
    args.qemu_args = extra
    args.handler(args)


def main() -> None:
    try:
        dispatch(sys.argv[1:])
    except (OSError, ValueError, QMPError, EOFError, argparse.ArgumentError) as error:
        raise SystemExit(str(error))
    except subprocess.CalledProcessError as error:
        raise SystemExit(
            f"command failed with exit status {error.returncode}: {shlex.join(error.cmd)}"
        )
    except KeyboardInterrupt:
        raise SystemExit("interrupted")


if __name__ == "__main__":
    main()
