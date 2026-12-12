# ROS 2: launch-файли, аргументи й параметри
<!-- category: ROS 2; tags: ros2 launch launch.py xml yaml launchargument launchconfiguration node remap remapping parameters params.yaml namespace include use_sim_time; summary: Запуск кількох вузлів одним файлом — Python і XML launch, аргументи, YAML-параметри, перейменування тем, вкладені launch-файли. -->

Launch-файл запускає набір вузлів з потрібними параметрами, просторами імен і перейменуваннями. Формати: Python (`*.launch.py` — найгнучкіший), XML і YAML.

## Python
```python
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.substitutions import FindPackageShare

def generate_launch_description():
    port = LaunchConfiguration("port")
    return LaunchDescription([
        DeclareLaunchArgument("port", default_value="/dev/ttyUSB0"),
        Node(package="my_driver", executable="driver", name="base",
             parameters=[PathJoinSubstitution([FindPackageShare("my_robot"), "config", "base.yaml"]),
                         {"port": port}],
             remappings=[("cmd_vel", "/robot/cmd_vel")],
             output="screen"),
        Node(package="rplidar_ros", executable="rplidar_node", namespace="front"),
    ])
```

## XML — те саме коротше
```xml
<launch>
  <arg name="port" default="/dev/ttyUSB0"/>
  <node pkg="my_driver" exec="driver" name="base" output="screen">
    <param from="$(find-pkg-share my_robot)/config/base.yaml"/>
    <param name="port" value="$(var port)"/>
    <remap from="cmd_vel" to="/robot/cmd_vel"/>
  </node>
</launch>
```

## Файл параметрів
```yaml
base:                     # ім'я вузла; для всіх вузлів — шаблон із двома зірочками
  ros__parameters:
    port: /dev/ttyUSB0
    wheel_radius: 0.033
    publish_tf: true
```

## Запуск
```bash
ros2 launch my_robot bringup.launch.py port:=/dev/ttyACM0
ros2 launch my_robot bringup.launch.py --show-args      # які аргументи є
ros2 launch ./local_test.launch.py                       # файл за шляхом
```
- Файли мають бути встановлені в `share/<пакет>/launch` (див. [colcon](article:32-ros2-workspace)).
- `IncludeLaunchDescription` вкладає інші launch-файли — так збирають «bringup» робота.
- `use_sim_time:=true` — для симуляції й відтворення bag.
- Ctrl+C завершує всі вузли; вузол, що впав, launch не перезапускає, якщо не вказано `respawn=True`.

У розділі ROS 2 → «Lifecycle і launch» програма знаходить launch-файли робочого простору й запускає їх локально або на роботі, з виводом у вікні.

Дивіться також: [Lifecycle і Nav2](article:38-ros2-lifecycle-nav2).

## Джерела
- [Launch tutorials](https://docs.ros.org/en/jazzy/Tutorials/Intermediate/Launch/Launch-Main.html)
- [Using substitutions](https://docs.ros.org/en/jazzy/Tutorials/Intermediate/Launch/Using-Substitutions.html)
