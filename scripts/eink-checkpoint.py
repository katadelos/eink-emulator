#!/usr/bin/env python3
"""Experimental portable checkpoints of a reader booted to its GUI.

start copies a stopped instance into a bundle and boots the copy.
save pauses that copy, saves RAM/devices, and stops QEMU, sealing the bundle.
resume runs a sealed bundle in a new directory with a disposable disk overlay.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eink_emulator.checkpoint import plan_capture, prepare_bundle, qemu_version
from eink_emulator.launch import display_args, port
from eink_emulator.qemu import QEMU_IMG, QEMU_SYSTEMS
from eink_emulator.qmp import QMPClient, QMPError
from eink_emulator.ssh_repair import repair_disk
from eink_emulator.storage import create_overlay, read_machine, storage_lock, write_json
from eink_emulator.workspace import BUILD_ROOT


def checked_path(value: str) -> Path:
    path = Path(value).resolve()
    if any(c in str(path) for c in (",", "\n", "{", "}")):
        raise ValueError("checkpoint paths cannot contain commas, newlines or braces")
    return path


def read_bundle(bundle: Path, status: str) -> dict:
    manifest = json.loads((bundle / "checkpoint.json").read_text())
    if manifest["format"] != 1 or manifest["status"] != status:
        raise ValueError(f"expected a {status} checkpoint bundle")
    return manifest


def wait_migration(client: QMPClient, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = client.execute("query-migrate")
        state = result.get("status")
        if state == "completed":
            return result
        if state in {"failed", "cancelled"}:
            raise QMPError(result.get("error-desc", f"migration {state}"))
        time.sleep(0.05)
    raise QMPError("migration timed out")


def launch(bundle: Path, runtime: Path, manifest: dict, args: argparse.Namespace,
           *, resume: bool) -> None:
    binary = QEMU_SYSTEMS[manifest["arch"]]
    if qemu_version(binary) != manifest["qemu_version"]:
        raise ValueError("checkpoint requires the QEMU version recorded in checkpoint.json")
    if len(os.fsencode(runtime / "qmp.sock")) >= 100:
        raise ValueError("runtime directory is too long for a Unix socket; choose a shorter path")
    command = [str(binary)] + [arg.format(
        bundle=str(bundle), runtime=str(runtime), disk=str(runtime / "disk.qcow2")
    ) for arg in manifest["arguments"]]
    if resume:
        # The bundle records QEMU arguments. Override only the host side of its saved forwards.
        for index, argument in enumerate(command[:-1]):
            if argument != "-netdev":
                continue
            options = command[index + 1].split(",")
            network = next((part[3:] for part in options if part.startswith("id=")), None)
            host_port = {"usb": args.ssh_port, "wifi": args.wifi_ssh_port}.get(network)
            if host_port is None:
                continue
            hostfwd = next((i for i, part in enumerate(options)
                            if part.startswith("hostfwd=tcp:127.0.0.1:")), None)
            if hostfwd is None:
                raise ValueError(f"no SSH forwarding for {network} network")
            options[hostfwd] = re.sub(r"^(hostfwd=tcp:127\.0\.0\.1:)\d+(-.*)$",
                                      rf"\g<1>{port(host_port)}\g<2>", options[hostfwd])
            command[index + 1] = ",".join(options)
        command = [argument for argument in command if argument != "-no-reboot"]
        if not args.allow_reboot:
            command.append("-no-reboot")
    command.extend(display_args(args.headless, args.vnc))
    if resume:
        command.extend(["-incoming", "defer"])
    start = time.monotonic()
    with (runtime / "qemu.log").open("ab") as log:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    try:
        with QMPClient(runtime / "qmp.sock", 30) as client:
            if resume:
                client.execute("migrate-incoming", {"uri": f"file:{bundle / 'memory.state'}"})
                wait_migration(client, 120)
                client.execute("cont")
            status = client.execute("query-status")
            if not status.get("running"):
                raise QMPError(f"guest did not start: {status}")
    except BaseException:
        process.terminate()
        process.wait(timeout=10)
        print(f"QEMU log: {runtime / 'qemu.log'}", file=sys.stderr)
        raise
    print(f"{'Resumed' if resume else 'Started'} in {time.monotonic() - start:.2f}s")
    print(f"QMP: {runtime / 'qmp.sock'}")
    print(f"Serial log: {runtime / 'serial.log'}")


def start(args: argparse.Namespace) -> None:
    bundle = args.bundle
    if bundle.exists():
        raise ValueError(f"destination already exists: {bundle}")
    machine = read_machine(args.machine)
    if machine.model not in {
        "kindle-paperwhite-1", "kindle-paperwhite-3", "kindle-basic-2026", "kindle-4",
    }:
        raise ValueError("experimental checkpoints currently support kindle-paperwhite-1, "
                         "kindle-paperwhite-3, kindle-basic-2026 and kindle-4; "
                         "other models need device-state support and restore validation")
    manifest, sources = plan_capture(machine, ssh_port=args.ssh_port, wifi_ssh_port=args.wifi_ssh_port,
                                     telnet_port=args.telnet_port)
    runtime = prepare_bundle(bundle, machine.disk, sources, manifest)
    launch(bundle, runtime, manifest, args, resume=False)
    print(f"When the GUI is ready: python3 scripts/eink-checkpoint.py save {bundle}")


def save(args: argparse.Namespace) -> None:
    bundle = args.bundle
    manifest = read_bundle(bundle, "booting")
    runtime = bundle / "capture"
    temporary = bundle / "memory.state.partial"
    if temporary.exists():
        raise ValueError(f"incomplete capture exists; inspect it before retrying: {temporary}")
    start = time.monotonic()
    with QMPClient(runtime / "qmp.sock", 10) as client:
        original = client.execute("query-status")
        if original["status"] not in {"running", "paused"}:
            raise ValueError(f"cannot capture guest in state {original['status']}")
        # This workflow owns one disk. Refuse extra writable devices instead of
        # silently producing memory paired with only part of the disk state.
        blocks = client.execute("query-block")
        writable = [b["inserted"] for b in blocks if b.get("inserted") and not b["inserted"]["ro"]]
        if len(writable) != 1 or Path(writable[0]["file"]).resolve() != runtime / "disk.qcow2":
            raise ValueError("checkpoint capture requires exactly the bundle's writable disk")
        client.execute("stop")
        try:
            client.execute("migrate-set-parameters", {"max-bandwidth": 1024**3})
            client.execute("migrate", {"uri": f"file:{temporary}"})
            wait_migration(client, 120)
        except BaseException:
            client.execute("migrate_cancel")
            # Do not resume while migration might still be writing the stream.
            deadline = time.monotonic() + 10
            while client.execute("query-migrate").get("status") not in {"cancelled", "failed", "completed", "none"}:
                if time.monotonic() >= deadline:
                    raise QMPError("cancellation timed out; guest left paused")
                time.sleep(0.05)
            if original["running"]:
                client.execute("cont")
            temporary.unlink(missing_ok=True)
            raise
        client.execute("quit")
    seal(bundle, runtime, manifest)
    print(f"Saved and stopped in {time.monotonic() - start:.2f}s: {bundle}")


def seal(bundle: Path, runtime: Path, manifest: dict) -> None:
    temporary = bundle / "memory.state.partial"
    # Wait for QEMU to release its disk lock, not merely acknowledge quit.
    deadline = time.monotonic() + 10
    while True:
        result = subprocess.run([str(QEMU_IMG), "info", "--output=json",
                                 str(runtime / "disk.qcow2")], capture_output=True, text=True)
        if result.returncode == 0:
            break
        if time.monotonic() >= deadline:
            raise ValueError(f"cannot seal checkpoint disk: {result.stderr.strip()}")
        time.sleep(0.05)
    # QEMU's completed migration does not fsync the stream itself.
    with temporary.open("rb") as stream:
        os.fsync(stream.fileno())
    temporary.replace(bundle / "memory.state")
    (runtime / "disk.qcow2").replace(bundle / "disk.qcow2")
    with (bundle / "disk.qcow2").open("rb") as disk:
        os.fsync(disk.fileno())
    (bundle / "disk.qcow2").chmod(0o444)
    (bundle / "memory.state").chmod(0o444)
    manifest["status"] = "ready"
    write_json(bundle / "checkpoint.json", manifest)
    shutil.rmtree(runtime)


def resume(args: argparse.Namespace) -> None:
    manifest = read_bundle(args.bundle, "ready")
    if args.runtime.exists():
        raise ValueError(f"runtime directory already exists: {args.runtime}")
    args.runtime.mkdir(parents=True)
    create_overlay(QEMU_IMG, args.runtime / "disk.qcow2", args.bundle / "disk.qcow2")
    launch(args.bundle, args.runtime, manifest, args, resume=True)


def rekey(args: argparse.Namespace) -> None:
    manifest = read_bundle(args.source, "ready")
    if args.bundle.exists():
        raise ValueError(f"destination already exists: {args.bundle}")
    with storage_lock(BUILD_ROOT):
        runtime = args.bundle / "capture"
        runtime.mkdir(parents=True)
        repair_disk(QEMU_IMG, args.source / "disk.qcow2", runtime / "disk.qcow2")
        shutil.copytree(args.source / "firmware", args.bundle / "firmware")
        manifest["status"] = "booting"
        write_json(args.bundle / "checkpoint.json", manifest)
    # Never pair the patched disk with old memory, even for the first run.
    launch(args.bundle, runtime, manifest, args, resume=False)
    print(f"When the GUI is ready: python3 scripts/eink-checkpoint.py save {args.bundle}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    boot = commands.add_parser("start", help="boot a standalone copy of a stopped instance")
    boot.add_argument("machine")
    boot.add_argument("bundle", type=checked_path)
    boot.add_argument("--ssh-port", type=int, default=2222)
    boot.add_argument("--wifi-ssh-port", type=int, default=2223)
    boot.add_argument("--telnet-port", type=int, default=2323)
    boot.set_defaults(handler=start)
    capture = commands.add_parser("save", help="capture the ready GUI and stop the copy")
    capture.add_argument("bundle", type=checked_path)
    capture.set_defaults(handler=save)
    run = commands.add_parser("resume", help="resume in a new directory, preserving the checkpoint")
    run.add_argument("bundle", type=checked_path)
    run.add_argument("runtime", type=checked_path)
    run.add_argument("--ssh-port", type=int)
    run.add_argument("--wifi-ssh-port", type=int)
    run.add_argument("--allow-reboot", action="store_true")
    run.set_defaults(handler=resume)
    repair = commands.add_parser("rekey", help="cold-boot a new checkpoint copy with the current SSH key, then save it")
    repair.add_argument("source", type=checked_path)
    repair.add_argument("bundle", type=checked_path)
    repair.set_defaults(handler=rekey)
    for command in (boot, run, repair):
        display = command.add_mutually_exclusive_group()
        display.add_argument("--headless", action="store_true")
        display.add_argument("--vnc")
    args = parser.parse_args()
    try:
        args.handler(args)
    except (OSError, ValueError, EOFError, QMPError, subprocess.SubprocessError) as error:
        parser.exit(1, f"eink-checkpoint: {error}\n")


if __name__ == "__main__":
    main()
