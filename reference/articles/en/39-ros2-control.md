# ROS 2: ros2_control — a motor driver done right
<!-- category: ROS 2; tags: ros2 ros2_control controller_manager hardware interface systeminterface diff_drive_controller joint_state_broadcaster urdf command state interface read write motor encoder; summary: The ros2_control architecture — hardware interface, controller manager and ready-made controllers — and how to connect your own motor board to it. -->

**ros2_control** separates "how to control" (controllers) from "how to talk to the hardware" (the hardware interface). You write only the interface to your board and get the ready-made `diff_drive_controller`, `joint_trajectory_controller`, odometry and TF.

## Parts
```
/cmd_vel ─► diff_drive_controller ─► command: wheel_left/velocity ─┐
                         ▲                                          ▼
           state: position, velocity ◄── Hardware interface (your C++ plugin) ◄─► board (UART/CAN)
                         │
            joint_state_broadcaster ─► /joint_states ─► robot_state_publisher ─► TF
```
- **controller_manager**: the node that runs a loop (for example 50–100 Hz) calling `read()` → controllers → `write()`.
- **Hardware interface** (`SystemInterface`): your plugin. `read()` reads the encoders; `write()` sends the velocities.
- The interfaces are described in the URDF in a `<ros2_control>` tag.

## URDF description
```xml
<ros2_control name="base" type="system">
  <hardware>
    <plugin>my_base/MyBaseHardware</plugin>
    <param name="port">/dev/ttyACM0</param>
  </hardware>
  <joint name="wheel_left_joint">
    <command_interface name="velocity"/>
    <state_interface name="position"/>
    <state_interface name="velocity"/>
  </joint>
  …  (wheel_right_joint the same way)
</ros2_control>
```

## Hardware interface skeleton
```cpp
hardware_interface::return_type MyBase::read(const rclcpp::Time &, const rclcpp::Duration &) {
  auto r = serial_.request("E\n");          // the board replies with encoder positions
  pos_[0] = ticks_to_rad(r.left);  vel_[0] = (pos_[0] - prev_[0]) / period;
  return hardware_interface::return_type::OK;
}
hardware_interface::return_type MyBase::write(const rclcpp::Time &, const rclcpp::Duration &) {
  serial_.send(fmt("V %.3f %.3f\n", cmd_[0], cmd_[1]));   // rad/s per wheel
  return hardware_interface::return_type::OK;
}
```
`read` and `write` run in a real-time loop: no `sleep`, no long waits for a reply.

## Commands
```bash
ros2 control list_controllers
ros2 control list_hardware_interfaces
ros2 control load_controller --set-state active diff_drive_controller
```

## A simpler path for a prototype
Without ros2_control, the board prints `enc=… …` over UART, and a Python node reads the port and publishes `/odom`. Simpler still is this app's **Serial ↔ ROS 2 bridge** (ROS 2 → "Serial bridge"): numbers in lines become topics, and `/cmd_vel` is turned into a port command through a template. For a long-lived robot, prefer ros2_control or [micro-ROS](article:40-micro-ros).

See also: [Motors and drivers](article:30-motors), [Lifecycle and Nav2](article:38-ros2-lifecycle-nav2).

## Sources
- [ros2_control documentation](https://control.ros.org/jazzy/index.html)
- [Writing a hardware component](https://control.ros.org/jazzy/doc/ros2_control/hardware_interface/doc/writing_new_hardware_component.html)
