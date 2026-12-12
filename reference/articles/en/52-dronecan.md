# DroneCAN (UAVCAN v0)
<!-- category: Drones; tags: dronecan uavcan can bus slcan canable peripherals gps compass esc node node id nodestatus getnodeinfo parameters dynamic allocation 1mbit ardupilot px4 here3 cuav; summary: What DroneCAN is and why drones use CAN, how identifiers and transfers work (tail byte, multi-frame transfers), standard messages, nodes and dynamic node ids, and how to inspect the bus through an SLCAN adapter. -->

**DroneCAN** is a protocol on top of the CAN bus for drone peripherals: GPS with compass (Here3, CUAV NEO), ESCs, current sensors, airspeed sensors, rangefinders. It started as UAVCAN v0; after UAVCAN v1 (Cyphal) split off, the original protocol continued as DroneCAN. ArduPilot and PX4 support it.

## Why CAN
- Two wires (CAN_H, CAN_L) for every device: a bus instead of one UART each.
- The differential signal resists interference from power wiring.
- Each node has a number, reports its health and is configured from the FC.
- The bit rate is **1 Mbit/s**. 120 Ω terminators go at both ends of the bus.

## Frame identifier (29 bits)
```
message:     priority(5) | type id(16)                     | 0 | source node(7)
service:     priority(5) | type id(8) | req(1) | dest(7)   | 1 | source node(7)
anonymous:   priority(5) | discriminator(14) | type id(2)  | 0 | 0
```
- **Messages** are broadcasts (NodeStatus, Fix2, esc.Status).
- **Services** are addressed request/response pairs (GetNodeInfo, param.GetSet, RestartNode).
- **Anonymous** frames come from a node without an id yet (used only to obtain one).

## Transfers and the tail byte
The last byte of each CAN frame is the **tail byte**: `start | end | toggle | transfer id(5)`.
- Data ≤ 7 bytes: a single frame (start = end = 1).
- Longer data: several frames. They begin with a 2-byte **transfer CRC** (CRC-16-CCITT seeded with the 64-bit data type signature), the toggle bit alternates and the transfer id stays the same.
- Fields are serialised as a bit stream, so for example the ESC's `int18` RPM takes exactly 18 bits.

## Standard messages
| ID | Type | Contents |
|---|---|---|
| 341 | NodeStatus | uptime, health (OK/WARNING/ERROR/CRITICAL), mode |
| 1063 | gnss.Fix2 | coordinates, altitude, velocity, satellites, fix type |
| 1002 | ahrs.MagneticFieldStrength2 | magnetic field (compass) |
| 1034 | esc.Status | ESC voltage, current, temperature, RPM |
| 1092 | power.BatteryInfo | battery |
| 1030 | esc.RawCommand | throttle commands from the FC |
| 16383 | debug.LogMessage | text messages from nodes |

## Node ids
- A static **Node ID** (1–125) set in the node's parameters, or a **dynamic** one: a node without an id sends anonymous requests with its 16-byte unique ID in parts, and a server (usually the FC) hands out a free number.
- ArduPilot: `CAN_P1_DRIVER = 1`, `CAN_D1_PROTOCOL = 1` (DroneCAN), `CAN_D1_UC_NODE` is the FC's own id.

## Inspecting the bus from a computer
You need an **SLCAN** adapter: CANable, USBtin, or an ArduPilot FC in SLCAN mode (`CAN_SLCAN_CPORT`). On the **🔗 DroneCAN** tab of the Drones section:
1. Bit rate 1 Mbit/s. "Listen only" mode means the adapter transmits nothing (safe on a live bus).
2. Node table: ID, name, health, uptime, versions, which messages it sends.
3. Selected node → decoded data (Fix2, ESC, battery).
4. Untick "listen only" to enable **Info** (GetNodeInfo), **Parameters** (read and write via param.GetSet), **Save on node** (ExecuteOpcode SAVE) and **Restart**.
5. "Dynamic node ID server": use it when there is no FC on the bus and peripherals need an id.

> [!NOTE] Without an FC the ESCs will not spin the motors
> Watching the bus is safe. But do not send esc.RawCommand from a computer with propellers on the motors.

## Sources
- [DroneCAN: Specification](https://dronecan.github.io/Specification/)
- [DroneCAN: standard data types](https://dronecan.github.io/Specification/7._List_of_standard_data_types/)
- [ArduPilot: DroneCAN Setup](https://ardupilot.org/copter/docs/common-uavcan-setup-advanced.html)
- [PX4: DroneCAN](https://docs.px4.io/main/en/dronecan/)
