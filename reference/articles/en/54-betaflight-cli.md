# Betaflight / INAV: CLI, MSP and backups
<!-- category: Drones; tags: betaflight inav cli diff dump diff all save exit set get resource serial aux feature msp multiwii serial protocol backup restore firmware configurator dfu target; summary: How the Betaflight and INAV command line works, which commands you need daily, how to make and compare `diff all` backups, how to restore settings after flashing and what the MSP protocol is. -->

## Two ways to talk to the flight controller
- **MSP** (MultiWii Serial Protocol) is binary request/response: `$M<` + length + command + data + checksum. The configurator uses it to poll status, attitude, battery and RC channels. The FC **never sends anything on its own**; it only answers.
- **CLI** is a text console. Enter by sending `#` to the port; leave with `exit` (no save) or `save` (save). Both **reboot** the FC.

The **🛠 Betaflight / INAV** tab of the Drones section polls MSP (status, motors, battery) and switches to console mode for the CLI, pausing the polling.

## Everyday commands
| Command | What it does |
|---|---|
| `diff all` | only changed settings of all profiles: **the best backup** |
| `dump` | all settings, including defaults |
| `get <part of a name>` | find a setting: `get gyro` |
| `set <name> = <value>` | change it: `set motor_pwm_protocol = DSHOT600` |
| `status` | CPU, loop time, sensors, errors |
| `resource` | pin assignments (motors, UARTs, LED) |
| `serial` | UART functions: `serial 1 64 115200 57600 0 115200` (64 = receiver) |
| `aux` | modes on AUX channels |
| `feature` | features: `feature -AIRMODE` disables one |
| `profile N` / `rateprofile N` | switch PID / rates profile |
| `defaults nosave` | reset to defaults without saving |
| `bl` / `dfu` | reboot into the bootloader for flashing |

## Backup and compare
1. "💾 Backup (diff all)": the app runs `diff all` and saves the text to a file (the name contains the craft name and date).
2. "⚖ Compare…": compares a file with the FC's current state (or two files with each other). The comparison is section-aware (`profile 0`, `rateprofile 1`), so identical lines in different profiles are not confused.
3. Make a copy **before** a firmware update or PID changes, and after a successful tune.

## Restoring after flashing
- A new **major** version (4.4 → 4.5) may rename settings. Send `diff all` in portions and read the replies: `###ERROR: ...` lines mean an unknown setting, so find its new name in the release notes.
- Do not restore a `dump` from an old version wholesale: it overwrites the new defaults with old ones.
- "📂 Restore from file…" sends the commands from a file one by one; after checking, press "save + reboot".

## Target and flashing
- Betaflight 4.4+ is built for a specific board (cloud build) with a chosen feature set. The board is identified by `board_name` / `manufacturer_id`.
- Flash with Betaflight Configurator; if the board will not enter DFU, hold the BOOT button while plugging in USB. An STM32 in DFU mode can also be flashed from the **STM32** section of this app.

> [!WARNING] `save` and `exit` reboot the flight controller
> The USB port disappears for 1–3 s. The app reconnects, but unsaved changes are lost after `exit`, which is handy for experiments.

## Sources
- [Betaflight: CLI](https://betaflight.com/docs/wiki/guides/current/Cli)
- [Betaflight: firmware installation](https://betaflight.com/docs/wiki/getting-started/firmware-installation)
- [MSP protocol (Betaflight)](https://github.com/betaflight/betaflight/tree/master/src/main/msp)
- [INAV: CLI](https://github.com/iNavFlight/inav/blob/master/docs/Cli.md)
