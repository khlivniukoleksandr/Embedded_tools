# GPS and compass on a drone
<!-- category: Drones; tags: gps gnss compass magnetometer mag calibration hdop satellites fix 3d rtk ublox m8n m10 ekf ekf3 interference toilet bowl declination rtl position; summary: How a drone knows its position and heading — GNSS receiver, magnetometer, EKF — which quality figures to watch (fix, satellites, HDOP), how to calibrate the compass and how to deal with interference from power wiring. -->

Position-hold modes, missions and return-to-home ([flight modes](article:45-flight-modes)) rely on an **estimate of position and heading**. A filter (the EKF in ArduPilot and PX4) computes it from GPS, compass, barometer and IMU.

## GNSS receiver
- Modern modules (u-blox M8/M9/M10, u-blox F9P for RTK) receive several systems: GPS, Galileo, GLONASS, BeiDou.
- Connection: UART (ArduPilot `SERIALn_PROTOCOL = 5`) or **DroneCAN** ([DroneCAN](article:52-dronecan)).
- A cold-start first fix can take minutes; with a backup battery on the module it takes seconds.

| Figure | Good | Bad |
|---|---|---|
| Fix type | 3D_FIX, DGPS, RTK | NO_FIX, 2D_FIX |
| Satellites | 12+ | < 8 |
| HDOP | < 1.0 | > 2.0 |
| Accuracy (eph) | < 1.5 m | > 5 m |

On the "✈ Flight" tab this is the **GPS** gauge: fix type, satellite count and HDOP.

## Compass (magnetometer)
GPS gives position but not the direction the drone faces while hovering; the compass does. The typical symptom of a bad compass is **toilet bowling**: in LOITER the drone circles in a widening spiral.

### Calibration
- Calibrate the compass **outdoors**, away from metal, cars and reinforced concrete.
- ArduPilot: "Calibration… → Compass", then rotate the drone around all axes until the sphere is filled. Mission Planner shows progress; reboot afterwards.
- Large offsets (`COMPASS_OFS_*` > 600) point to iron or a magnet nearby.

### Interference
- Battery and ESC power wires create a magnetic field proportional to current. A compass in a mast-mounted GPS module is the best option.
- **CompassMot** (ArduPilot) measures the effect of current and compensates for it: `COMPASS_MOT_*`.
- Twist the "+" and "−" power wires together so their fields cancel.

## EKF and declination
- ArduPilot knows the declination (difference between magnetic and true north) from a built-in table by location.
- `PreArm: EKF3 not started` / `EKF variance` means the estimate is unstable: wait for a fix, check the compass, do not arm indoors in a GPS mode.
- Several compasses: ArduPilot picks the primary with `COMPASS_PRIMARY`; disable a faulty one (`COMPASS_USE2 = 0`).

> [!TIP] Home is set when you arm
> ArduPilot stores the home point when arming with a GPS fix. Arm without a fix and RTL will head to wherever the fix first appeared. On the Drones section map, home is the green "H" marker.

## Sources
- [ArduPilot: Compass Calibration](https://ardupilot.org/copter/docs/common-compass-calibration-in-mission-planner.html)
- [ArduPilot: GPS / Compass](https://ardupilot.org/copter/docs/common-positioning-landing-page.html)
- [PX4: GNSS](https://docs.px4.io/main/en/gps_compass/)
- [u-blox MAX-M10](https://www.u-blox.com/en/product/max-m10-series)
