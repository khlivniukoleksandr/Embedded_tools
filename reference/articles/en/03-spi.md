# SPI: modes, signals, speeds
<!-- category: Interfaces; tags: spi mosi miso sck cs cpol cpha mode spidev; summary: Signals, the four CPOL/CPHA modes, practical speeds and spidev on Linux. -->

## Signals
| Name | Aliases | Direction |
|---|---|---|
| SCK | SCLK, CLK | controller → peripheral |
| MOSI | SDI, DIN, COPI | controller → peripheral |
| MISO | SDO, DOUT, CIPO | peripheral → controller |
| CS | SS, NSS, CE | controller → peripheral, active low |

Each peripheral needs its own CS. MISO lines may be shared only if devices release the line (high-Z) while CS is inactive.

## Modes
| Mode | CPOL | CPHA | Idle clock | Data sampled on |
|---|---|---|---|---|
| 0 | 0 | 0 | low | leading edge ↑ |
| 1 | 0 | 1 | low | trailing edge ↓ |
| 2 | 1 | 0 | high | leading edge ↓ |
| 3 | 1 | 1 | high | trailing edge ↑ |

Most sensors, SD cards and flash chips use **mode 0** (often 3 as well).

## Speeds (rough)
- Jumper wires on a breadboard: up to 1…4 MHz.
- PCB with short traces: 10…40 MHz.
- SPI flash (W25Qxx): up to 50…133 MHz; SD card during init: ≤ 400 kHz.

## Linux (spidev)
```
ls /dev/spidev*                    # spidev<bus>.<CS>
spi-config -d /dev/spidev0.0 -q   # current mode/speed (spi-tools)
```
Raspberry Pi: `dtparam=spi=on` in config.txt.
