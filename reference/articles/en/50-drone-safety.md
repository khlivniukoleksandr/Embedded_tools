# Safety: preflight checks and failsafe
<!-- category: Drones; tags: safety preflight checklist prearm arm arming failsafe rc failsafe link loss gcs failsafe battery failsafe ekf failsafe geofence rtl land disarm propellers motor test; summary: A preflight checklist, what the ArduPilot and PX4 PreArm checks verify, which failsafes exist (RC loss, telemetry loss, battery, GPS/EKF, geofence), and how to configure and test them on the ground. -->

## Bench work
- **Propellers off** whenever a battery is connected and the drone is attached to a computer. No exceptions.
- Arming on the bench only without propellers and with the frame held.
- The motor test in the app is enabled only after confirming "Propellers removed" and stops as soon as the box is unticked.

## Preflight checklist
1. Frame: screws, cracks, props intact and tight, spin direction correct.
2. Battery charged, secured, connector intact.
3. Transmitter on **first**, off **last**.
4. After power-up, wait for a GPS fix (for GPS modes) and **Ready to arm** with no PreArm errors.
5. Mode switches in a safe position (STABILIZE / ALT_HOLD), throttle at zero.
6. Test the failsafe: switch the transmitter off on the ground (props off) and watch the reaction.
7. Clear area, people at a distance, weather (wind < half the vehicle's maximum speed).

## PreArm checks
The autopilot refuses to arm while something is wrong. Messages arrive as `STATUSTEXT`; in the "✈ Flight" tab log they are yellow or red.
| Message | Cause |
|---|---|
| `PreArm: RC not calibrated` | RC calibration not done |
| `PreArm: Compass not calibrated` / `inconsistent` | compass ([GPS and compass](article:48-gps-compass)) |
| `PreArm: Need Position Estimate` / `GPS: no fix` | GPS mode without a fix |
| `PreArm: Battery below minimum` | `BATT_ARM_VOLT` |
| `PreArm: Throttle too high` | throttle not at zero |
| `PreArm: Accels inconsistent` | accelerometer calibration / overheating |

Do not disable the checks (`ARMING_CHECK = 0`) "to make it fly": each one guards against a real way to crash.

## Failsafe: what the vehicle does when something goes wrong
| Event | ArduPilot | PX4 | Typical action |
|---|---|---|---|
| RC loss | `FS_THR_ENABLE`, `FS_THR_VALUE` | `COM_RC_LOSS_T`, `NAV_RCL_ACT` | RTL, LAND when low |
| Telemetry (GCS) loss | `FS_GCS_ENABLE` | `NAV_DLL_ACT` | RTL or continue the mission |
| Low battery | `BATT_FS_LOW_ACT`, `BATT_FS_CRT_ACT` | `COM_LOW_BAT_ACT` | RTL → LAND |
| EKF / GPS failure | `FS_EKF_ACTION` | `COM_POS_FS_*` | LAND or ALT_HOLD |
| Geofence | `FENCE_ENABLE`, `FENCE_ACTION` | `GF_ACTION` | RTL / LAND |
| Betaflight: signal loss | `failsafe_procedure` | — | DROP (motors off) or GPS RESCUE |

### How the receiver reports signal loss
- ELRS/CRSF, SBUS: the receiver sends a failsafe flag, which is the most reliable. For ELRS set the failsafe mode to "No Pulses" or keep the default, and the FC will see it ([ELRS](article:51-elrs-crsf)).
- PWM receivers: set the receiver failsafe to a throttle below `FS_THR_VALUE`, otherwise the FC cannot tell signal loss from low throttle.

> [!DANGER] Test the failsafe on the ground after every transmitter or receiver change
> Remove the props, arm in STABILIZE and switch the transmitter off. The motors must stop (on the ground) or the mode must change to RTL/LAND (shown on the "✈ Flight" tab).

## Disarming in the air
Disarm stops the motors and the vehicle falls. In the app, the Disarm button asks for confirmation while airborne and sends a forced disarm only after that (an emergency stop, for example when control is lost above people).

## Sources
- [ArduPilot: Pre-Arm Safety Checks](https://ardupilot.org/copter/docs/common-prearm-safety-checks.html)
- [ArduPilot: Failsafe](https://ardupilot.org/copter/docs/failsafe-landing-page.html)
- [PX4: Safety Configuration](https://docs.px4.io/main/en/config/safety.html)
- [Betaflight: Failsafe](https://betaflight.com/docs/wiki/guides/current/Failsafe)
