# ESC: PWM, OneShot, DShot, BLHeli, AM32
<!-- category: Drones; tags: esc speed controller pwm oneshot oneshot125 multishot dshot dshot150 dshot300 dshot600 bidirectional bidir rpm telemetry erpm blheli blheli_s blheli_32 bluejay am32 4in1 throttle calibration desync motor protocol; summary: How the flight controller drives the speed controllers — analogue PWM/OneShot and digital DShot, bidirectional DShot for the RPM filter, the BLHeli_S, Bluejay, BLHeli_32 and AM32 firmwares — and how to choose a protocol and avoid problems. -->

An **ESC** (Electronic Speed Controller) turns the flight controller's command into three-phase power for a brushless motor. Between the FC and the ESC there is one signal wire per motor (plus ground). The protocol on that wire sets the latency and precision, and decides whether the ESC can report RPM.

## Protocols
| Protocol | Signal | Command length | Calibration | Note |
|---|---|---|---|---|
| PWM | 1000–2000 µs pulse, 50–490 Hz | up to 2 ms | needed | works with everything, slow; planes, servos |
| OneShot125 | 125–250 µs | 0.25 ms | needed | legacy |
| Multishot | 5–25 µs | 25 µs | needed | legacy |
| **DShot150/300/600** | 16-bit digital frame | 107 / 53 / 27 µs | **not needed** | the standard for multirotors |
| DShot + bidirectional | frame out + eRPM back | same | not needed | per-motor RPM → RPM filter |

## DShot
A frame is 16 bits: 11 bits of throttle (0–2047), a telemetry request bit and a 4-bit CRC.
- Values 48–2047 are throttle; 1–47 are **special commands** (beep, spin direction, save, LED).
- A digital signal does not drift with temperature, so no throttle calibration is needed, and noise on the wire is rejected by the CRC.
- The higher the rate (600), the more sensitive the link is to long wires and interference. For a 4in1 ESC next to the FC use DShot600; for long wires on large frames use DShot300.

### Bidirectional DShot
The ESC replies on the same wire with an **eRPM** frame (electrical RPM). The FC divides it by the motor's pole pairs (`motor_poles` / `MOT_POLES`, usually 14 magnets → 7 pairs) to get the real RPM of each motor. The gyro **RPM filter** runs on this, and it is the biggest tuning improvement available ([PID](article:46-pid-tuning)).
- Betaflight: `set dshot_bidir = ON`, `set motor_poles = 14`.
- ArduPilot: `SERVO_BLH_BDMASK` (motor mask), `INS_HNTCH_MODE = 3`.
- Requires ESC firmware with support: Bluejay or BLHeli_S with RPM telemetry, BLHeli_32, AM32.

## ESC firmware
| Firmware | ESC microcontroller | Status |
|---|---|---|
| BLHeli_S | 8-bit (EFM8 / Silabs) | no longer developed; bidirectional DShot only in paid forks |
| **Bluejay** | 8-bit (same hardware as BLHeli_S) | open source, bidirectional DShot, startup tunes |
| BLHeli_32 | 32-bit (ARM) | development **ended** in 2024 |
| **AM32** | 32-bit (STM32, AT32, GD32) | open source, active, replacement for BLHeli_32 |

ESC firmware and settings are changed through the FC (passthrough) in ESC Configurator (a web app for Bluejay/BLHeli_S/AM32) or BLHeliSuite32. ArduPilot supports passthrough with `SERVO_BLH_AUTO = 1`.

## Throttle calibration (PWM/OneShot only)
The ESC must know which pulse lengths mean 0 % and 100 %.
1. **Remove the propellers.**
2. ArduPilot: the "ESC (throttle calibration)" command on the "✈ Flight" tab, or the procedure with throttle at maximum when power is applied. Betaflight: Motors tab, Master slider to maximum, apply power, then move it to minimum.
3. After the beeps the ESC remembers the range.

## Common problems
- **A motor spins the wrong way**: reverse it with a DShot command in ESC Configurator, or swap any two of the three motor wires.
- **Desync** (the motor stutters and stops on a throttle punch): increase `Rampup power` / timing in the ESC, and check the power capacitor (low-ESR 470–1000 µF next to the 4in1).
- **"Motors beep and won't arm"**: the ESC sees no signal (wrong protocol or pin). In Betaflight check `resource MOTOR` and `motor_pwm_protocol`.
- **Motor test in the app**: "🛠 Betaflight / INAV" tab → "Motors", only with the "Propellers removed" box ticked.

## Sources
- [Betaflight: DShot RPM Filtering](https://betaflight.com/docs/wiki/guides/current/DSHOT-RPM-Filtering)
- [ArduPilot: DShot ESCs](https://ardupilot.org/copter/docs/common-dshot-escs.html)
- [Bluejay](https://github.com/bird-sanctuary/bluejay)
- [AM32](https://github.com/am32-firmware/AM32)
- [ESC Configurator](https://esc-configurator.com/)
