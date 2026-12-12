# PX4 and ArduPilot with ROS 2 (uXRCE-DDS)
<!-- category: Drones; tags: px4 ros2 ros 2 uxrce-dds xrce microxrceagent agent px4_msgs fmu offboard trajectory_setpoint vehicle_command vehicle_status qos best effort ardupilot ap_dds dds_enable ardupilot_msgs companion computer; summary: How a PX4 or ArduPilot flight controller joins the ROS 2 graph through an XRCE-DDS client and agent, which topics appear, how to set up SITL and hardware, QoS, and how to control a drone in Offboard mode. -->

Both autopilots have a built-in **XRCE-DDS** client of the same kind micro-ROS uses ([micro-ROS](article:40-micro-ros)). An **agent** runs on a computer (or an on-board Raspberry Pi / Jetson), and the flight controller's internal messages become ROS 2 topics.

```
┌── flight controller ──┐  UART / UDP  ┌──── companion computer ─────┐
│ uORB / AP_DDS         │◄────────────►│ MicroXRCEAgent ◄─► ROS 2    │
│ XRCE-DDS client       │              │ your nodes (offboard, SLAM) │
└───────────────────────┘              └─────────────────────────────┘
```

## PX4
- The `uxrce_dds_client` is built into PX4 v1.14+. Topics: `/fmu/out/...` (output: status, attitude, odometry, battery) and `/fmu/in/...` (input: commands, setpoints).
- The topic set is defined in the firmware's `dds_topics.yaml`.
- Message types come from the **px4_msgs** package in your workspace. Its branch must match the PX4 version, otherwise the data cannot be decoded. Newer versions add a message version suffix to some topic names (`/fmu/out/vehicle_status_v1`).

### SITL
```bash
make px4_sitl gz_x500            # the client connects to an agent on localhost:8888 (UDP) by itself
MicroXRCEAgent udp4 -p 8888      # or: ros2 run micro_ros_agent micro_ros_agent udp4 --port 8888
ros2 topic list | grep fmu
```

### Hardware
| Parameter | Value |
|---|---|
| `UXRCE_DDS_CFG` | port: TELEM2 or Ethernet |
| `SER_TL2_BAUD` | 921600 (UART) |
| `UXRCE_DDS_AG_IP`, `UXRCE_DDS_PRT` | agent IP and port (Ethernet) |
| `UXRCE_DDS_DOM_ID` | ROS_DOMAIN_ID |

### QoS
`/fmu/out` topics are published as **best effort**. A subscriber with reliable QoS receives nothing:
```bash
ros2 topic echo /fmu/out/vehicle_status --qos-reliability best_effort
```
In code use `rclcpp::SensorDataQoS()` ([QoS](article:33-ros2-qos)).

### Offboard
Controlling the vehicle from a ROS 2 node:
1. Publish `OffboardControlMode` **continuously, at ≥ 2 Hz** (otherwise the vehicle leaves Offboard via a failsafe).
2. Publish the setpoint: `TrajectorySetpoint` (position / velocity).
3. Use `VehicleCommand` to switch to Offboard (`VEHICLE_CMD_DO_SET_MODE`, 1, 6) and arm (`VEHICLE_CMD_COMPONENT_ARM_DISARM`).
4. PX4 coordinates are **NED** (x north, y east, z down) while ROS uses ENU: swap axes and the sign of z when converting.

## ArduPilot (AP_DDS)
- ArduPilot 4.5+ with `DDS_ENABLE = 1`. Topics are prefixed `/ap/`: `/ap/navsat`, `/ap/battery`, `/ap/geopose/filtered`, `/ap/pose/filtered`, `/ap/tf_static`, `/ap/clock`; services `/ap/arm_motors`, `/ap/mode_switch`.
- SITL: `sim_vehicle.py -v ArduCopter --enable-dds`; the client goes to UDP 2019.
- Hardware: `SERIALn_PROTOCOL = 45`, `SERIALn_BAUD = 115` and an agent with `serial --dev ... -b 115200`.
- Types come from the `ardupilot_msgs` package (a ROS 2 workspace with `ardupilot_ros`).

## In this application
- **ROS 2 → micro-ROS**: the "PX4 → ROS 2" or "ArduPilot → ROS 2" profile fills in the transport and port, shows the parameters, and lists the `/fmu/` or `/ap/` topics once connected.
- Run the agent with `ros2 run micro_ros_agent`, Docker, or the standalone **MicroXRCEAgent** (snap `micro-xrce-dds-agent`).
- **Drones → SITL and ROS 2**: start SITL and jump to the agent with one button.

> [!TIP] MAVLink and DDS at the same time
> XRCE-DDS does not replace MAVLink: keep QGroundControl or this app on MAVLink for status and safety, and use ROS 2 for computation and control.

## Sources
- [PX4: ROS 2 User Guide](https://docs.px4.io/main/en/ros2/user_guide.html)
- [PX4: uXRCE-DDS](https://docs.px4.io/main/en/middleware/uxrce_dds.html)
- [PX4: ROS 2 Offboard Control Example](https://docs.px4.io/main/en/ros2/offboard_control.html)
- [ArduPilot: ROS 2](https://ardupilot.org/dev/docs/ros2.html)
- [eProsima Micro XRCE-DDS Agent](https://github.com/eProsima/Micro-XRCE-DDS-Agent)
