# Luckfox Pico: addresses, logins, setup
<!-- category: Single-board computers; tags: luckfox pico rv1103 rv1106 rockchip adb rndis maskrom luckfox-config; summary: Models, USB networking and ADB, flashing mode and pitfalls of stock Luckfox Pico images. -->

## Models
| Model | Chip | RAM | Storage | Network |
|---|---|---|---|---|
| Pico, Mini A | RV1103 | 64 MB | microSD | — |
| Mini B | RV1103 | 64 MB | SPI NAND 128 MB | — |
| Plus | RV1103 | 64 MB | SPI NAND 128 MB | Ethernet |
| Pro / Max | RV1106G2 / G3 | 128 / 256 MB | SPI NAND 256 MB | Ethernet |
| Ultra (W) | RV1106G3 | 256 MB | eMMC 8 GB | Ethernet (+ Wi-Fi 6) |

## Connecting over USB
- The board is a USB network (RNDIS) + ADB. Board address: **172.32.0.93** (Buildroot), **172.32.0.70** (Ubuntu).
- The PC needs an address on the same network, e.g. **172.32.0.100/24** (the "Linux boards" section sets it up).
- Logins: Buildroot — `root / luckfox`, Ubuntu — `pico / luckfox`. ADB needs no password.
- UART2 console: 115200 8N1.

## Flash mode
Hold **BOOT** → plug in USB → release. Or from a running board: `reboot loader`.
Linux: `sudo upgrade_tool uf update.img`. Windows: SocToolKit + RK Driver Assistant.

## On the board
```
luckfox-config            # menu: UART/I2C/SPI/PWM, CSI, USB host/device
luckfox-config show       # pinout, * marks enabled functions
cat /etc/luckfox.cfg      # saved state (applied at boot)
date -s "2026-01-01 12:00"   # there is no battery-backed clock
```

## Known traps of stock images
- SSH does not start: `libmd.so.0` is missing — the "Linux boards" section fixes it.
- `/` and `/root` owned by uid 1005 → key login silently rejected (fix: `chown 0:0 / /root`).
- Password-less telnet on port 23 — turn it off.
- The camera (rkipc) reserves ~24 MB RAM; RTSP: `rtsp://172.32.0.93/live/0`.

:::wizard ssh
