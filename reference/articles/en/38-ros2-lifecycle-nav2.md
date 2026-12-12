# ROS 2: managed (lifecycle) nodes and Nav2
<!-- category: ROS 2; tags: ros2 lifecycle managed node configure activate deactivate nav2 navigation amcl map_server slam_toolbox planner controller bt_navigator costmap goal_pose initialpose; summary: The states of ROS 2 managed nodes and the transitions between them, how Nav2 uses lifecycle, the parts of Nav2 and how to give the robot a goal. -->

## Managed nodes
A regular node starts working at once. A **managed** (lifecycle) node goes through states, and an external manager decides when to turn it on:
```
unconfigured ──configure──► inactive ──activate──► active
      ▲                         │  ◄──deactivate──    │
      └────────cleanup──────────┘                     │
                   any ──shutdown──► finalized
```
- **configure**: read parameters, open the port, allocate memory;
- **activate**: start publishing and processing;
- **deactivate**: pause without losing the configuration.

Why: to bring the system up in a predictable order (map first, then localization, then the planner) and to restart parts safely.
```bash
ros2 lifecycle nodes
ros2 lifecycle get /map_server
ros2 lifecycle set /map_server configure
ros2 lifecycle set /map_server activate
```
In this app: ROS 2 → **"Lifecycle & launch"** lists all managed nodes with their states and buttons for the available transitions.

## What Nav2 is made of
| Node | Role |
|---|---|
| `map_server` | serves the saved map as `/map` |
| `amcl` | localizes on the map from the lidar → map→odom |
| `slam_toolbox` | builds the map and localizes at the same time (instead of map_server + amcl) |
| `planner_server` | global path `/plan` |
| `controller_server` | local motion along the path → `/cmd_vel` |
| `behavior_server` | recoveries: spin, back up, wait |
| `bt_navigator` | the behaviour tree that drives everything; action `navigate_to_pose` |
| `lifecycle_manager` | brings all nodes to active in the right order |

Requirements: TF `map→odom→base_link`, `/scan` (or another sensor), `/odom`, and a base that listens to `/cmd_vel`.

## Giving a goal
- RViz: "2D Pose Estimate" (`/initialpose`) for where the robot is now, then "Nav2 Goal" (`/goal_pose`).
- This app: ROS 2 → **"Map"** → "📍 Initial pose" and "🎯 Nav2 goal". Click, then drag to set the heading.
- Action with feedback: `ros2 action send_goal /navigate_to_pose nav2_msgs/action/NavigateToPose "{pose: {header: {frame_id: map}, pose: {position: {x: 1.0}}}}" --feedback`.

## When it doesn't move
| Symptom | Check |
|---|---|
| Nav2 nodes stay inactive | lifecycle_manager is waiting for TF or the map; read its log |
| "Robot is out of the map" | no initial pose set for AMCL |
| There is a plan but no motion | who listens to `/cmd_vel`; is the robot stuck in the costmap (robot radius, inflation) |
| Spins in place | wrong lidar orientation in TF, or odometry with the wrong sign |

See also: [TF2](article:35-ros2-tf2), [ros2_control](article:39-ros2-control).

## Sources
- [Managed nodes (design)](https://design.ros2.org/articles/node_lifecycle.html)
- [Nav2 documentation](https://docs.nav2.org/)
