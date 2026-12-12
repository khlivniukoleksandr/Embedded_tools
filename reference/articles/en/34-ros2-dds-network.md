# ROS 2: DDS, domains and multiple machines
<!-- category: ROS 2; tags: ros2 dds rmw fastdds fast-dds cyclonedds zenoh ros_domain_id domain localhost discovery multicast firewall wi-fi network discovery server automatic_discovery_range; summary: How ROS 2 nodes find each other through DDS, what ROS_DOMAIN_ID and RMW are, how to connect a robot and a laptop, and what to do when nodes can't see each other. -->

## How it works
ROS 2 moves data over **DDS**, a publish/subscribe standard with no central server (ROS 1 had `roscore`). The **RMW** layer lets you swap the DDS implementation:
| RMW | Note |
|---|---|
| `rmw_fastrtps_cpp` | Fast DDS, the default in Humble and Jazzy |
| `rmw_cyclonedds_cpp` | Cyclone DDS, often more stable over Wi-Fi |
| `rmw_zenoh_cpp` | Zenoh (since Jazzy): goes through a router, good for poor networks |
```bash
export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp   # the same on every machine!
```
Nodes on different RMWs are compatible in theory; in practice, use the same one everywhere.

## Discovery
Every participant sends **multicast** announcements (UDP 7400+) and finds the others on the same network that way. As a result:
- machines must be on the same subnet, and multicast must not be blocked (router, guest Wi-Fi "client isolation", VPN);
- the firewall must allow UDP (`sudo ufw allow in proto udp from 192.168.1.0/24`);
- in large networks there are a lot of announcements; use a **Discovery Server** (Fast DDS) or Zenoh.

## ROS_DOMAIN_ID
A number from 0 to 101 (the safe range on Linux). Nodes in different domains don't see each other. Give each robot or student its own domain so the graphs don't mix.
```bash
export ROS_DOMAIN_ID=7
```

## This computer only
- Humble: `export ROS_LOCALHOST_ONLY=1`.
- Jazzy and newer: `export ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST` (also `SUBNET`, `OFF`). Use `ROS_STATIC_PEERS="192.168.1.20"` for explicit addresses when multicast doesn't work.

## Robot + laptop: a check
```bash
# the same on both machines: distribution, ROS_DOMAIN_ID, RMW_IMPLEMENTATION
ros2 run demo_nodes_cpp talker        # on the robot
ros2 run demo_nodes_cpp listener      # on the laptop
ros2 multicast receive                # on one machine
ros2 multicast send                   # on the other; it must arrive
```

## When they can't see each other
| Symptom | What to check |
|---|---|
| `node list` is empty on the other machine | domain, RMW, firewall, multicast (`ros2 multicast`) |
| Nodes are visible but no data flows | incompatible QoS; large messages over Wi-Fi (fragmentation) |
| Works for a few seconds, then disappears | Docker without `--net=host`, or several network interfaces (restrict DDS to one) |
| Slow discovery | very many nodes; use a Discovery Server |
| ROS 2 in Docker | `--net=host --ipc=host`, otherwise shared memory and multicast don't work |

The "Diagnostics" tab in the ROS 2 section checks the domain, RMW and localhost mode, and runs `ros2 doctor`.

See also: [QoS](article:33-ros2-qos), [Nodes and topics](article:31-ros2-basics).

## Sources
- [About different middleware vendors](https://docs.ros.org/en/jazzy/Concepts/Intermediate/About-Different-Middleware-Vendors.html)
- [The ROS_DOMAIN_ID](https://docs.ros.org/en/jazzy/Concepts/Intermediate/About-Domain-ID.html)
- [Improved dynamic discovery](https://docs.ros.org/en/jazzy/Tutorials/Advanced/Improved-Dynamic-Discovery.html)
