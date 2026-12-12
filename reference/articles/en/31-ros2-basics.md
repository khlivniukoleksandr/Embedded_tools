# ROS 2: nodes, topics, services, actions, parameters
<!-- category: ROS 2; tags: ros2 ros node topic publisher subscriber service action parameter ros2 cli rclpy rclcpp interface msg srv; summary: The core ROS 2 concepts — the node graph, topics, services, actions and parameters — and the ros2 commands for each of them. -->

ROS 2 is not an operating system but a set of libraries and tools. A robot program is split into **nodes** that exchange messages over a shared **graph**. Nodes can live in one process, on different computers or on a microcontroller (micro-ROS): to the graph they all look the same.

## Four ways to communicate
| Mechanism | Model | When |
|---|---|---|
| **Topic** | one publisher → any number of subscribers, no reply | data streams: lidar, odometry, camera, `/cmd_vel` |
| **Service** | request → one response | short operations: "reset odometry", "give me the map" |
| **Action** | goal → feedback → result, cancellable | long tasks: "drive to a point", "move the arm to a pose" |
| **Parameter** | node settings (key → value) | speeds, frame names, thresholds; can change at runtime |

Every message type is described in a `.msg`, `.srv` or `.action` file (for example `geometry_msgs/msg/Twist`). To see the fields: `ros2 interface show geometry_msgs/msg/Twist`.

## Commands you will use every day
```bash
source /opt/ros/jazzy/setup.bash          # in every new terminal
ros2 node list
ros2 node info /turtlesim
ros2 topic list -t                        # with types
ros2 topic echo /odom --once
ros2 topic hz /scan                       # actual rate
ros2 topic pub -r 10 /cmd_vel geometry_msgs/msg/Twist "{linear: {x: 0.2}}"
ros2 service call /reset std_srvs/srv/Empty
ros2 action send_goal /fibonacci action_tutorials_interfaces/action/Fibonacci "{order: 5}" --feedback
ros2 param list /turtlesim
ros2 param set /turtlesim background_r 200
ros2 doctor --report                      # quick environment check
```
The **ROS 2** section of this app has all of this too: graph, topic viewer and plots, publishing, services, actions and parameters, locally or on the robot over SSH.

## A minimal Python node
```python
import rclpy
from rclpy.node import Node
from std_msgs.msg import String

class Talker(Node):
    def __init__(self):
        super().__init__("talker")
        self.pub = self.create_publisher(String, "chatter", 10)   # 10 = queue depth (QoS)
        self.create_timer(0.5, self.tick)
        self.n = 0

    def tick(self):
        self.n += 1
        self.pub.publish(String(data=f"hello {self.n}"))

rclpy.init()
rclpy.spin(Talker())
```
A subscriber works the same way: `self.create_subscription(String, "chatter", self.cb, 10)`. Callbacks are run by the **executor** inside `spin()`, so don't block them with long operations.

## Names and namespaces
- A relative name `chatter` in a node with namespace `/robot1` becomes `/robot1/chatter`. This is how several identical robots are launched.
- A private name `~/status` becomes `/<node>/status`.
- Rename without changing code: `ros2 run pkg node --ros-args -r chatter:=/talk -r __ns:=/robot1`.

## Distributions
LTS releases come out every two years and are supported for 5 years: **Humble** (Ubuntu 22.04) and **Jazzy** (Ubuntu 24.04). Nodes from different distributions usually interoperate over the network only for simple types, so keep the same version on all machines.

See also: [Workspace and colcon](article:32-ros2-workspace), [QoS](article:33-ros2-qos), [DDS and networking](article:34-ros2-dds-network).

## Sources
- [ROS 2 Jazzy documentation: Concepts](https://docs.ros.org/en/jazzy/Concepts.html)
- [Tutorials: Beginner CLI tools](https://docs.ros.org/en/jazzy/Tutorials/Beginner-CLI-Tools.html)
