# Flight modes: ArduPilot, PX4, Betaflight
<!-- category: Drones; tags: flight mode stabilize alt_hold loiter poshold guided auto rtl land acro angle horizon position altitude mission offboard return smartrtl brake switch aux channel; summary: Which flight modes exist, what the autopilot and the pilot each do in them, which sensors they need, and how to put a set of modes on a transmitter switch. -->

The mode decides what controls the vehicle: the sticks directly, stabilisation, or GPS navigation. The more automation, the more sensors must work correctly.

## Levels of automation
| Level | Pilot commands | Needs | ArduPilot | PX4 | Betaflight / INAV |
|---|---|---|---|---|---|
| Acro | rotation rate | gyro | ACRO | Acro | Acro (no mode) / ACRO |
| Stabilised | tilt angle, manual throttle | gyro + accelerometer | STABILIZE | Stabilized | ANGLE, HORIZON |
| Altitude hold | tilt, climb rate | + barometer | ALT_HOLD | Altitude | — / ALTHOLD |
| Position hold | horizontal velocity | + GPS + compass | LOITER, POSHOLD | Position | GPS Rescue (emergency) / POSHOLD |
| Autonomous | nothing (plan or commands) | everything + mission | AUTO, GUIDED | Mission, Offboard | — / WP MISSION |
| Return | nothing | GPS + home | RTL, SMART_RTL | Return | GPS Rescue / RTH |
| Landing | nothing | altitude | LAND | Land | — |

## ArduPilot Copter: main modes
- **STABILIZE**: manual throttle, limited angles (`ANGLE_MAX`). The basic mode for a first flight.
- **ALT_HOLD**: throttle at centre holds altitude using the barometer. The wind drifts the vehicle.
- **LOITER**: holds a point using GPS; the sticks set velocity. Needs good GPS (HDOP < 1.5, 8+ satellites) and a calibrated compass.
- **POSHOLD**: like LOITER, but the sticks control the lean angle directly (closer to a manual feel).
- **AUTO** runs the mission. **GUIDED** follows commands from a GCS or companion computer ("fly to a point", velocities).
- **RTL**: climb to `RTL_ALT`, fly home, land. **SMART_RTL** returns along the path flown.
- **BRAKE** stops sharply; **LAND** lands in place.

## PX4 Multicopter
Manual / Stabilized → Altitude → Position (the main one) → Mission, Return, Land, Hold, Offboard. **Offboard** takes setpoints from a companion computer (MAVLink or ROS 2) and needs a command stream of at least 2 Hz, otherwise a failsafe triggers ([PX4 and ROS 2](article:53-px4-ros2)).

## Betaflight
Modes are enabled by AUX channel ranges (`aux` in the CLI), not by a single switch:
- without ANGLE/HORIZON the drone flies in **Acro**;
- **ANGLE** limits tilt; **HORIZON** self-levels near stick centre and flips at the ends;
- **AIR MODE** keeps control at zero throttle (essential for freestyle);
- **GPS RESCUE** is an emergency GPS return (not for normal navigation);
- **ARM** and **BEEPER** are AUX "modes" too.

## Putting modes on the transmitter
- A 3-position switch gives 3 modes; 6 need a mix of two switches. In ArduPilot this is channel `FLTMODE_CH` (usually 5) with `FLTMODE1..6` mapped to PWM ranges.
- A recommended set for a GPS copter: **STABILIZE / ALT_HOLD / LOITER** plus a separate **RTL** switch.
- Check on the ground: flip the switches and watch the mode name on the "✈ Flight" tab of the Drones section.

> [!WARNING] A GPS mode will not engage without a fix
> ArduPilot refuses to switch to LOITER/AUTO (or to arm in those modes) with `PreArm: Need Position Estimate`. If GPS is lost in flight, LOITER falls back to LAND or ALT_HOLD depending on `FS_EKF_ACTION`.

See also: [safety and failsafe](article:50-drone-safety), [GPS and compass](article:48-gps-compass).

## Sources
- [ArduPilot Copter: Flight Modes](https://ardupilot.org/copter/docs/flight-modes.html)
- [PX4: Flight Modes (Multicopter)](https://docs.px4.io/main/en/flight_modes_mc/)
- [Betaflight: Modes (Auxiliary) tab](https://betaflight.com/docs/wiki/app/auxiliary-tab)
