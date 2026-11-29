<div align="center">
  <h1>eink-emulator</h1>
  <p>
    <a href="docs/models.md#kindle"><img src="https://img.shields.io/badge/Kindle-25-34383D?style=flat-square&amp;labelColor=975811" alt="25 Kindle models"></a>
    <a href="docs/models.md#kobo"><img src="https://img.shields.io/badge/Kobo-9-34383D?style=flat-square&amp;labelColor=AC3641" alt="9 Kobo models"></a>
    <a href="docs/models.md#tolino"><img src="https://img.shields.io/badge/Tolino-4-34383D?style=flat-square&amp;labelColor=296499" alt="4 Tolino models"></a>
    <a href="docs/models.md#pocketbook"><img src="https://img.shields.io/badge/PocketBook-24-34383D?style=flat-square&amp;labelColor=30704D" alt="24 PocketBook models"></a>
    <a href="docs/models.md#remarkable"><img src="https://img.shields.io/badge/reMarkable-3-34383D?style=flat-square&amp;labelColor=695589" alt="3 reMarkable models"></a>
    <a href="https://github.com/katadelos/eink-emulator/graphs/commit-activity"><img src="https://img.shields.io/github/commit-activity/m/katadelos/eink-emulator?style=flat-square&amp;label=commits&amp;labelColor=50555A&amp;color=34383D" alt="Commits in the last month"></a>
  </p>
  <i>Run stock e-reader firmware in QEMU!</i>
  <img width="75%" src="images/header.png" alt="E-ink emulator">
</div>

<p align="center"><code>eink-emulator</code> is used to develop and test these projects:</p>
<table>
  <tr>
    <td width="50%" valign="top">
      <strong><a href="https://github.com/katadelos/k2">k2</a></strong><br>
      Install apps, update packages and manage KOReader on Kindle and Kobo.
    </td>
    <td width="50%" valign="top">
      <strong><a href="https://github.com/katadelos/kppmods">kppmods</a></strong><br>
      Mod the stock Kindle UI with React components and native plugins.
    </td>
  </tr>
  <tr>
    <td valign="top">
      <strong><a href="https://github.com/katadelos/react-kindle">react-kindle</a></strong><br>
      Build full React Native apps with the Kindle’s component toolkit.
    </td>
    <td valign="top">
      <strong><a href="https://github.com/katadelos/kindle-epub">kindle-epub</a></strong><br>
      Read DRM-free EPUBs in the stock Kindle reader.
    </td>
  </tr>
  <tr>
    <td valign="top">
      <strong><a href="https://github.com/katadelos/ktrmnl">ktrmnl</a></strong><br>
      Turn a Kindle or Kobo into a TRMNL dashboard.
    </td>
    <td valign="top">
      <strong><a href="https://github.com/katadelos/supernet">supernet</a></strong><br>
      Connect to a Kindle or Kobo over SSH using USB or Wi-Fi.
    </td>
  </tr>
</table>

## Supported models

| Reader family | Where to get firmware |
| --- | --- |
| [Kindle](docs/models.md#kindle) | Most models can download a release from Amazon. Kindle 4, Touch and Paperwhite 1 need files from the device. |
| [Kobo](docs/models.md#kobo) | Supply an internal storage image or partition dumps. Some models also need boot files from a Kobo update. |
| [Tolino](docs/models.md#tolino) | Download the supported release from Kobo through the CLI, or import the matching update archive. |
| [PocketBook](docs/models.md#pocketbook) | Import the official update ZIP or the `SWUPDATE.BIN` inside it. |
| [reMarkable](docs/models.md#remarkable) | Import the official `.swu` update for the tablet. |

Run `./eink models` to see model IDs and available hardware profiles. The
[full model list](docs/models.md) includes board names, experimental status
and device-specific setup guides.

## Quick start

```sh
git clone git@github.com:katadelos/eink-emulator.git
cd eink-emulator
```

### Host requirements

- Python 3.10 or newer, a C compiler, Ninja and the QEMU build dependencies,
  including `pkg-config`, GLib and Pixman. For a window on Linux, install
  the GTK 3 or SDL 2 development files before building.
- e2fsprogs (`mke2fs`, `e2fsck`, `resize2fs`, `tune2fs` and `debugfs`).
  On macOS, use `brew install e2fsprogs`.
- OpenSSH's `ssh-keygen` for Kindle and Tolino guests.
- [KindleTool](https://github.com/NiLuJe/KindleTool) for Kindle recovery packages, or `zstd` for Tolino updates.

For other ways to work with the checkout, see [editable CLI installation](docs/advanced-cli.md#use-eink-from-another-directory)
and the optional [Nix shell](docs/advanced-cli.md#use-the-nix-shell).

### Boot a Kindle Paperwhite 6

```sh
./eink create pw6 --model kindle-paperwhite-6 --profile production --firmware 5.20.1
./eink run pw6
```

`create` downloads the firmware, builds QEMU if needed and prepares a disk
for the instance named `pw6`. On first boot, the Paperwhite installs opkg
and its [default packages](docs/kindle-addons.md#opkg-beta), then opens Home
without registration. Click the display to tap.
The terminal shows the serial console.

For a different release or a firmware package you already have, follow the
[firmware guide](docs/firmware.md).

## Using an instance

Use `./eink list` to see saved instances and their firmware versions. After
closing the emulator, `./eink run pw6` reopens the same reader. Use
`./eink run pw6 --headless` to boot it with the serial console in the terminal
and the display window disabled.

The Paperwhite joins the open `Kindle-QEMU` network on first boot. From a
second terminal in the checkout, connect over emulated USB with the command
below, or use port 2223 for Wi-Fi.

```sh
ssh -i build/ssh/id_ed25519 -p 2222 root@127.0.0.1
```

Running `reboot` in the Kindle shell restarts the guest in the same QEMU
process and keeps its port mappings.

## Guides

- [Connect to a reader or copy files](docs/networking.md)
- [Take a screenshot](docs/qmp.md#take-a-screenshot) or [control a running reader with QMP](docs/qmp.md)
- [Back up or reset an instance and reclaim disk space](docs/storage.md)
- [Install Kindle packages with opkg or set up a jailbroken instance](docs/kindle-addons.md)
- [Run a bootloader directly](docs/advanced-cli.md#run-a-bootloader-directly) or [add a local CLI command](docs/advanced-cli.md#add-a-local-command)
- [See how the emulator adapts vendor firmware](docs/guest-overrides.md)

## Python development

Install the Git hooks once per checkout in a virtual environment.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
pre-commit install
```

On commit, Ruff checks staged Python files and sorts imports, Black formats
them, and Vulture checks for unused code across the tracked Python sources.
Run `pre-commit run --all-files` to check the whole checkout.
