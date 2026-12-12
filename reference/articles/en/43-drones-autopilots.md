# Drones: ArduPilot, PX4, Betaflight, INAV
<!-- category: Drones; tags: drone quadcopter multirotor ardupilot px4 betaflight inav fpv autopilot flight controller fc mavlink msp crsf qgroundcontrol mission planner firmware choice; summary: How the four most common flight controller firmwares differ, which vehicles each is for, how they talk to a computer and what the Drones section does with each. -->

A flight controller (FC) is a board with a microcontroller (STM32 F4/F7/H7), an IMU, a barometer and outputs to the ESCs. What the drone can do is defined by its **firmware**. The four most common ones:

| | ArduPilot | PX4 | Betaflight | INAV |
|---|---|---|---|---|
| Purpose | autonomous missions, copters, planes, VTOL, rovers, boats | autonomy, research, ROS 2, VTOL | FPV freestyle and racing | FPV with GPS: position hold, return, missions |
| Protocol to the PC | MAVLink | MAVLink (+ uXRCE-DDS for ROS 2) | MSP + text CLI | MSP + CLI (MAVLink telemetry only) |
| Ground station | Mission Planner, QGroundControl, MAVProxy | QGroundControl | Betaflight Configurator | INAV Configurator |
| Logs | DataFlash `.bin` on SD | ULog `.ulg` on SD | Blackbox `.bbl` (flash/SD) | Blackbox `.bbl` |
| License | GPLv3 | BSD-3 | GPLv3 | GPLv3 |

## ArduPilot
The most complete firmware: 20+ flight modes, missions with dozens of commands, geofences, a failsafe for every situation, hundreds of supported sensors, DroneCAN and on-board Lua scripts. It is configured with **parameters** (about 1000–1500 of them): `ATC_RAT_RLL_P`, `BATT_CAPACITY`, `FS_THR_ENABLE`… The FC stores the configuration itself; a parameter file is a full backup.

## PX4
A modular architecture on NuttX: modules exchange uORB messages (`vehicle_attitude`, `battery_status`…). These very topics go out to ROS 2 as `/fmu/out/...` through **uXRCE-DDS**, which is why PX4 is a common choice for research and computer control ([PX4 and ROS 2](article:53-px4-ros2)). Modes have different names than in ArduPilot (Position, Altitude, Mission, Return), and so do the parameters: `MPC_XY_VEL_MAX`, `COM_RC_LOSS_T`.

## Betaflight
Firmware for manual FPV flying: minimal latency, a 4–8 kHz PID loop, an RPM filter fed by bidirectional DShot. There are no autonomous missions or real navigation (GPS Rescue is an emergency return only). Settings live in the **CLI**: `set`, `get`, `diff all` ([Betaflight CLI](article:54-betaflight-cli)).

## INAV
Shares its roots with Betaflight but adds navigation: altitude and position hold, return to home, waypoints, planes and wings. Configuration works like Betaflight (MSP + CLI).

## Connecting from this application
1. **Drones** section → connection type:
   - USB (the FC appears as a virtual COM port; the baud rate does not matter over USB);
   - a SiK / RFD900 telemetry radio (57600);
   - UDP 14550 (SITL, a Wi-Fi bridge, MAVProxy `--out`);
   - TCP 5760 (ArduPilot SITL).
2. Protocol — **Auto-detect**: the app listens for a few seconds and recognises MAVLink, MSP, CRSF or SLCAN. Betaflight stays silent until asked, so the app sends an MSP request itself.
3. No hardware? Choose **🧪 Simulator**: a virtual ArduCopter, Betaflight, ELRS or DroneCAN bus.

> [!WARNING] Always remove the propellers when the drone is connected to a computer
> A motor test, ESC calibration, a mixer change or an accidental arm on the bench cause most injuries. See [preflight safety](article:50-drone-safety).

See also: [MAVLink](article:44-mavlink), [flight modes](article:45-flight-modes), [PID tuning](article:46-pid-tuning).

## Sources
- [ArduPilot documentation](https://ardupilot.org/ardupilot/)
- [PX4 User Guide](https://docs.px4.io/main/en/)
- [Betaflight documentation](https://betaflight.com/docs/wiki)
- [INAV on GitHub](https://github.com/iNavFlight/inav)
