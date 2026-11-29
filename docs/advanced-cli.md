# Advanced CLI usage

## Run a bootloader directly

`./eink qemu` starts a raw QEMU machine with the boot files, disks and machine
properties you supply. For example, start a Kindle Voyage bootloader on the
Wario board with the serial console in the terminal.

```sh
./eink qemu -- \
  -machine imx6sl-wario -m 512M \
  -bios /path/to/u-boot.bin -serial mon:stdio -no-reboot
```

To boot a kernel directly, replace `-bios /path/to/u-boot.bin` with
`-kernel /path/to/uImage -append '<kernel command line>'`. The default
architecture is 32-bit ARM. For an AArch64 board, put `--arch aarch64`
before `--`.

## Pass QEMU options to a saved instance

`./eink run pw6 --dry-run` prints the QEMU command for the saved reader.
To pass extra options, put them after `--` and keep a launcher option between
the instance name and `--`. For example, this boots the reader headless
and discards that session's disk writes when QEMU exits.

```sh
./eink run pw6 --headless -- -snapshot
```

For model-specific overrides, see [QEMU device identity](firmware.md#qemu-device-identity).
Use `./eink run --help` for launcher options, including `--vnc ENDPOINT` for
a VNC display and `--serial-socket` for a serial socket and log.

## Use eink from another directory

Install the CLI from this checkout into the Python environment where you
want to use it.

```sh
python3 -m pip install -e /path/to/eink-emulator
eink models
```

The installed command uses the same model catalogue, firmware, saved
instances and QEMU build as `./eink`. Keep the checkout in place and install
the [host requirements](../README.md#host-requirements).

## Use the Nix shell

From the checkout, `nix develop` opens a shell with the build and firmware
tools from the project's [flake](../flake.nix). If you use
[nix-direnv](https://github.com/nix-community/nix-direnv), run `direnv allow`
once to load the same environment whenever you enter the directory.

## Add a local command

To expose a Python script as `./eink inspect`, put `inspect.py` and a file
named `eink-commands.json` in the same immediate subdirectory of the
checkout. Use this manifest for the script.

```json
{
  "inspect": {"script": "inspect.py", "help": "inspect a local guest"}
}
```

Script paths are relative to the manifest and must stay inside its
directory. Choose a name distinct from built-in commands and other local
commands. While the directory is present, `./eink --help` lists its commands.
`./eink inspect` runs the script with the CLI's Python interpreter and
forwards every argument, including `--help`. Local commands are also
available through the editable installation.
