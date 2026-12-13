# Embedded Dev Toolkit

**English** · [Українська](README.md)

**Everything for working with microcontrollers in one window**: SSH to boards, a Serial monitor, flashing ESP32 / STM32 / RP2040 / AVR / nRF, SWD debugging, I2C/SPI buses, a logic analyzer, MQTT/BLE, project builds and two dozen engineering calculators.

One PyQt6 application with a single interface replaces a dozen utilities (PuTTY, esptool, STM32CubeProgrammer, minicom, mosquitto, nRF Connect, sigrok, flashrom…). It comes with hints and plain-language explanations of common errors. The interface is available in **English and Ukrainian**.

![Home screen](docs/screenshots/en/ui_dark_home.png)

---

## Contents

- [Features](#features)
- [Installation](#installation)
- [First run and usage](#first-run-and-usage)
- [Port and USB access (Linux)](#port-and-usb-access-linux)
- [Building your own binary](#building-your-own-binary)
- [Tests and CI](#tests-and-ci)
- [Troubleshooting](#troubleshooting)
- [Interface language and translations](#interface-language-and-translations)
- [Project structure](#project-structure)
- [Hardware verification status](#hardware-verification-status)

---

## Features

Sections are grouped in the sidebar. **Ctrl+K** searches the whole app: sections and tabs, actions, SSH profiles and services, Docker containers, serial ports, reference articles and snippets, Wake-on-LAN. You can switch between the first nine sections with **Ctrl+1 … Ctrl+9**, and the sidebar can be collapsed to a narrow strip of icons. Dark and light themes are available.

### 🔗 Connectivity

#### SSH & SFTP
- Connection profiles with groups, search and quick search (**Ctrl+K**; inside the terminal **Ctrl+Shift+K**, since Ctrl+K belongs to bash there). Passwords are kept in the system keyring (Secret Service / KWallet / Keychain), not in a file.
- A real terminal: one persistent bash session, ANSI colors, progress bars, a Ctrl+C button. Pagers (`less`) are disabled, so `systemctl status` and `git log` never hang.
- SFTP file manager: uploads with percentage and speed, a built-in editor, and a working directory that follows `cd` in the terminal.
- systemd services: status, start, restart, unit file, live logs, a wizard for creating new services.
- **Docker** on the remote machine: containers with CPU and memory, problem ones (unhealthy, restarting, non-zero exit code) highlighted; start/stop/restart, live logs with a filter, a shell inside the container right in the terminal, inspect, images (pull, remove, clean up), docker compose projects (up, down, update), a new container from a form. Works via sudo if the user is not in the docker group.
- GPIO on a remote board (Raspberry Pi and others), running `.sh` scripts.
- Device group monitoring: online/offline, CPU, RAM and temperature metrics with history; network and disk I/O (KB/s), reboot detection from uptime, `journalctl` errors, custom metrics (shell command → number), watched systemd services and Docker containers, per-device thresholds, forwarding events to a webhook (Slack, Discord, ntfy…) and email.
- Metrics reports in PDF, Excel and HTML: 0–100 health score, change vs the previous period, device ranking, availability calendar, hour × day heatmap, incidents, disk-fill forecast, plain-language summary, interactive charts in HTML; scheduled reports (daily / weekly / monthly).
- Keepalive and automatic reconnection when the link drops.

#### Serial monitor
![Serial monitor](docs/screenshots/en/ui_dark_serial.png)
- Text/HEX terminal, macros, configurable line endings, timestamps.
- **Live plots** of numbers from the stream (`temp=23.4 hum=51` or CSV).
- **Packets** with CRC checking (8/16/32, Modbus, CCITT and more), following a format you describe.
- **Protocol decoders**: NMEA/UBX (GPS), CRSF/ELRS, MAVLink, MSP, SBUS, iBUS, SmartPort, Modbus RTU, SLCAN. You can also describe your own protocol.
- **Crash decoding**: finds Guru Meditation, abort, watchdog or HardFault in the log and uses the ELF file to show the function and `file:line`. Works for ESP32, ESP8266, ESP32-C3/C6 (RISC-V) and Cortex-M, even without an installed toolchain.
- Network "ports" (TCP client, TCP server, UDP), e.g. for ser2net, ESP-Link or MAVLink from SITL on UDP 14550.
- **Board port over SSH**: a USB-UART plugged into a Raspberry Pi or another Linux board works like a local one (plots, packets, protocols, Reset, DTR/RTS). Nothing is installed on the board; it only needs `python3`. The "📟 Board serial" button in SSH opens that board's ports.
- Session recording to `.serrec` with exact timestamps and playback as a virtual port.

#### IoT & network
![IoT](docs/screenshots/en/ui_dark_iot.png)
- **MQTT client**: wildcard subscriptions, publishing, retain/QoS, plots of numeric topic values, a message inspector (JSON).
- **Built-in MQTT broker** (3.1.1) starts with one button, no mosquitto needed.
- **BLE scanner**: RSSI, vendor, services; GATT connection, read, write and notify subscriptions. If Bluetooth is off or blocked (rfkill), the app offers to turn it on.
- **mDNS / Zeroconf**: discovers ESP and OTA devices, printers and Home Assistant on the local network.
- **LAN devices**: every host on the subnet with MAC, vendor (Espressif, Raspberry Pi… — built-in table, system nmap database or a downloaded one), open ports and device type; SSH, browser, ports and ping from the context menu.
- **Port scanner** with service banners, **ping with a chart** (loss, jitter), **traceroute**, **Wake-on-LAN** with a device list and a check that the device woke up.

### ⚡ Firmware

#### ESP32 / ESP8266
![ESP32](docs/screenshots/en/ui_dark_esp32.png)
- Detects the chip, crystal, MAC, flash size and vendor.
- Flashes dropped `.bin` files or a whole build folder (ESP-IDF `build/`, PlatformIO `.pio/build/<env>`, Arduino export): addresses are filled in automatically.
- Erase, flash backup to a file, merge into a single `.bin`, Security info. The Serial monitor can open right after flashing.
- **Partition table**: read from the board, visual flash map, editor, templates, overlap and alignment checks, export to CSV/BIN.
- **NVS**: view all keys and values from the board, generate an NVS image from CSV.
- **eFuse**: read-only, with explanations and warnings (Secure Boot, Flash Encryption, JTAG disabled and so on).
- **Core dump**: read from the partition and decode without gdb (tasks, registers, backtrace with symbols from the ELF). Also extracts a base64 dump from a UART log.

#### STM32
- Built-in **UART bootloader** client with no external tools: chip detection, write, read, verify, erase, Read Protection removal.
- **ST-Link (SWD)** and **USB DFU**.

#### Other MCUs
- **RP2040 / RP2350**: copy `.uf2` to the RPI-RP2 drive, convert `.bin`/`.hex` to UF2, `picotool` (info, reboot into BOOTSEL).
- **AVR / Arduino** via `avrdude`: Uno, Nano (old and new bootloader), Mega, Leonardo, USBasp; fuses.
- **Zephyr / nRF** via **MCUmgr (SMP)** over UART: image list, upload, test/confirm, reset.
- **ESP OTA over Wi-Fi** (ArduinoOTA protocol) with device discovery via mDNS.

#### Linux boards (Luckfox Pico)
- **Connect over a USB cable without drivers or tools**: the board shows up as a USB network (RNDIS) + ADB; a built-in ADB client (commands, files), and for the PC a NetworkManager profile that covers only the board's network (internet is untouched).
- **One-click first-time setup**: time and time zone from the PC (Luckfox has no clock battery), SSH (fixing images where `sshd` fails because `libmd.so.0` is missing and `/root` has the wrong owner), your SSH key, disabling password-less telnet, a profile in the SSH section. Separately: root password, hostname.
- **Pins & interfaces**: pinout from `luckfox-config`, enabling UART / I2C / SPI / PWM with the same code as its menu, CSI camera, USB host/device mode.
- **Network**: USB network address, Ethernet (DHCP/static), Wi-Fi (Ultra W / Zero).
- **Flashing** SPI NAND / eMMC with the official `upgrade_tool`: image checks (model, microSD vs flash, RKFW signature), archive unpacking, entering flash mode, progress, udev rule. **Flash and set up**: a running board is put into flash mode automatically, the image is written, then the app waits for it to boot and does the first setup.
- Console and files; jump to SSH, the board UART in the Serial monitor, the `rkipc` camera (RTSP) in "Cameras".

### 🔧 Hardware

#### Debugging (SWD)
![Debugging](docs/screenshots/en/ui_dark_debug.png)
Works through **pyOCD** (ST-Link, CMSIS-DAP / DAPLink, J-Link) or a running **OpenOCD**.
- **RTT console**: finds the SEGGER RTT control block in RAM by itself, reads all channels and lets you write to the down channel.
- **Peripheral registers from SVD**: 80+ chip descriptions are built in, or load your own `.svd`. Shows register fields with decoded values and lets you edit them.
- **Memory and live variables**: global variables from the ELF (DWARF) with types, real-time updates, plots.
- **SWO / ITM**: stimulus port decoder (printf over ITM).
- Halt / Resume / Reset.

#### Buses & adapters
![Buses](docs/screenshots/en/ui_dark_buses.png)
Adapters: **FT232H/FT2232H** (pyftdi), **Bus Pirate** (binary mode), **CH341A**, Linux **i2c-dev / spidev** (Raspberry Pi).
- **I2C**: bus scan as a 0x00–0x7F grid, **sensor identification** by address and ID register (BME280, MPU6050, SHT3x, INA219, SSD1306 OLED and others), register read/write.
- **SPI**: arbitrary transfers, flash JEDEC ID.
- **SPI flash programmer** built on `flashrom`: probe, read, write, verify, erase. Errors such as "chip not found" or "no permission" are explained in plain words.
- **Logic analyzer** via `sigrok-cli` (fx2lafw Saleae clones and others): capture, a built-in waveform viewer, decoders for UART, I2C, SPI, CAN, 1-Wire, WS2812 and NEC IR.

#### USB & access
- Connected USB devices with VID:PID, driver and `/dev` node, plus a hint about what board it is.
- Permissions on `/dev/tty*`: whether you have access and whether you are in the `dialout` group.
- **Who holds the port**: shows the process and lets you release the port.
- Warnings about `brltty` and ModemManager, which "steal" CH340/CP210x adapters.
- **udev rule generator** for ST-Link, J-Link, CMSIS-DAP, FTDI, CH341A, ESP and RP2040, installed in one click via `pkexec`.

#### Cameras
- **ESP32-CAM / ESP-EYE / XIAO ESP32S3 Sense**: network discovery (mDNS and subnet scan), MJPEG stream, `/capture` snapshot, all sensor settings (resolution, quality, exposure, white balance, mirroring, LED).
- **Diagnostics**: FPS, bitrate, stream pauses, response time; a board reboot shows up as an `X-Timestamp` reset. Hints on whether it is Wi-Fi or power (brownout).
- **Camera firmware**: generates a PlatformIO project compatible with CameraWebServer that also reports RSSI, uptime and the reset reason. The project opens in Build.
- **Raspberry Pi over SSH**: CSI cameras (`rpicam-vid`) and USB cameras on the board (ffmpeg / v4l2-ctl). Video travels as MJPEG over the SSH channel, so no ports need opening. Full-resolution stills, diagnostics (ribbon, `config.txt`, camera busy).
- **USB/UVC cameras** on this PC; on Linux, sliders for exposure, focus and white balance (v4l2).
- **RTSP / ONVIF**: IP camera discovery (WS-Discovery) and RTSP URL lookup; MJPEG over HTTP (IP Webcam, motion, OctoPrint).
- 2×2 grid, snapshots, MJPEG-AVI recording, time and FPS overlay.

#### Drones
A ground station for **ArduPilot / PX4** (MAVLink), **Betaflight / INAV** (MSP + CLI), **ELRS / CRSF** and **DroneCAN** over USB, a telemetry radio, UDP or TCP, plus a vehicle simulator.
- **Flight and parameters**: attitude indicator, per-cell battery, GPS, modes, arm/disarm, calibration; parameters with search, file comparison and writing.
- **Map and plan**: a click on the map adds a point and points can be dragged; mission, geofence (polygon) and rally points are read from and written to the vehicle; `.waypoints` files (QGC WPL 110).
- **Flight logs**: `.bin`, `.ulg`, `.tlog`, `.csv` and **Betaflight / INAV Blackbox** (`.bbl/.bfl`) through a built-in decoder; log download from the vehicle's SD card over MAVLink; plots, track, messages; a **vibration spectrum (FFT)** with a notch filter hint.
- **ArduPilot / PX4 flashing** through the USB bootloader (`.apj` / `.px4`): board_id check, erase, write, CRC verification; official firmware picked from the ArduPilot catalogue.
- **Forwarding to QGroundControl / Mission Planner** over UDP: work with the vehicle in parallel over one USB connection.
- SITL, a PX4 ↔ ROS 2 bridge, calculators (flight time, thrust, props).

### 🛠 Development

#### Build
![Build](docs/screenshots/en/ui_dark_build.png)
- **PlatformIO / ESP-IDF / CMake / Make** project profiles; the type is detected automatically.
- The **"Build → Flash → Monitor"** button runs the whole cycle in one click.
- Compiler errors and warnings in a table; double-click opens the file in your editor at the right line.
- Firmware size (Flash/RAM) and the **difference from the previous build**.

#### Board designer
- Wiring projects: a board (ESP32, STM32, Arduino, RP2040…), sensors and modules from the library, wires between pins.
- Error checks: pin conflicts, 5 V / 3.3 V levels, strapping pins, power budget.
- Generates `pins.h`, a code skeleton and assembly instructions.

#### Device simulator
- Virtual devices with no hardware: GPS (NMEA/UBX), ELRS/CRSF receiver, MAVLink drone or rover, MSP, Modbus, CAN, JSON telemetry, a custom protocol.
- The stream goes to the Serial monitor or out via TCP, UDP or a **`/dev/pts/N` pseudo-terminal**, so Mission Planner, QGroundControl, Betaflight Configurator or your own script can connect to it.

#### Reference
- **30 articles** laid out like a magazine: a header with a summary and reading time, a table of contents, tables, "Tip / Warning / Danger" callouts, code blocks with "Copy", "To terminal" and "Run" buttons, "See also" and previous/next navigation. An overview page with cards by category, favorites, recently opened, text zoom, saving an article as PDF.
- Topics: UART, I2C, SPI, CAN and RS-485, USB (VID/PID, udev), ESP32, STM32, RP2040, AVR/Arduino (fuses, avrdude), PWM and timers, ADC, sensors, Modbus, MQTT, Wi-Fi and BLE, SWD/JTAG and GDB (HardFault analysis), logic analyzer and oscilloscope, power and batteries, motors and drivers, FreeRTOS, C for MCUs, Embedded Linux (libgpiod, device tree), Raspberry Pi, Luckfox, resistors, logic levels, Linux, Git, networking, ASCII.
- **80+ command and code snippets** (dd, nmcli, esptool, st-flash, avrdude, picotool, mbpoll, mosquitto, sigrok, systemd, CRC, bit macros…) with fields for `<parameters>`: paste into the SSH terminal or run right away. Your own snippets with code highlighting (bash, Python, C).
- **Calculators inside articles**: the ADC article has a voltage divider, the motors article a stepper driver Vref calculator, the I2C article pull-ups and so on; they open in a side panel and update as you type.
- **Board pinouts as pictures**: ESP32 DevKit, Raspberry Pi Pico, Blue Pill, Arduino Nano, the Raspberry Pi 40-pin header. A separate tab makes them interactive: hover over a pin to see all its functions, highlight I2C / SPI / ADC… pins, save as PNG.
- **"What to do if…"** step-by-step wizards: "board won't flash", "I2C sees nothing", "Serial: silence or garbage", "cannot connect over SSH". Answer a few questions and get the likely cause, what to do and links to articles.
- **Context hints**: when a flashing log or the Serial monitor shows a typical error (`Failed to connect to ESP32`, `stk500_recv()`, `brownout`, `Host key verification failed`…), a bar appears with a link to the right wizard step. Can be turned off in settings.
- **My notes** in Markdown, saved automatically. Any note can become **your own article** with the same styling, category, tags and summary; the "✍ Article" button creates one from a template, and `:::calc`, `:::pinout` and `:::wizard` work in the text. One search across everything.

#### Tools
![Tools](docs/screenshots/en/ui_dark_tools.png)
- **22 circuit calculators**: voltage divider, LED resistor, RC filter, UART baud error, timers, LDO heating, buck/boost (L and C), CAN bit timing (BTR), trace width (IPC-2221), transistor base resistor, IWDG, dBm↔mW, throughput, RC charge time and more.
- CRC and checksums, number converter, LUT generator (NTC, sine, custom formula), C structs (alignment and packing), frame encoding (COBS, SLIP, base64), regex and printf, file → C array.
- **Firmware size from ELF**: sections, symbols, breakdown by file, comparison of two builds.

---

## Installation

Ready-made builds for **Linux, Windows and macOS** are in [Releases](https://github.com/khlivniukoleksandr/Embedded_tools/releases): stable versions and a `nightly` built automatically from every commit to `main`. They do not need Python or any dependencies.

| OS | File | How to install |
|---|---|---|
| Ubuntu / Debian / Mint | `dev-toolkit_X.Y.Z_amd64.deb` | `sudo apt install ./dev-toolkit_*.deb`; the app appears in the menu |
| Any Linux | `Dev_Toolkit-X.Y.Z-x86_64.AppImage` | `chmod +x Dev_Toolkit-*.AppImage` and run it |
| Linux (archive) | `dev-toolkit-X.Y.Z-linux-x86_64.tar.gz` | extract and run `dev-toolkit/dev-toolkit` |
| Windows 10/11 x64 | `Dev_Toolkit-X.Y.Z-windows-x64-setup.exe` | installer with a Start menu entry; no admin rights needed |
| Windows (portable) | `dev-toolkit-X.Y.Z-windows-x64-portable.zip` | extract and run `dev-toolkit.exe` |
| macOS 11+ (Apple Silicon) | `Dev_Toolkit-X.Y.Z-macos-arm64.dmg` | drag into Applications |

> **The builds are not signed with a developer certificate**, so the system warns you on first launch:
> - **Windows** (SmartScreen): "More info" → "Run anyway".
> - **macOS** (Gatekeeper): right-click the app → "Open" → "Open". Or in a terminal: `xattr -dr com.apple.quarantine "/Applications/Dev Toolkit.app"`.

> **OS support.** Linux is the main platform and everything is tested there. On Windows and macOS, CI runs the test suite on every commit, starts the built app and checks that all components are present, but work with real hardware has not been tested there. udev rules, i2c-dev/spidev, "who holds the port" and the simulator's `/dev/pts` virtual port work only on Linux. On Windows, USB adapters (FT232H, CH341A, ST-Link) may need the WinUSB driver via [Zadig](https://zadig.akeo.ie/).

If the window does not open on Linux with an error about the `xcb` plugin:

```bash
sudo apt install libxcb-cursor0
```

### Option 2: from source

Requires **Python 3.10+** (tested on 3.12).

```bash
git clone https://github.com/khlivniukoleksandr/Embedded_tools.git
cd Embedded_tools

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python main.py
```

### System utilities (optional)

The core features are pure Python. A few tabs use external programs; if one is missing, the tab tells you what to install.

```bash
sudo apt install avrdude flashrom sigrok-cli openocd libxcb-cursor0
```

| Utility | Used for |
|---|---|
| `avrdude` | AVR / Arduino |
| `picotool` | RP2040: info, reboot into BOOTSEL. Copying UF2 works without it. It is not in apt on Ubuntu 24.04 / Mint 22, so build it from [github.com/raspberrypi/picotool](https://github.com/raspberrypi/picotool) or install it with the Pico SDK |
| `flashrom` | SPI flash programmer |
| `sigrok-cli` | Logic analyzer and protocol decoders |
| `openocd` | Alternative debug backend to pyOCD |
| PlatformIO / ESP-IDF / arm-none-eabi-gcc | The "Build" page runs your toolchain if it is in `PATH` |

---

## First run and usage

1. **Grant port access** (once), otherwise `/dev/ttyUSB0` fails with "Permission denied":
   ```bash
   sudo usermod -aG dialout $USER   # then log out and back in
   ```
   Or open **USB & access → udev rule → Install**.
2. **Menu entry.** The .deb package and the Windows installer add one themselves. If you run the single file or the AppImage on Linux: *Settings → Application → Add to the applications menu*.
3. Plug in a board. It appears on the **home screen** under "Connected devices", and its type is detected by USB VID:PID.

### Typical scenarios

**Flash an ESP32 with a built project**
ESP32 → *Import build folder* → choose `build/` (ESP-IDF) or `.pio/build/<env>` → **Flash**. The Serial monitor opens automatically afterwards.

**Find out why an ESP32 keeps rebooting**
Serial monitor → *Crashes* tab → select the firmware ELF. The backtrace appears with function names and source lines. If core dump to flash is enabled in the firmware: ESP32 → *Core dump* → *Read from board*.

**See printf from an STM32 without a UART**
Add SEGGER RTT to the firmware, connect an ST-Link → **Debugging** → *Connect* → *RTT* tab.

**Find a sensor on I2C**
Buses & adapters → choose an adapter (FT232H, Bus Pirate, CH341A or `/dev/i2c-1`) → *Scan*. Found addresses are highlighted with the name of the likely chip.

**Test an MQTT device without a broker**
IoT → MQTT → *Local broker* → point the device to this computer's IP and port 1883.

**Develop a parser without hardware**
Device simulator → e.g. GPS or CRSF → *Run* → *Virtual COM port (/dev/pts/N)*. Your program now reads a "real" port.

---

## Port and USB access (Linux)

| Symptom | Cause and fix |
|---|---|
| `Permission denied` on `/dev/ttyUSB0` | Not in the `dialout` group: `sudo usermod -aG dialout $USER` and log in again |
| CH340 / CP210x appears and disappears immediately | `brltty` grabs the port: `sudo apt remove brltty` |
| Port is busy | USB & access → *Who holds the port* shows the process (ModemManager, another monitor) |
| ST-Link / J-Link / FT232H "not found" or "access denied" | A udev rule is needed: USB & access → *udev rule* |
| BLE: "Bluetooth is off" | The app offers `rfkill unblock` and turns the adapter on |

---

## Building your own binary

The binary is built with PyInstaller from the bundled `main.spec`. All library data (SVD descriptions for pyOCD, libusb, esptool targets, translations and so on) is collected automatically.

```bash
source .venv/bin/activate
pip install pyinstaller pillow
python packaging/make_icons.py          # .png/.ico/.icns icons from core/appicon.py
pyinstaller --noconfirm main.spec
```

- **Linux, default:** a single file `dist/dev-toolkit`. After the build, the spec copies it to the Desktop (not in CI).
- **`EDT_ONEDIR=1` (always on macOS):** a folder `dist/dev-toolkit/` (`dist/Dev Toolkit.app` on macOS) from which installers are packaged:
  - Linux: `packaging/linux/build_packages.sh <version> release` → AppImage, .deb, tar.gz (`SKIP_APPIMAGE=1` skips the AppImage);
  - Windows: `packaging/windows/installer.iss` (Inno Setup 6);
  - macOS: `packaging/macos/build_dmg.sh <version> release`.

Check the built app:

```bash
./dist/dev-toolkit --self-test               # OK / ERR for each component
python packaging/smoke.py dist/dev-toolkit   # self-test + 12 s of headless window run
```

## Tests and CI

```bash
pip install pytest
python -m pytest -q tests
```

More than 130 tests run without hardware and check:
- ESP formats (partition table, NVS, eFuse, core dump), SVD, RTT, ITM/SWO, UF2, MCUmgr (SMP), CRC, COBS/SLIP/HDLC;
- protocols in a "simulator → decoder" loop: CRSF, MAVLink, MSP, SBUS, iBUS, SmartPort, Modbus, SLCAN, NMEA;
- crash decoding, the MQTT broker, ESP OTA against a fake device, calculators with invalid input;
- that every page of the interface opens, in both Ukrainian and English;
- that the translation catalog is complete and its placeholders match the source strings.

GitHub Actions (`.github/workflows/ci.yml`) on every push:
1. runs the tests on Linux, Windows and macOS;
2. builds the app for each OS and checks it with `packaging/smoke.py`;
3. packages the AppImage, .deb, tar.gz, the Windows installer and zip, and the .dmg;
4. publishes the packages to Releases: a push to `main` updates the `nightly` prerelease, a `vX.Y.Z` tag creates a stable release.

**Releasing a version:** change `VERSION` in `core/version.py`, commit, then `git tag v1.2.0 && git push origin v1.2.0`.

## Troubleshooting

- **The app closed or showed an error.** Unexpected exceptions do not kill the program: an error dialog is shown and the details are written to `crash.log`.
- **Where settings and logs live:**
  - Linux: `~/.config/ssh-sftp-manager/` (profiles, settings, `crash.log`, metrics history, build size snapshots);
  - portable mode: if there is a `portable` file or old `ssh_sessions.json` next to the program, data is stored in its folder.
- **`--self-test`** quickly checks the program on another machine.
- **Updates.** Once a day the app asks GitHub Releases whether a new stable version is out. The request contains none of your data. If there is a newer version, **"Update now"** and "Download" buttons appear at the bottom of the window. "Update now" takes the file matching how the app is installed (AppImage, .deb, tar.gz, Windows installer or portable), verifies SHA-256 and restarts the app; profiles and settings are kept. On macOS the new .dmg is opened. Turn the check off in *Settings → Application*.
- **Report a problem**: a button in the error dialog or in *Settings → Application* opens a new GitHub issue with the version, OS and traceback. Paths, user name, IP addresses and passwords are stripped; nothing is sent without you. After a hard crash (segfault) the app offers to report it on the next start.
- When reporting a bug, attach `crash.log`, the `--self-test` output and the board or adapter model.

---

## Interface language and translations

The language is chosen in *Settings → Application → Language*: **Auto** (follows the system language: Ukrainian for a Ukrainian locale, English otherwise), **Українська** or **English**. The change takes effect after a restart. For a one-off run you can also set the `EDT_LANG=en` or `EDT_LANG=uk` environment variable.

Source strings in the code are Ukrainian and are wrapped in `_T("…")` (plain text) or `_TF("… {0}", value)` (formatted). The English catalog is `i18n/en.json` (Ukrainian → English). To add a language, create `i18n/<code>.json` and add it to `LANGUAGES` in `core/i18n.py`.

```bash
python i18n/extract.py             # how many strings are translated, placeholder mismatches
python i18n/extract.py --missing   # untranslated strings as JSON, ready to fill in
python i18n/extract.py --prune     # drop strings that are no longer in the code
```

---

## Project structure

```
main.py               entry point, crash handlers, --self-test
main.spec             PyInstaller configuration (onefile / onedir / .app)
i18n/                 translation catalogs and the extract/check tool
packaging/            icons, AppImage/.deb, Windows installer, .dmg, build smoke test
tests/                automated tests (pytest)
.github/workflows/    CI: tests and builds for Linux / Windows / macOS, publishing to Releases
shell/                main window, navigation, home screen
core/                 theme, styles, section icons, shared widgets, data paths, i18n, updates
ssh/                  SSH terminal, SFTP, systemd, GPIO, monitoring and metrics
serial_tools/         Serial monitor, plots, protocol decoders, crash decoding,
  devtools/           calculators, CRC, encodings, ELF size
  sim/                device simulator
firmware/             ESP32 (esptool, partitions, NVS, eFuse, core dump), STM32
flashers/             RP2040/UF2, AVR, MCUmgr (SMP), ESP OTA
debug/                pyOCD/OpenOCD, RTT, SVD, ITM
buses/                I2C/SPI adapters, sensor identification, flashrom, sigrok, VCD
devices/              USB devices, permissions, udev
iot/                  MQTT client and broker, BLE, mDNS
projects/             "Build" page
board_designer/       board designer and module library
docs/screenshots/     README screenshots (en/ — English interface)
```

---

## Hardware verification status

| Tested on real hardware | Tested against simulators |
|---|---|
| ESP32-C3: chip detection, flashing, partitions, NVS, eFuse, core dump | Bus Pirate, MCUmgr (Zephyr), ESP OTA, RP2040 UF2 drive |
| BLE scanner on the built-in adapter | RTT / SVD / variables (simulated target), SWO over TCP |
| MQTT client and built-in broker, mDNS | Logic analyzer (generated VCD), Make project build |

The ArduPilot / PX4 flasher, log download and mission upload are tested against the vehicle simulator and a bootloader emulator; the Blackbox decoder against real Betaflight logs.

Support for ST-Link / J-Link, FT232H, CH341A, a real Bus Pirate, logic analyzers, RP2040, AVR and nRF is written from documentation and passes tests against simulators, but has not yet been tested on real hardware. If something does not work with your device, open an issue with `crash.log` and the device model.

---

## Dependencies

PyQt6 · PyQt6-Fluent-Widgets · paramiko · pyte · keyring · pyserial · esptool · esp-idf-nvs-partition-gen · esp-coredump · pyelftools · pyocd · pyftdi · smbus2 · paho-mqtt · bleak · zeroconf · cbor2 · openpyxl
