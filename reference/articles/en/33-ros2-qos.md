# ROS 2: QoS — why the subscriber gets nothing
<!-- category: ROS 2; tags: ros2 qos reliability reliable best_effort durability transient_local volatile history depth deadline liveliness sensor_data incompatible qos; summary: ROS 2 quality-of-service policies, which combinations are incompatible, default profiles and how to diagnose "the topic exists but no data arrives". -->

Every publisher and subscriber has a **QoS profile**. If the profiles are incompatible, the connection silently isn't made: `ros2 topic list` shows the topic, but `echo` prints nothing.

## The main policies
| Policy | Values | Meaning |
|---|---|---|
| **Reliability** | `RELIABLE` / `BEST_EFFORT` | resend lost packets, or "whatever arrives, arrives" |
| **Durability** | `VOLATILE` / `TRANSIENT_LOCAL` | whether a late subscriber gets the last messages published before it joined |
| **History + Depth** | `KEEP_LAST n` / `KEEP_ALL` | how many messages to keep in the queue |
| Deadline | period | expected maximum interval between messages |
| Liveliness, Lifespan | — | whether the publisher is alive; how long a message stays valid |

## Compatibility (publisher → subscriber)
| Publisher | Subscriber | Connected |
|---|---|---|
| RELIABLE | RELIABLE or BEST_EFFORT | ✓ |
| BEST_EFFORT | BEST_EFFORT | ✓ |
| BEST_EFFORT | **RELIABLE** | ✗ |
| TRANSIENT_LOCAL | any | ✓ |
| VOLATILE | **TRANSIENT_LOCAL** | ✗ |

The rule: a subscriber cannot ask for more than the publisher offers.

## Typical profiles
- **Default**: RELIABLE, VOLATILE, KEEP_LAST 10.
- **Sensor data** (`qos_profile_sensor_data`): BEST_EFFORT, KEEP_LAST 5. Used by lidar, camera and IMU drivers. That is why `ros2 topic echo /scan` sometimes needs `--qos-reliability best_effort`.
- **Map** (`/map` from map_server, `/robot_description`): RELIABLE + TRANSIENT_LOCAL. The message is published once, and late subscribers still receive it.
- **micro-ROS** best-effort publishers behave like sensor data.

```python
from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy, qos_profile_sensor_data
self.create_subscription(LaserScan, "/scan", self.cb, qos_profile_sensor_data)
latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL, reliability=ReliabilityPolicy.RELIABLE)
```

## Diagnosing
```bash
ros2 topic info /scan --verbose           # QoS of every publisher and subscriber
ros2 topic echo /scan --qos-reliability best_effort
ros2 topic echo /map --qos-durability transient_local --once
```
ROS 2 also prints the warning `New publisher discovered on topic …, offering incompatible QoS`. In this app, the "Topics & plots" tab matches the subscription QoS to the publisher automatically, and "Graph" → topic info shows the QoS of every participant.

## Tips
- For control (`/cmd_vel`), use RELIABLE with a small depth: better to drop old commands than to drive on a stale one.
- For large messages (images) over Wi-Fi, BEST_EFFORT is often better, because RELIABLE can flood the link with retransmissions.
- Use depth 1 for state where only the latest value matters.

See also: [DDS and networking](article:34-ros2-dds-network), [micro-ROS and ROS 2 together](article:42-micro-ros-integration).

## Sources
- [About Quality of Service settings](https://docs.ros.org/en/jazzy/Concepts/Intermediate/About-Quality-of-Service-Settings.html)
