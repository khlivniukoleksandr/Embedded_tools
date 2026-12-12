# ROS 2: ros2_control — драйвер двигунів по-правильному
<!-- category: ROS 2; tags: ros2 ros2_control controller_manager hardware interface systeminterface diff_drive_controller joint_state_broadcaster urdf command state interface read write motor мотор encoder енкодер; summary: Архітектура ros2_control — апаратний інтерфейс, менеджер контролерів і готові контролери — і як підключити до неї власну плату з двигунами. -->

**ros2_control** відділяє «як керувати» (контролери) від «як говорити з залізом» (апаратний інтерфейс). Пишете лише інтерфейс до своєї плати — і отримуєте готові `diff_drive_controller`, `joint_trajectory_controller`, одометрію й TF.

## Складові
```
/cmd_vel ─► diff_drive_controller ─► command: wheel_left/velocity ─┐
                         ▲                                          ▼
           state: position, velocity ◄── Hardware interface (ваш C++ плагін) ◄─► плата (UART/CAN)
                         │
            joint_state_broadcaster ─► /joint_states ─► robot_state_publisher ─► TF
```
- **controller_manager** — вузол, що в циклі (наприклад, 50–100 Гц) викликає `read()` → контролери → `write()`.
- **Hardware interface** (`SystemInterface`) — ваш плагін: у `read()` зчитує енкодери, у `write()` надсилає швидкості.
- Інтерфейси описуються в URDF у тезі `<ros2_control>`.

## Опис у URDF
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
  …  (wheel_right_joint так само)
</ros2_control>
```

## Скелет апаратного інтерфейсу
```cpp
hardware_interface::return_type MyBase::read(const rclcpp::Time &, const rclcpp::Duration &) {
  auto r = serial_.request("E\n");          // плата відповідає позиціями енкодерів
  pos_[0] = ticks_to_rad(r.left);  vel_[0] = (pos_[0] - prev_[0]) / period;
  return hardware_interface::return_type::OK;
}
hardware_interface::return_type MyBase::write(const rclcpp::Time &, const rclcpp::Duration &) {
  serial_.send(fmt("V %.3f %.3f\n", cmd_[0], cmd_[1]));   // рад/с на кожне колесо
  return hardware_interface::return_type::OK;
}
```
`read`/`write` викликаються в циклі реального часу — без `sleep`, без довгих очікувань відповіді.

## Команди
```bash
ros2 control list_controllers
ros2 control list_hardware_interfaces
ros2 control load_controller --set-state active diff_drive_controller
```

## Простіший шлях для прототипу
Без ros2_control: плата друкує `enc=… …` у UART, а вузол на Python читає порт і публікує `/odom`. Ще простіше — **міст Serial ↔ ROS 2** у цій програмі (ROS 2 → «Міст Serial»): числа з рядків стають темами, а `/cmd_vel` перетворюється за шаблоном на команду в порт. Для сталого робота краще ros2_control або [micro-ROS](article:40-micro-ros).

Дивіться також: [Двигуни й драйвери](article:30-motors), [Lifecycle і Nav2](article:38-ros2-lifecycle-nav2).

## Джерела
- [ros2_control documentation](https://control.ros.org/jazzy/index.html)
- [Writing a hardware component](https://control.ros.org/jazzy/doc/ros2_control/hardware_interface/doc/writing_new_hardware_component.html)
