# ROS 2: workspace, packages and colcon
<!-- category: ROS 2; tags: ros2 colcon workspace package ament cmake python setup.bash overlay underlay rosdep package.xml build install symlink; summary: How a ROS 2 workspace is laid out, creating Python and C++ packages, building with colcon, overlays and dependencies via rosdep. -->

## Layout
```
~/ros2_ws/
  src/          ← your packages (git repositories)
  build/        ← intermediate build files
  install/      ← the result; you run from here
  log/          ← colcon logs
```
The **underlay** is the base ROS install (`/opt/ros/jazzy`); the **overlay** is your workspace on top of it. A package in the overlay shadows one with the same name in the underlay.

## A new package
```bash
cd ~/ros2_ws/src
ros2 pkg create --build-type ament_python my_robot --dependencies rclpy std_msgs
ros2 pkg create --build-type ament_cmake my_driver --dependencies rclcpp sensor_msgs
```
- `package.xml` holds the name, version and dependencies (`<depend>`, `<exec_depend>`).
- Python: entry points in `setup.py` → `entry_points={"console_scripts": ["talker = my_robot.talker:main"]}`.
- C++: `add_executable`, `ament_target_dependencies` and `install(TARGETS …)` in `CMakeLists.txt`.
- Launch and config files must be **installed** (`data_files` in setup.py or `install(DIRECTORY launch config …)`), otherwise `ros2 launch` won't find them.

## Building
```bash
cd ~/ros2_ws
rosdep install --from-paths src --ignore-src -y     # system dependencies from package.xml
colcon build --symlink-install                       # Python and configs as symlinks, no rebuild needed
colcon build --packages-select my_robot              # just one package
colcon build --packages-up-to my_robot               # the package and everything it depends on
source install/setup.bash
ros2 run my_robot talker
```
- With `--symlink-install`, edits to Python files take effect at once. New files and changes to `setup.py` still need `colcon build`.
- `colcon test && colcon test-result --verbose` runs package tests.
- Build and source in **different** terminals. Building in a terminal where the same overlay is already sourced causes odd errors.

## Common problems
| Symptom | Cause |
|---|---|
| `Package 'x' not found` | `source install/setup.bash` not run, or the package failed to build |
| `No executable found` | no entry point in setup.py / `install(TARGETS)` |
| C++ changes have no effect | not rebuilt; for Python, no `--symlink-install` |
| Old code after a rename | delete this package's `build/` and `install/` |
| Version conflict | two workspaces on the path with the same package; check `echo $AMENT_PREFIX_PATH` |

In this app's ROS 2 section, the "workspace" field does the same as `source ~/ros2_ws/install/setup.bash`. The "Lifecycle & launch" tab finds launch files under `src/`.

See also: [Nodes and topics](article:31-ros2-basics), [Launch files](article:36-ros2-launch).

## Sources
- [Creating a workspace](https://docs.ros.org/en/jazzy/Tutorials/Beginner-Client-Libraries/Creating-A-Workspace/Creating-A-Workspace.html)
- [Using colcon to build packages](https://docs.ros.org/en/jazzy/Tutorials/Beginner-Client-Libraries/Colcon-Tutorial.html)
