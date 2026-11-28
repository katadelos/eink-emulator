# Kobo Touch 2.0

The N587, codenamed Pika, uses the Netronix E60Q9X board, an i.MX6 SoloLite,
256 MiB of LPDDR2 and a 600 × 800 infrared touchscreen. Kobo's firmware
distinguishes Pika from the Glo HD by reading the display resolution in the
PCB 46 hardware configuration.

## Firmware

```sh
python3 scripts/carve-kobo.py Kobo_N587_Touch_2.img --model kobo-touch-2
```

The carver opens the internal SD image read-only and writes four files under
`firmware/kobo-touch-2/`. It skips the original userstore.

| File | Contents |
| --- | --- |
| `u-boot.imx` | U-Boot from its i.MX image vector table |
| `boot-region.img` | First 15 MiB, including the hardware configuration, kernel and waveform |
| `rootfs.img` | Ext filesystem from partition 1, starting at sector 30,720 |
| `recoveryfs.img` | Ext filesystem from partition 2, starting at sector 555,010 |

The supplied image labels the ext root partition as type `0x0b` and the
userstore as `0x07`. The builder checks both ext filesystem signatures and
creates a fresh 1 GiB FAT32 userstore at sector 1,079,300 on the 2 GiB
virtual card.

## Create and run

```sh
./eink build
./eink create touch2 --model kobo-touch-2
./eink run touch2
```

The supplied image boots Kobo firmware 4.5.9587 with Linux 3.0.35+ #4072.
First boot opens the language picker. For offline Home, boot once to create
the Kobo database and follow the [empty-account procedure](kobo-clara-hd.md#create-and-run).

Click or drag on the display for touch input. Hold `P` for about 400 ms to
sleep or wake. The display driver can defer deep suspend until its power rails
settle, then the firmware retries. USB telnet uses localhost port 2323.
The stock Wi-Fi driver can join the open `Kindle-QEMU` network and obtain a
DHCP lease. See [networking](networking.md) for port options.

## Hardware model

The `imx6sl-kobo-touch-2` machine shares the E60Q9X wiring with the Glo HD.
The internal card connects to USDHC2 and BCM43362 Wi-Fi to USDHC3. I²C2
carries the Neonode v3 touch controller at `0x50` and the TPS65185 display
power supply at `0x68`. The Ricoh RC5T619 PMIC and RTC are on I²C3 at
`0x32`. The N587 panel has no frontlight.

In Kobo's GPL kernel, `arch/arm/mach-mx6/board-mx6sl_ntx.c` defines the
PCB 46 GPIO and bus assignments. In U-Boot,
`board/freescale/mx6sl_ntx/flash_header.E60Q90.S` defines the 256 MiB and
512 MiB memory configurations. Both archives are in
[Kobo's E60Q9X source release](https://github.com/kobolabs/Kobo-Reader/tree/7a762964e7fa71ad8e8df50dd1b6eee721a43217/hw/imx6sl-glohd).
