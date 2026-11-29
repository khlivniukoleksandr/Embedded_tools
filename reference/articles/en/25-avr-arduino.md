# AVR and Arduino: avrdude, bootloader, fuses
<!-- category: Microcontrollers; tags: avr arduino atmega328p avrdude fuses bootloader usbasp isp optiboot nano uno attiny updi; summary: Flashing Arduino from the command line, ISP programmers, fuses, restoring the bootloader and decoding avrdude errors. -->

:::pinout arduino-nano


## Flashing through the bootloader (USB-UART)
```
avrdude -c arduino -p m328p -P /dev/ttyUSB0 -b 115200 -U flash:w:firmware.hex:i
```
| Board | -c | -b |
|---|---|---|
| Uno, Nano (new bootloader) | arduino | 115200 |
| Nano "Old Bootloader" | arduino | 57600 |
| Pro Mini 3.3 V / 8 MHz | arduino | 57600 |
| Leonardo, Pro Micro (ATmega32U4) | avr109 | 57600 |
| Mega 2560 | wiring | 115200 |

Leonardo and Pro Micro: open the port at **1200 baud** before flashing — the board enters the bootloader for ~8 s under a different port name.

## ISP programmer
6-pin ISP: MISO, SCK, RESET, MOSI, VCC, GND. Programmers: USBasp (`-c usbasp`), Arduino as ISP (`-c stk500v1 -b 19200`), AVRISP mkII.
```
avrdude -c usbasp -p m328p -U flash:w:firmware.hex:i
avrdude -c usbasp -p m328p -U lfuse:r:-:h -U hfuse:r:-:h -U efuse:r:-:h
```

> [!NOTE]
> Writing over ISP **erases the bootloader**: USB uploads stop working until you burn the bootloader again (Arduino IDE → "Burn Bootloader").

## ATmega328P fuses
| Configuration | lfuse | hfuse | efuse |
|---|---|---|---|
| Arduino Uno (16 MHz crystal, Optiboot) | 0xFF | 0xDE | 0xFD |
| Factory (internal 8 MHz / 8 = 1 MHz) | 0x62 | 0xD9 | 0xFF |
| Internal 8 MHz, no divider | 0xE2 | 0xD9 (with Optiboot — 0xDE) | 0xFF |

> [!DANGER] Fuses that lock the chip
> **RSTDISBL** (RESET becomes a normal pin) and a cleared **SPIEN** disable ISP — only a high-voltage (12 V) programmer can recover the chip. A wrong clock source (external oscillator instead of a crystal) makes the chip silent until you feed a clock into XTAL1. Check the values in a fuse calculator before writing.

## avrdude errors
| Message | Cause |
|---|---|
| `programmer is not responding` | wrong port or baud rate (Old Bootloader), no bootloader, the port is held by a serial monitor |
| `not in sync: resp=0x00` | the same; also a CH340 without a driver (Windows) |
| `initialization failed, rc=-1` (ISP) | no power, MISO/MOSI swapped, the chip runs too slowly — add `-B 32` |
| `Device signature = 0x000000` | no connection to the chip at all |
| `Expected signature for ATmega328P is 1E 95 0F` | it's an ATmega328 without the "P" (1E 95 14) — use `-p m328` |

:::wizard flash


## ATtiny
- ATtiny85: 8 KB flash, 5 GPIO (+ RESET), programmed over ISP or with the Micronucleus bootloader (Digispark).
- Newer ATtiny 0/1/2-series and AVR Dx use **UPDI** (a single wire): the megaTinyCore / DxCore cores, `-c serialupdi` in avrdude with a USB-UART adapter and a resistor.

## Reset on DTR
An Arduino resets when the port is opened: DTR goes to RESET through a 100 nF capacitor. To keep the board **from** resetting (a logger, say), put 10 µF between RESET and GND or disable DTR in the serial monitor.
