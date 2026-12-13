# MAVLink: the drone protocol
<!-- category: Drones; tags: mavlink mavlink2 heartbeat sysid compid parameters param mission command_long command_ack statustext signing tlog gcs ground station 14550 ardupilot px4 protocol frame crc; summary: How MAVLink works — v1/v2 frames, system and component ids, HEARTBEAT, message rates, the parameter, mission and command microservices — and common link problems. -->

**MAVLink** is a binary protocol between the flight controller, the ground control station (GCS), cameras, gimbals and a companion computer. ArduPilot, PX4 and dozens of devices use it. Messages are defined in XML (`common.xml`, `ardupilotmega.xml`); code for C, Python (pymavlink), Rust and others is generated from those definitions.

## Frame
```
MAVLink 2:  FD | len | incompat | compat | seq | sysid | compid | msgid(3) | payload(len) | CRC(2) | [signature 13]
MAVLink 1:  FE | len | seq | sysid | compid | msgid(1) | payload | CRC(2)
```
- The **CRC** is X.25 (CRC-16/MCRF4XX) over the header and payload, plus **CRC_EXTRA**, a byte derived from the message definition. If the sender and receiver use different XML versions, the CRC will not match and the frame is silently dropped.
- MAVLink 2 **truncates trailing zeros** in the payload, so frames are shorter; the receiver pads them back.
- **seq** grows by 1 with every frame from a sender, so gaps reveal lost packets. In the Drones section this is the "lost packets" counter.
- **Signing** (13 bytes) protects against forged commands; the key is set on both the FC and the GCS.

## Who is who: sysid and compid
- **sysid** is the vehicle number (1 by default; different numbers in a swarm). A GCS usually uses 255.
- **compid** is a component inside the vehicle: 1 the autopilot, 100 a camera, 154 a gimbal, 191 a companion computer…
- Every participant sends a **HEARTBEAT** once a second (vehicle type, autopilot, mode, armed). No HEARTBEAT for 3–5 s means the link is lost; the telemetry (GCS) failsafe relies on this.

## Message rates
Over USB/radio, ArduPilot sends little until the GCS asks:
- the old way is `REQUEST_DATA_STREAM` (groups: attitude, position, RC…) or the `SRn_*` parameters;
- the new way is `MAV_CMD_SET_MESSAGE_INTERVAL` for a specific message (in microseconds; −1 disables it).

The **🔎 Messages** tab shows every message type with its rate and fields. Select a type → "Set for type" to change its rate. Double-click a field to plot it.

## Microservices
| Service | How it works |
|---|---|
| Parameters | `PARAM_REQUEST_LIST` → a stream of `PARAM_VALUE` (with index and total count). Missing indices are re-requested with `PARAM_REQUEST_READ`. Writing: `PARAM_SET` → the vehicle answers with `PARAM_VALUE` carrying the actual value |
| Commands | `COMMAND_LONG` / `COMMAND_INT` → `COMMAND_ACK` (ACCEPTED, DENIED, UNSUPPORTED, IN_PROGRESS…) |
| Missions | Reading: `MISSION_REQUEST_LIST` → `MISSION_COUNT` → for each item `MISSION_REQUEST_INT` → `MISSION_ITEM_INT` → `MISSION_ACK`. Writing is the reverse: the GCS sends `MISSION_COUNT` and the vehicle asks for each item. The `mission_type` field: 0 mission, 1 geofence, 2 rally points. In ArduPilot mission item 0 is the home position |
| Text | `STATUSTEXT`: autopilot messages (PreArm, EKF, failsafe) with a severity level |
| Logs | `LOG_REQUEST_LIST` / `LOG_REQUEST_DATA`: download `.bin` files without removing the SD card |

> [!TIP] A parameter value is always a float in the frame
> Integer parameters (`int32`) travel as float. Large integers (> 16,777,216) lose precision unless the GCS honours the `param_type` field. ArduPilot sends them bit-for-bit inside the float.

## Common problems
- **No data over USB although the port is open**: ArduPilot runs MAVLink on USB (`SERIAL0`) by default. If a telemetry port has another function (`SERIALn_PROTOCOL`), there will be no MAVLink there.
- **Garbage instead of frames over the radio**: the radio and FC port baud rates (`SERIALn_BAUD`, 57 = 57600) do not match.
- **Two ground stations at once**: both work if they have different sysids. MAVProxy or mavlink-router splits the stream (`--out udp:...`). In the Drones section the "↗ GCS" checkbox does this: the vehicle's stream goes to QGroundControl / Mission Planner on `127.0.0.1:14550` and their commands go back to the vehicle.
- **A command gets no answer**: check target_system / target_component and whether the firmware supports that `MAV_CMD`.

See also: [flight modes](article:45-flight-modes), [log analysis](article:55-flight-logs), [SITL](article:56-sitl).

## Sources
- [MAVLink Developer Guide](https://mavlink.io/en/)
- [Serialization (frame and CRC_EXTRA)](https://mavlink.io/en/guide/serialization.html)
- [Parameter Protocol](https://mavlink.io/en/services/parameter.html)
- [Mission Protocol](https://mavlink.io/en/services/mission.html)
- [ArduPilot: MAVLink Basics](https://ardupilot.org/dev/docs/mavlink-basics.html)
