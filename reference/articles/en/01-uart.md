# UART: baud rates, levels, wiring
<!-- category: Interfaces; tags: serial uart rs232 ttl baud 115200 8n1 tx rx; summary: How to wire a USB-UART adapter, common baud rates and levels, and what to do when the terminal shows garbage. -->

## Wiring
- **TX ↔ RX** crossed: adapter TX → board RX, adapter RX → board TX.
- **Common GND is mandatory.** Connect VCC only if the board is powered from the adapter.
- The adapter level must match the board: **3.3 V** for ESP32, STM32, Raspberry Pi, Luckfox; 5 V for classic Arduinos.

## Frame format
`8N1` — 8 data bits, no parity, 1 stop bit (the default almost everywhere).
One byte = 10 bits on the wire → payload ≈ baud / 10 bytes/s (115200 → ~11.5 KB/s).

## Common baud rates
| Baud | Where you meet it |
|---|---|
| 9600 | GPS modules, old sensors, HC-05 AT commands |
| 74880 | ESP8266 ROM bootloader (boot messages) |
| 115200 | ESP32, STM32, Raspberry Pi, Luckfox default console |
| 230400 / 460800 / 921600 | fast data, esptool flashing |
| 1500000 | console on some Rockchip boards |

## Signal levels
| Standard | Logic 1 | Logic 0 | Note |
|---|---|---|---|
| TTL 3.3 V | ~3.3 V | ~0 V | MCUs, SBCs |
| TTL 5 V | ~5 V | ~0 V | Arduino Uno/Nano |
| RS-232 | −3…−15 V | +3…+15 V | **inverted and high voltage — never wire directly to an MCU!** |
| RS-485 | differential A/B | | see "CAN and RS-485" |

## Garbage instead of text
1. Wrong baud — try 115200, 9600, 74880.
2. No common GND.
3. TX/RX swapped — then you get silence, not garbage.
4. Inverted signal (RS-232 instead of TTL).

:::calc uart

:::wizard serial


## Linux
```
ls /dev/ttyUSB* /dev/ttyACM*        # adapters
sudo usermod -aG dialout $USER      # access without sudo (log in again)
picocom -b 115200 /dev/ttyUSB0      # exit: Ctrl+A, Ctrl+X
```
