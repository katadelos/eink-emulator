# Supported models

Use the model ID with `./eink create NAME --model MODEL`. Run `./eink models`
to see which models also require a hardware profile. For downloads, imports
and the files needed from a device, see [firmware setup](firmware.md).

## Kindle

| Model | Model ID | Abbreviation | Board | Notes |
| --- | --- | --- | --- | --- |
| Kindle 4 | `kindle-4` | K4 | Tequila | |
| Kindle Touch | `kindle-touch` | K5 | Whitney | |
| Kindle Basic (2014) | `kindle-basic-2014` | KT2 | Bourbon | |
| Kindle Basic 2 (2016) | `kindle-basic-2016` | KT3 | Eanab | |
| [Kindle Basic 4 (2019)](kt4.md) | `kindle-kt4` | KT4 | Jaeger | |
| Kindle Basic 5 (2022) | `kindle-basic-2022` | KT5 | Cava | |
| Kindle Basic 6 (2024) | `kindle-basic-2024` | KT6 | Rossini | |
| [Kindle Basic 7 (2026)](kt7.md) | `kindle-basic-2026` | KT7 | Prosecco | Experimental |
| Kindle Paperwhite 1 | `kindle-paperwhite-1` | PW1 | Celeste | |
| Kindle Paperwhite 2 | `kindle-paperwhite-2` | PW2 | Pinot | |
| Kindle Paperwhite 3 | `kindle-paperwhite-3` | PW3 | Muscat | |
| Kindle Paperwhite 4 | `kindle-paperwhite-4` | PW4 | Moonshine | |
| [Kindle Paperwhite 5](paperwhite-5.md) | `kindle-paperwhite-5` | PW5 | Malbec | |
| [Kindle Paperwhite 6](paperwhite-6.md) | `kindle-paperwhite-6` | PW6 / PW12 | Sangria | |
| [Kindle Paperwhite 7](paperwhite-7.md) | `kindle-paperwhite-7` | PW7 | Amaro / AO5 | Experimental |
| Kindle Voyage | `kindle-voyage` | KV | Icewine | |
| [Kindle Oasis 1](oasis.md) | `kindle-oasis-1` | KOA1 | Whisky / Duet | |
| [Kindle Oasis 2](oasis.md) | `kindle-oasis-2` | KOA2 | Cognac / Zelda | |
| [Kindle Oasis 3](koa3.md) | `kindle-oasis-3` | KOA3 | Stinger | |
| [Kindle Colorsoft](colorsoft.md) | `kindle-colorsoft` | CS | Sangria Color | |
| [Kindle Colorsoft 2](colorsoft-2.md) | `kindle-colorsoft-2` | CS2 | Julep / JP5 | Experimental |
| [Kindle Scribe 1](scribe-1.md) | `kindle-scribe-1` | KS1 | Barolo | |
| [Kindle Scribe 2](scribe-2.md) | `kindle-scribe-2` | KS2 | Pisco | |
| [Kindle Scribe 3](scribe-3.md) | `kindle-scribe-3` | KS3 | Paloma | |
| [Kindle Scribe Colorsoft](scribe-colorsoft.md) | `kindle-scribe-colorsoft` | KSC | Calvados | |

## Kobo

| Model | Model ID | Abbreviation | Board | Notes |
| --- | --- | --- | --- | --- |
| Kobo Mini | `kobo-mini` | N705 | E50610 | |
| Kobo Touch | `kobo-touch` | N905 | E60610 | |
| [Kobo Touch 2.0](kobo-touch-2.md) | `kobo-touch-2` | N587 | E60Q9X (Pika) | Experimental |
| [Kobo Glo](kobo-glo.md) | `kobo-glo` | N613 | E606B0 | Experimental |
| [Kobo Glo HD](kobo-glo-hd.md) | `kobo-glo-hd` | N437 | E60Q9X | Experimental |
| [Kobo Aura HD](kobo-aura-hd.md) | `kobo-aura-hd` | N204B | E606C0 | Experimental, supports offline sideloaded mode |
| [Kobo Clara HD](kobo-clara-hd.md) | `kobo-clara-hd` | N249 | E60K02 | Experimental |
| [Kobo Forma](kobo-forma.md) | `kobo-forma` | Forma | E80K02 | Stock UI, supports offline sideloaded mode |
| [Kobo Elipsa 2E](kobo-elipsa-2e.md) | `kobo-elipsa-2e` | N605 | EA0T00 | Stock UI, supports offline sideloaded mode |

## Tolino

Tolino support is experimental. The two Shine 5 entries select different
hardware revisions of the same reader.

