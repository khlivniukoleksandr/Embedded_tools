# Drone PID tuning
<!-- category: Drones; tags: pid tuning p i d feedforward ff rate angular rate oscillation propwash filters rpm filter gyro lpf notch autotune blackbox ardupilot betaflight px4 atc_rat; summary: How the flight controller's cascade of controllers works, what P, I, D and Feedforward do, how to recognise oscillations and propwash, why gyro filters matter, and how to tune ArduPilot (AutoTune) and Betaflight (sliders, Blackbox) safely. -->

## The controller cascade
```
sticks / navigation → [angle] → angle P controller → desired rotation rate
                    → [rate] → rate PID → mixer → motors
                                ↑
                 gyro (after filtering)
```
- The inner **rate loop** is the important one. It runs at the loop rate (Betaflight 4–8 kHz, ArduPilot 400 Hz–1 kHz), and this is what the PID values tune.
- The outer **angle loop** (ANGLE/STABILIZE) is a simple P: "a 10° tilt → rotate at 45°/s".

## What P, I, D and FF do
| Term | Reacts to | Too little | Too much |
|---|---|---|---|
| **P** | current error | sluggish, "floaty", poor hold | fast oscillations (buzzing), hot motors |
| **I** | accumulated error | drift in wind or with an off-centre CG, leaning after a throttle punch | slow wobble, "bouncy" after a manoeuvre |
| **D** | rate of change of the error | overshoot (bounce-back) after a flip, propwash | hot motors, noise; D amplifies vibration |
| **FF** | stick movement | lag in following the stick | jerky response, overshoot on fast moves |

> [!DANGER] Hot motors are a signal to stop now
> After 30–60 s of flight, touch the motors. If they are too hot to hold a finger on, the D term and gyro noise are the usual cause. Flying with overheating burns windings and ESCs.

## Filters: why PID does not work without them
Motors and props create vibration at 100–600 Hz. The D term differentiates the signal and amplifies noise, so the gyro is filtered:
- **RPM filter** (Betaflight, ArduPilot `INS_HNTCH_MODE=3`): notch filters at each motor's rotation frequency, using bidirectional DShot data ([ESC and DShot](article:47-esc-protocols)). The most effective one.
- **Dynamic notch**: finds peaks in the spectrum (FFT).
- **Low-pass filters** (`gyro_lpf`, `INS_GYRO_FILTER`): the last line of defence; each adds delay.

Less noise → more D is possible → better flight. Mechanics matter more than numbers: balanced props, healthy bearings, soft-mounted FC.

## ArduPilot
1. Starting values: the **Initial Parameters** wizard in Mission Planner (by prop size and battery).
2. Harmonic notch: `INS_HNTCH_*` from an FFT log.
3. **AutoTune**: AUTOTUNE mode on a switch, calm weather, 10+ m altitude. The vehicle twitches each axis and finds `ATC_RAT_RLL_P/I/D` and `ATC_ANG_RLL_P`. Landing and disarming in AUTOTUNE saves them.
4. Manual tuning parameters: `ATC_RAT_RLL_P`, `ATC_RAT_RLL_I`, `ATC_RAT_RLL_D`, `ATC_RAT_RLL_FF`, and the same for PIT and YAW. On the **⚙ Parameters** tab search for `ATC_RAT` and compare files before and after.

## Betaflight
1. Start from the defaults for your class (5" freestyle, etc.) and enable bidirectional DShot + the RPM filter.
2. The **sliders** (Configurator → PID Tuning) scale groups of gains together: "Master Multiplier", "Damping (D)", "Tracking (P,I)", "Stick Response (FF)".
3. Move one slider at a time by 0.1–0.2, fly the same "track", record **Blackbox** and compare the gyro and setpoint plots ([logs](article:55-flight-logs)).
4. Make a `diff all` backup before each series of changes ([CLI](article:54-betaflight-cli)).

## Reading the plot
- **Setpoint** (desired rate) and **gyro** (actual) should track closely. Gyro lagging means too little P/FF. Gyro overshooting and coming back means too little D or too much P.
- Wobble on throttle-down (the drone shakes after dropping) is **propwash**: more D, less filtering, a higher idle (`dyn_idle_min_rpm`).

## Sources
- [ArduPilot: Tuning Process Instructions](https://ardupilot.org/copter/docs/tuning-process-instructions.html)
- [ArduPilot: AutoTune](https://ardupilot.org/copter/docs/autotune.html)
- [Betaflight: PID Tuning Guide](https://betaflight.com/docs/wiki/guides/current/PID-Tuning-Guide)
- [PX4: Multicopter PID Tuning Guide](https://docs.px4.io/main/en/config_mc/pid_tuning_guide_multicopter.html)
