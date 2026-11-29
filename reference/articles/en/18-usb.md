# USB: VID/PID, USB-UART bridges, udev
<!-- category: Interfaces; tags: usb vid pid ch340 ch9102 cp2102 ft232 pl2303 cdc acm udev lsusb ttyusb ttyacm brltty cable usb-c; summary: How Linux sees USB devices, the common USB-UART bridges, udev rules and what to do when the port doesn't show up. -->

## USB-UART bridges
| Chip | VID:PID | Linux device | Notes |
|---|---|---|---|
| CH340 / CH341 | 1a86:7523 | /dev/ttyUSB* | cheap, on Arduino clones and ESP boards |
| CH9102 / CH343 | 1a86:55d4 | /dev/ttyACM* | newer ESP32 board revisions |
| CP2102 / CP2104 | 10c4:ea60 | /dev/ttyUSB* | Silicon Labs, reliable |
| FT232R / FT231X | 0403:6001 / 0403:6015 | /dev/ttyUSB* | FTDI, fakes are common |
| PL2303 | 067b:2303 | /dev/ttyUSB* | old cables; the Windows driver blocks fakes |

## Programmers and native USB
| Device | VID:PID | What it is |
|---|---|---|
| ESP32-S3 / C3 / C6 USB Serial/JTAG | 303a:1001 | built-in USB, /dev/ttyACM* |
| RP2040 / RP2350 in BOOTSEL | 2e8a:0003 / 2e8a:000f | RPI-RP2 / RP2350 drive |
| ST-Link V2 / V2-1 | 0483:3748 / 0483:374b | STM32 programmer |
| STM32 in DFU mode | 0483:df11 | for dfu-util |
| Rockchip in Maskrom/Loader mode | 2207:xxxx | Luckfox, Rock — for upgrade_tool |

## Troubleshooting
```
lsusb
sudo dmesg -w
ls -l /dev/serial/by-id/
udevadm info -a -n /dev/ttyUSB0 | grep -E "idVendor|idProduct|serial"
```
- **Nothing in dmesg** — a charge-only cable (no data lines) or a dead port.
- **The device appears and disappears at once** (Ubuntu, CH340) — the **brltty** service grabs the port: `sudo apt remove brltty`.
- **Permission denied** — add your user to the `dialout` group (`uucp` on Arch) and log in again.
- **The port vanishes while flashing** — not enough current through a hub; plug in directly.
- `/dev/serial/by-id/…` — a name that doesn't change between reconnects, unlike ttyUSB0/1.

## udev rules
A stable name and access without sudo:
```
sudo tee /etc/udev/rules.d/99-embedded.rules >/dev/null <<'EOF2'
SUBSYSTEM=="tty", ATTRS{idVendor}=="10c4", ATTRS{idProduct}=="ea60", SYMLINK+="ttyGPS", MODE="0666"
SUBSYSTEM=="usb", ATTRS{idVendor}=="0483", ATTRS{idProduct}=="3748", MODE="0666"
EOF2
sudo udevadm control --reload-rules && sudo udevadm trigger
```
Tell several identical adapters apart by `ATTRS{serial}` (CH340 has no serial number — then by `KERNELS==` of the physical port).

## Speeds and power
| Mode | Speed | Current from the port |
|---|---|---|
| USB Full Speed (most MCUs) | 12 Mbit/s | 500 mA (USB 2.0 port) |
| USB 2.0 High Speed | 480 Mbit/s | 500 mA |
| USB 3.x | 5…20 Gbit/s | 900 mA |
| USB-C without PD | — | 1.5 or 3 A (set by the CC resistors) |

> [!NOTE]
> A homemade USB-C board gets 5 V from a C–C cable only when **CC1 and CC2 each have a 5.1 kΩ resistor to GND**. Without them a C-to-C charger gives no power, while A-to-C works.

## Native USB and resets
- Firmware with USB CDC (Arduino Leonardo, RP2040, ESP32-S3) reboots into the bootloader when the port is opened at **1200 baud** and closed.
- When the firmware crashes, native USB disappears with it — enter the bootloader by hand (BOOT / BOOTSEL).
