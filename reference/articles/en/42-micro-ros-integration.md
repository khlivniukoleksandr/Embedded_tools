# micro-ROS and ROS 2 together: how to combine them
<!-- category: ROS 2; tags: micro-ros microros agent ros2 integration domain qos best_effort time sync raspberry pi docker systemd launch reconnect bridge serial; summary: How to connect a micro-ROS board to a regular ROS 2 system — where to run the agent, domains and QoS, time sync, autostart, several boards and alternatives to micro-ROS. -->

A micro-ROS board becomes part of the ROS 2 graph through the **agent**. From there everything works as usual: RViz, Nav2, rosbag and your own nodes see its topics.

## A typical robot layout
```
ESP32 / STM32 (micro-ROS)            Raspberry Pi / Jetson (ROS 2)                 Laptop (ROS 2)
 encoders, IMU, motors  ──UART──►  micro_ros_agent ─► /odom_raw, /imu, /cmd_vel  ◄─Wi-Fi DDS─►  RViz, rosbag
                                     Nav2, robot_localization, lidar
```
Run the agent on the machine the board is physically connected to (UART/USB), or on one in the same network (UDP).

## What must match
| What | Where it's set |
|---|---|
| `ROS_DOMAIN_ID` | in the **agent's** environment (the board doesn't choose a domain itself; or `rcl_init_options_set_domain_id` in code) |
| RMW on the other machines | as usual for ROS 2 ([DDS and networking](article:34-ros2-dds-network)) |
| Distribution | the library on the board, the agent and ROS 2 all the same (jazzy with jazzy) |
| QoS | a best-effort publisher on the board ⇒ a `qos_profile_sensor_data` subscriber |
| Message types | custom interfaces built into both the firmware and the PC workspace |

## Starting the agent with the robot
From a launch file:
```python
Node(package="micro_ros_agent", executable="micro_ros_agent",
     arguments=["serial", "--dev", "/dev/ttyACM0", "-b", "921600"], output="screen")
```
For a stable port name, add a udev rule (`/dev/robot_base` instead of a changing `/dev/ttyACM0`):
```
SUBSYSTEM=="tty", ATTRS{idVendor}=="303a", ATTRS{idProduct}=="1001", SYMLINK+="robot_base"
```
Or use a systemd service with `Restart=always` if the agent should live independently of launch.

## Time
In messages with a `header.stamp`, the board must put ROS time, not `millis()`:
```c
rmw_uros_sync_session(1000);                         // once after connecting, then periodically
int64_t ns = rmw_uros_epoch_nanos();
msg.header.stamp.sec = ns / 1000000000;  msg.header.stamp.nanosec = ns % 1000000000;
```
Without this, TF and robot_localization will drop the data as stale.

## Turning board data into standard topics
The board publishes the minimum (for example encoder ticks as `Int32MultiArray`). A node on the PC does the heavy work: odometry, `nav_msgs/Odometry`, TF, filtering. This keeps the firmware simple, and the logic is easier to change without reflashing.

## Several boards
- Serial: one agent per port (different `--dev`).
- UDP: one agent on port 8888 serves several boards; the nodes need different names or namespaces.

## Debugging the link
```bash
ros2 run micro_ros_agent micro_ros_agent serial --dev /dev/ttyUSB0 -v6    # every packet in the log
ros2 node list                                                             # did the board's node appear
ros2 topic info /imu --verbose                                             # QoS of the board's publisher
```
In this app, the ROS 2 → "micro-ROS" tab starts the agent (ros2 run or Docker), shows the session state and lists new nodes that appeared from the board.

## When you don't need micro-ROS
| Approach | Pros | Cons |
|---|---|---|
| micro-ROS | real topics/services on the MCU, ROS types | memory, a harder build, needs the agent |
| Custom UART protocol + driver node on the PC | any MCU, full control | you write the driver |
| Text output + this app's **Serial ↔ ROS 2 bridge** | zero PC code, fast prototype | no format guarantees; for debugging |
| ros2_control with a hardware interface | the standard for actuators | a C++ plugin, more code |

See also: [How micro-ROS works](article:40-micro-ros), [micro-ROS on ESP32](article:41-micro-ros-esp32), [ros2_control](article:39-ros2-control).

## Sources
- [micro-ROS Agent](https://github.com/micro-ROS/micro-ROS-Agent)
- [rmw_microxrcedds (time sync, agent ping)](https://github.com/micro-ROS/rmw_microxrcedds)
- [micro-ROS tutorials](https://micro.vulcanexus.org/docs/tutorials/)
