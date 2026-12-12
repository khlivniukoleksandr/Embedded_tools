# Flight logs: how to read them and what to look for
<!-- category: Drones; tags: log dataflash bin ulog ulg tlog blackbox bbl bfl csv analysis vibration vibe battery sag ekf gps modes err crash mission planner flight review plotjuggler blackbox explorer plot; summary: Which logs ArduPilot, PX4 and Betaflight write, how to open them in the Drones section, and what to check after a flight or a crash — vibration, power, GPS/EKF, PID response, messages and modes. -->

## Formats
| Autopilot | File | Where | Contents |
|---|---|---|---|
| ArduPilot | `.bin` (DataFlash) | SD card, `LOG_BACKEND_TYPE` | self-describing: FMT records describe the fields of all others (ATT, GPS, BAT, RCIN, VIBE, MSG, PARM…) |
| ArduPilot / PX4 | `.tlog` | written by the GCS | timestamped MAVLink telemetry: only what arrived over the radio |
| PX4 | `.ulg` (ULog) | SD card | uORB topics: `vehicle_attitude`, `battery_status`, `vehicle_status`… plus parameters and messages |
| Betaflight / INAV | `.bbl` / `.bfl` (Blackbox) | flash chip or SD | gyro, setpoint, PID terms, motors at a high rate (1–2 kHz) |

## Opening a log in the app
The **📈 Flight logs** tab:
1. "📂 Open log…": `.bin`, `.ulg`, `.tlog`, `.csv`; `.bbl/.bfl` needs the `blackbox_decode` tool (Betaflight blackbox-tools) on the PATH.
2. At the top, a summary: duration, distance, maximum altitude, minimum voltage, maximum current, number of errors and the sequence of modes.
3. On the left, a tree of series and fields with point counts and rates. Tick fields to plot them; the search box filters the tree.
4. The plot: the wheel zooms in time, dragging pans, a double-click shows the whole flight. Yellow dashed lines are mode changes.
5. The map on the right shows the track; the plot cursor moves a marker on the map.
6. At the bottom: messages (a double-click jumps the plot to that moment), parameters from the log, vehicle information.
7. "⤓ CSV of selected series": for Excel, Python, PlotJuggler.

## What to check
### Vibration
- ArduPilot: `VIBE.VibeX/Y/Z` < 30 m/s² is good; > 60 is a problem (position drifts, EKF failures are possible). `VIBE.Clip0..2` > 0 means the accelerometer is saturating.
- PX4: `vehicle_acceleration`, `sensor_combined`; the spectrum in Flight Review.

### Power
- `BAT.Volt` (ArduPilot), `battery_status.voltage_v` (PX4): sag under throttle. A sudden drop of 1+ V per cell means a weak battery or very high current.
- Compare `BAT.Curr` with the C rating ([LiPo](article:49-lipo)).
- `POWR.Vcc` is the FC's 5 V supply: dips below 4.5 V cause reboots.

### Position
- `GPS.NSats`, `GPS.HDop`, `XKF4.SV` / `SH` (EKF innovations). Position jumps or "EKF variance" point to GPS, the compass or vibration ([GPS and compass](article:48-gps-compass)).

### Controller response
- `RATE.RDes` vs `RATE.R` (ArduPilot), `vehicle_rates_setpoint` vs `vehicle_angular_velocity` (PX4), `setpoint` vs `gyroADC` (Blackbox). A gap is a reason to adjust PID ([PID tuning](article:46-pid-tuning)).
- Motor saturation: `RCOU` near maximum (≈ 1900–2000) means not enough thrust or an unbalanced vehicle.

### Crash
1. Find the moment in the message table: `ERR`, `Crash`, `failsafe`, a mode change.
2. Look 1–3 s before it: voltage, vibration, motors (one at maximum and another at minimum points to a failed motor, ESC or prop).
3. Mode and stick inputs (`RCIN`): was it a pilot action?

> [!TIP] The FC writes logs to the SD card even without telemetry
> A `.tlog` only contains what made it over the radio. For a crash investigation always take the `.bin` / `.ulg` from the card.

## Sources
- [ArduPilot: Logs](https://ardupilot.org/copter/docs/common-logs.html)
- [ArduPilot: Measuring Vibration](https://ardupilot.org/copter/docs/common-measuring-vibration.html)
- [PX4: Flight Log Analysis](https://docs.px4.io/main/en/log/flight_log_analysis.html)
- [PX4: ULog File Format](https://docs.px4.io/main/en/dev_log/ulog_file_format.html)
- [Betaflight blackbox-tools](https://github.com/betaflight/blackbox-tools)
