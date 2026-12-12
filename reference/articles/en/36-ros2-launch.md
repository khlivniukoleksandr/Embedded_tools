# ROS 2: launch files, arguments and parameters
<!-- category: ROS 2; tags: ros2 launch launch.py xml yaml launchargument launchconfiguration node remap remapping parameters params.yaml namespace include use_sim_time; summary: Starting many nodes from one file — Python and XML launch files, arguments, YAML parameters, topic remapping and nested launch files. -->

A launch file starts a set of nodes with the right parameters, namespaces and remappings. Formats: Python (`*.launch.py`, the most flexible), XML and YAML.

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

## XML: the same, shorter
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

## Parameter file
```yaml
base:                     # node name; a double-star wildcard matches all nodes
  ros__parameters:
    port: /dev/ttyUSB0
    wheel_radius: 0.033
    publish_tf: true
```

## Running
```bash
ros2 launch my_robot bringup.launch.py port:=/dev/ttyACM0
ros2 launch my_robot bringup.launch.py --show-args      # list the arguments
ros2 launch ./local_test.launch.py                       # a file by path
```
- Files must be installed into `share/<package>/launch` (see [colcon](article:32-ros2-workspace)).
- `IncludeLaunchDescription` nests other launch files; this is how a robot "bringup" is assembled.
- `use_sim_time:=true` is for simulation and bag playback.
- Ctrl+C stops all nodes. Launch does not restart a crashed node unless `respawn=True` is set.

In the ROS 2 section → "Lifecycle & launch", the app finds the workspace's launch files and runs them locally or on the robot, with output in the window.

See also: [Lifecycle and Nav2](article:38-ros2-lifecycle-nav2).

## Sources
- [Launch tutorials](https://docs.ros.org/en/jazzy/Tutorials/Intermediate/Launch/Launch-Main.html)
- [Using substitutions](https://docs.ros.org/en/jazzy/Tutorials/Intermediate/Launch/Using-Substitutions.html)