| Model | Model ID | Abbreviation | Board |
| --- | --- | --- | --- |
| [Tolino Shine (5th generation)](tolino-shine.md) | `tolino-shine-5` | Shine 5 | E60T00 / Kobo Clara BW |
| [Tolino Shine (5th generation, TPV revision)](tolino-shine.md) | `tolino-shine-5-tpv` | Shine 5 TPV | E60V00 |
| [Tolino Shine Color](tolino-shine.md) | `tolino-shine-color` | Shine Color | E60T00 / Kobo Clara Colour |
| [Tolino Vision Color](tolino-vision-color.md) | `tolino-vision-color` | Vision Color | E70T04 / Kobo Libra Colour |

## PocketBook

PocketBook support is experimental.

| Model | Model ID | Model number | Board or SoC |
| --- | --- | --- | --- |
| [PocketBook 360 Plus New](pocketbook-512.md) | `pocketbook-512` | PB512 | i.MX50 |
| [PocketBook Basic 611](pocketbook-611.md) | `pocketbook-611` | PB611 | i.MX50 |
| [PocketBook Basic 613](pocketbook-613.md) | `pocketbook-613` | PB613 | EP8 |
| [PocketBook Basic Lux 4](pocketbook-618.md) | `pocketbook-618` | PB618 | Allwinner B288 |
| [PocketBook Verse Lite](pocketbook-619.md) | `pocketbook-619` | PB619 | Allwinner B288 |
| [PocketBook Touch 622](pocketbook-622.md) | `pocketbook-622` | PB622 | EP7 |
| [PocketBook Touch Lux 623](pocketbook-623.md) | `pocketbook-623` | PB623 | EP7A |
| [PocketBook Touch Lux 4](pocketbook-627.md) | `pocketbook-627` | PB627 | Allwinner A13 |
| [PocketBook Touch Lux 5](pocketbook-628.md) | `pocketbook-628` | PB628 | Allwinner B288 |
| [PocketBook Verse](pocketbook-629.md) | `pocketbook-629` | PB629 | Allwinner B288 |
| [PocketBook Touch HD 3](pocketbook-632.md) | `pocketbook-632` | PB632 | Allwinner B288 |
| [PocketBook Color](pocketbook-633.md) | `pocketbook-633` | PB633 | Allwinner B288 |
| [PocketBook Verse Pro](pocketbook-634.md) | `pocketbook-634` | PB634 | Allwinner B288 |
| [PocketBook Verse Pro Color](pocketbook-634k3.md) | `pocketbook-634k3` | PB634K3 | Allwinner B300 |
| [PocketBook Ultra 650](pocketbook-650.md) | `pocketbook-650` | PB650 | i.MX6 SoloLite |
| [PocketBook Era](pocketbook-700.md) | `pocketbook-700` | PB700 | Allwinner B288 |
| [PocketBook Era Color](pocketbook-700k3.md) | `pocketbook-700k3` | PB700K3 | Allwinner B300 |
| [PocketBook InkPad 3](pocketbook-740.md) | `pocketbook-740` | PB740 | Allwinner B288 |
| [PocketBook InkPad 3 Pro](pocketbook-740-2.md) | `pocketbook-740-2` | PB740-2 | Allwinner B288 |
| [PocketBook InkPad Color](pocketbook-741.md) | `pocketbook-741` | PB741 | Allwinner B288 |
| [PocketBook InkPad Color 3](pocketbook-743k3.md) | `pocketbook-743k3` | PB743K3 | Allwinner B300 |
| [PocketBook Color Lux 801](pocketbook-801.md) | `pocketbook-801` | PB801 | i.MX50 |
| [PocketBook InkPad Lite](pocketbook-970.md) | `pocketbook-970` | PB970 | Allwinner B288 |
| [PocketBook InkPad X](pocketbook-1040.md) | `pocketbook-1040` | PB1040 | Allwinner B288 |

## reMarkable

reMarkable support is experimental. All three tablets run the offline UI.
The Paper Pro displays it in grayscale.

| Model | Model ID | Abbreviation | Board or SoC |
| --- | --- | --- | --- |
| [reMarkable 1](remarkable-1.md) | `remarkable-1` | RM1 | Zero Gravitas / i.MX6 SoloLite |
| [reMarkable 2](remarkable-2.md) | `remarkable-2` | RM2 | Zero Sugar / i.MX7D |
| [reMarkable Paper Pro](remarkable-paper-pro.md) | `remarkable-paper-pro` | Ferrari | i.MX8M Mini |
