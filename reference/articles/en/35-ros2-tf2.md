# ROS 2: TF2 and coordinate frames
<!-- category: ROS 2; tags: ros2 tf tf2 transform frame map odom base_link base_footprint laser static_transform_publisher rep-105 view_frames tf2_echo urdf robot_state_publisher; summary: The robot's tree of coordinate frames, the map/odom/base_link frames from REP-105, static and dynamic transforms, tools and common TF errors. -->

**TF2** keeps a tree of coordinate frames and answers questions like "where was this lidar point in the map frame at time t?". Each transform goes parent → child and holds an offset (x, y, z) and a rotation (quaternion).

## Standard frames (REP-105)
```
map ──► odom ──► base_link ──► laser, camera_link, imu_link …
```
| Frame | Published by | Property |
|---|---|---|
| `map` | localization (AMCL, SLAM) | global, no drift, may jump |
| `odom` | wheel odometry / IMU (EKF) | smooth, but drifts |
| `base_link` | — | the robot's centre |
| `laser`, `camera_link` | robot_state_publisher / static | fixed to the body, so static |

Localization publishes **map→odom** (not map→base_link). That keeps the tree a tree, and keeps odom→base_link smooth.

## Static transforms
```bash
ros2 run tf2_ros static_transform_publisher --x 0.1 --z 0.2 --yaw 0 \
    --frame-id base_link --child-frame-id laser
```
For a real robot, describe the geometry in **URDF** and run `robot_state_publisher`. It publishes all static frames, and the moving ones from `/joint_states`.

## Tools
```bash
ros2 run tf2_ros tf2_echo map base_link       # the robot's current pose on the map
ros2 run tf2_tools view_frames                # frames.pdf: the whole tree with rates
ros2 topic echo /tf_static --qos-durability transient_local
```
In this app, the **TF** tab shows the tree with each frame's rate and age and warns about multiple roots. The **Map** tab shows the `base_link` pose in `map`.

## Code: where is the robot
```python
from tf2_ros import Buffer, TransformListener
self.buf = Buffer()
self.tl = TransformListener(self.buf, self)
t = self.buf.lookup_transform("map", "base_link", rclpy.time.Time())   # Time() = latest
```

## Common errors
| Message | Cause |
|---|---|
| `"map" passed to lookupTransform does not exist` | nobody publishes map→odom (localization not running) |
| `Lookup would require extrapolation into the future` | machine clocks not in sync (chrony/NTP), or delayed data |
| Two roots in the tree | a frame has two parents, or a second tree isn't connected (`odom` ↔ `base_footprint`) |
| Robot jumps in RViz | two nodes publish the same transform |
| Simulation: everything is "stale" | nodes without `use_sim_time:=true` |

See also: [Lifecycle and Nav2](article:38-ros2-lifecycle-nav2), [ros2_control](article:39-ros2-control).

## Sources
- [Tf2 tutorials](https://docs.ros.org/en/jazzy/Tutorials/Intermediate/Tf2/Tf2-Main.html)
- [REP 105: Coordinate Frames for Mobile Platforms](https://www.ros.org/reps/rep-0105.html)
