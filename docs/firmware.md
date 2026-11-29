# Firmware

Supply firmware from your device or a recovery package for your model.
`./eink firmware` lists the required paths, checks which files are present
and shows previously downloaded firmware versions.
Firmware is not distributed with the repository; imported files are ignored
by Git.

## Download a firmware version

Most Kindle models and the Tolino models can fetch a specific firmware release
from the vendor; `./eink versions --model MODEL` says whether a model can.
Kindles use the version list and checksums published by
[FTVDB](https://ftvdb.com/kindle/firmware/) and download from Amazon:

```sh
./eink versions --model kindle-paperwhite-6
./eink create pw6-5186 --model kindle-paperwhite-6 --profile production --firmware 5.18.6
./eink create pw6-latest --model kindle-paperwhite-6 --profile production --firmware latest
./eink list
```

`--firmware VERSION` downloads and imports the release on first use. Later
instances can reuse that version offline. `latest` selects the newest listed
release at creation. Each instance stays on its selected version, which
appears in the `FIRMWARE` column of `./eink list`. Omit `--firmware` to use
files you have supplied in `firmware/MODEL/`.

To fetch a release without creating a machine:

```sh
./eink download --model kindle-paperwhite-6 5.20.1
```

Kindle downloads are verified against FTVDB's MD5 checksum and imported with
KindleTool into `firmware/versions/MODEL/VERSION/`. Interrupted or stalled
transfers resume where they stopped, both within a run and on the next run.
The package is cached in `build/downloads/` until the import succeeds, so a
failed import does not download it again. If a version is missing required files,
run `./eink download --model MODEL VERSION` to restore them.

The four Tolino models download from Kobo's firmware CDN. Kobo's update
service publishes no version history or checksums, so the supported release,
5.12.232736, is pinned with a SHA-256 checksum in
[`eink_emulator/kobo.py`](../eink_emulator/kobo.py). The importer also checks
each extracted file against the update's own `sha2-256sums`. Later releases
are not supported: 5.13 removed the OpenSSH server the builder uses for USB
SSH, and releases from 5.15 ship a recovery filesystem instead of `rootfs.img`.

The newest releases of the models added to downloads have been booted to Home
with Wi-Fi joined: Paperwhite 2 and Basic 2014 5.12.2.2, Voyage 5.13.6,
Paperwhite 3 5.16.2.1.1 and Paperwhite 4 5.18.1.1.1.

These Kindle and Kobo models have no public full firmware and still need files
from a device:

| Models | Reason |
| --- | --- |
| Kindle 4 | FTVDB lists only incremental updates |
| Kindle Touch, Paperwhite 1 | Updates contain the kernel and rootfs but not U-Boot |
| Kobo Mini, Touch | The builder needs a complete internal-card image |
| Kobo Glo, Aura HD, Glo HD, Touch 2.0, Clara HD, Forma, Elipsa 2E | Updates omit the boot region, recovery partition and factory data |

The guest compatibility changes were developed against recent releases.
Older releases may need further changes; `create` stops with an error when a
patched file no longer matches.

## Import a recovery package

Kindles with downloadable firmware also accept a full recovery package
you already have. Install the [host requirements](../README.md#host-requirements)
and use the matching ID from the [model catalogue](models.md).

```sh
./eink import /path/to/update.bin --model kindle-scribe-1
```

The importer extracts the package, decompresses the rootfs and installs the
files under `firmware/MODEL/`. It refuses to overwrite an existing model
directory. Use a package for the selected device.

[Tolino Vision Color](tolino-vision-color.md) and
[Shine 5 / Shine Color](tolino-shine.md) accept an update tar archive, Kobo's
zip-wrapped update or an extracted update directory through the same `import`
command. Their zstd-compressed components require `zstd` on the host;
KindleTool is not used.

All [supported PocketBook models](models.md#pocketbook) accept their
official update ZIP or the extracted `SWUPDATE.BIN`. The importer checks the
selected PocketBook model and extracts the original kernel, root and application
filesystems, plus the bootloader when included in the update. Touch Lux 4 (627)
boots its supplied kernel directly because its update has no bootloader.

[reMarkable 1](remarkable-1.md) and [reMarkable 2](remarkable-2.md) accept
their official `.swu` update packages.
The importer extracts the root filesystem and its bundled vendor U-Boot;
the kernel and device tree remain in `/boot` inside the root filesystem.

[reMarkable Paper Pro](remarkable-paper-pro.md) accepts its official
Ferrari `.swu` package. Its boot stages come from the separate `imx-boot`
member; the importer also extracts the hardware-monitor firmware and
creates synthetic factory provisioning.

[Basic 2026](kt7.md), [Paperwhite 7](paperwhite-7.md) and
[Colorsoft 2](colorsoft-2.md) validate the board identity in the imported
rootfs. Basic 2026 extracts its touch firmware into `peripherals/tt_fw.bin`.
For partition dumps, see the separate carving commands on each model page.

## Directory layout

For manual setup, place files under `firmware/MODEL/`:

| Models | Required files |
| --- | --- |
| Kindle 4, Touch, Paperwhite 1–3, Basic 2014/2016, Voyage | `u-boot.bin`, `uImage`, `rootfs.img` |
| Oasis 1 | The files above, plus `s-bios.bin` and `bios.bin` |
| Paperwhite 4, KT4, Oasis 2/3 | `u-boot.bin`, `boot.img`, `rootfs.img`, `s-bios.bin`, `bios.bin` |
| Basic 2022/2024, Paperwhite 5/6, Colorsoft, Scribe 1/2 | `u-boot.bin`, `bl2.img`, `tee.img`, `quickboot.img`, `boot.img`, `rootfs.img` |
| Basic 2026 | `u-boot.bin`, `bl2.img`, `tee.img`, `quickboot.img`, `boot.img`, `rootfs.img`, `peripherals/tt_fw.bin` |
| Paperwhite 7 | `u-boot.bin`, `bl2.img`, `tee.img`, `boot.img`, `rootfs.img` |
| Colorsoft 2 | `u-boot.bin`, `bl2.img`, `tee.img`, `quickboot.img`, `boot.img`, `rootfs.img` |
| Kobo Mini, Touch | `u-boot.bin`, `sd.img` |
| Kobo Glo | See the [Glo file list](kobo-glo.md#firmware) |
| Kobo Aura HD | See the [Aura HD file list](kobo-aura-hd.md#firmware) |
| Kobo Glo HD | See the [Glo HD file list](kobo-glo-hd.md#firmware) |
| Kobo Touch 2.0 | See the [Touch 2.0 file list](kobo-touch-2.md#firmware) |
| Kobo Clara HD | See the [Clara HD file list](kobo-clara-hd.md#firmware) |
| Kobo Forma | See the [Forma file list](kobo-forma.md#firmware) |
| Kobo Elipsa 2E | See the [Elipsa 2E file list](kobo-elipsa-2e.md#firmware) |
| PocketBook B288 models | `u-boot.img`, `uImage`, `rootfs.img`, `applications.img`, `updatefs` |
| reMarkable 1 | `u-boot.imx`, `rootfs.img`; see [import instructions](remarkable-1.md#firmware) |
| reMarkable 2 | `u-boot.imx`, `rootfs.img`; see [import instructions](remarkable-2.md#firmware) |
| reMarkable Paper Pro | `imx-boot`, `rootfs.img`, `hwmon.bin`, `factory.img`; see [import instructions](remarkable-paper-pro.md#firmware) |
| Tolino Vision Color | `uboot.img`, `kernel.img`, `rootfs.img`, `bl2.img`, `tee.img`; see [import instructions](tolino-vision-color.md#firmware) |
| Tolino Shine 5, Shine Color, Shine 5 TPV | `uboot.img`, `kernel.img`, `rootfs.img`, `bl2.img`, `tee.img`; see [kernel selection](tolino-shine.md#firmware) |

Basic 2014, Paperwhite 2/3 and Voyage also accept optional `diags-uImage` and
`diags.img` files.

`rootfs.img` must be a raw ext filesystem image. Decompress `rootfs.img.gz`
if you prepare the files manually. Kindle builders assemble a disk from
component images. Kobo Mini and Touch instead need a complete internal-card
image, `sd.img`, with the boot area and all partitions.

### Scribe recovery packages

Scribe 1/2 store boot files and rootfs in the model directory. Scribe 3 and
Scribe Colorsoft use this layout:

```text
firmware/MODEL/
├── rootfs.img
├── boot_images/
│   ├── u-boot.bin
│   ├── bl2.img
│   ├── tee.img
│   ├── quickboot.img
│   ├── boot.img
│   └── firmware.img
└── peripherals/
    ├── focaltech_ts_fw_bw5c.bin   # Scribe 3
    └── soc2_2_ram_mcu_mt8171_mt6631_1_hdr.bin
```

Scribe Colorsoft uses `focaltech_ts_fw_cp5d.bin` in place of the `bw5c` file.
The importer extracts both peripheral files from the rootfs.

## Display data

Kindle image builders generate synthetic waveforms and the QEMU Kindle boards
generate panel flash where the guest expects it. Synthetic waveforms support
emulated display updates.

## QEMU device identity

Kindle machines provide synthetic IDME defaults in QEMU for the selected board
and hardware profile. To override a value for one run, pass QEMU options after
`--`:

```sh
./eink run NAME --qmp-socket -- -idme-serial '<value>' -idme-mac '<value>'
```

Keep a launcher option, such as `--qmp-socket`, between `NAME` and `--`.
The current parser otherwise discards the separator and rejects the QEMU flags.

Supported `-idme-*` flags depend on the QEMU machine. Explicit values take
precedence over board and profile defaults, regardless of option order.
Overrides apply to that run and do not change the saved disk.

For raw QEMU use, `imx6sl-wario` accepts `board=icewine` (Voyage, the default),
`board=bourbon` (Basic 2014), `board=pinot` (Paperwhite 2), or `board=muscat`
(Paperwhite 3). Each selection supplies its model's IDME values.

## Hardware profiles

The following models require `--profile` when you create an instance. The
profile selects the board identity used by U-Boot, Linux and guest services.
It is saved in the instance configuration and applied on each run.

| Models | Profiles |
| --- | --- |
| Paperwhite 4 | `production`, `dvt` |
| Paperwhite 5 | `production` |
| Basic 2026 | `production`, `dvt`, `evt`, `hvt`, `proto` |
| Basic 2022/2024, Colorsoft | `production`, `dvt`, `evt`, `hvt`, `proto` |
| Paperwhite 6 | `production`, `dvt`, `evt`, `hvt1.1`, `hvt`, `proto` |
| Paperwhite 7 | `production`, `dvt`, `evt-doe`, `evt`, `hvt`, `proto` |
| Scribe 1 | `production`, `dvt`, `evt`, `evt-doe`, `hvt`, `hvt-a`, `proto` |
| Scribe 2 | `production`, `dvt` |
| Scribe 3, Scribe Colorsoft | `production`, `dvt`, `evt`, `hvt1.1` |

On Basic 2026 and Scribes, `production` selects DVT hardware. Scribe 1's `proto` selects Proto2.
`./eink models` also lists the profiles from [`models.json`](../models.json).
