# micro-ROS: how it works
<!-- category: ROS 2; tags: micro-ros microros xrce-dds xrce agent client rclc rcl mcu microcontroller esp32 stm32 rp2040 teensy freertos zephyr transport serial udp static memory; summary: The micro-ROS architecture — a client on the microcontroller, the DDS-XRCE protocol and an agent on the computer — its limits, transports and how micro-ROS differs from regular ROS 2. -->

**micro-ROS** is ROS 2 for microcontrollers. A node on an ESP32/STM32/RP2040 has the same topics, services and parameters as a node on a computer, and to the rest of the graph it looks like an ordinary node.

## Why not just ROS 2
Full DDS needs megabytes of memory, threads and a network with multicast. A microcontroller with 200–500 KB of RAM has none of that. So micro-ROS uses **DDS-XRCE** (eXtremely Resource Constrained Environments), a lightweight client ↔ agent protocol.

## Architecture
```
┌──────── microcontroller ───────┐        ┌────── computer / Raspberry Pi ───────┐
│ your code (rclc API)           │        │                                       │
│ rcl  + rmw_microxrcedds        │  UART  │  micro-ROS Agent  ◄──►  DDS  ◄──►  ROS 2 nodes
│ Micro XRCE-DDS Client          │◄─────►│  (Micro XRCE-DDS Agent)               │
│ FreeRTOS / Zephyr / bare metal │  UDP   │                                       │
└────────────────────────────────┘        └───────────────────────────────────────┘
```
- The **client** on the MCU knows nothing about DDS. It asks the agent: "create a participant and a publisher for topic `/temp` of type Float32", then sends compact serialized data.
- The **agent** is an ordinary program on the PC. It creates the real DDS entities on the client's behalf, so to other ROS 2 nodes the board's topics are no different from local ones.
- Without a running agent the board **publishes nothing**. This is the most common reason a topic never appears.

## What runs on the microcontroller
- The **rclc** API (C) on top of `rcl`: nodes, publishers, subscribers, services, clients, timers, parameters, executor.
- Messages use the same ROS 2 types (`std_msgs`, `sensor_msgs`, custom interfaces built into the library).
- **Static memory**: the number of nodes, publishers and subscribers and the buffer sizes are fixed at build time (`colcon.meta`). If you run out, `rclc_publisher_init` returns an error.
- OS: FreeRTOS (ESP-IDF, STM32Cube), Zephyr or NuttX. Arduino/PlatformIO have ready-made libraries.

## Transports
| Transport | When | Agent |
|---|---|---|
| Serial (UART, USB-CDC) | board on a cable next to a PC / Raspberry Pi | `serial --dev /dev/ttyUSB0 -b 115200` |
| UDP (Wi-Fi, Ethernet) | wireless boards, ESP32 | `udp4 --port 8888` |
| TCP, CAN-FD, custom | less common | depends on the port |

## Best effort and reliable
A micro-ROS publisher is either **reliable** (acknowledged by the agent; blocking and slower) or **best effort** (fast, no guarantees). For 50–100 Hz sensors use best effort; the subscriber on the PC must then be best effort too ([QoS](article:33-ros2-qos)).

## Limits to know about
- The default transport MTU is 512 bytes. Large messages (images, long arrays) need reliable streams with fragmentation, or don't belong on the MCU at all.
- Time: the MCU doesn't know the real time until it syncs with the agent (`rmw_uros_sync_session`).
- If the board reboots, the session has to be re-established. The agent usually reconnects it on its own, but your code should check the link (`rmw_uros_ping_agent`).

See also: [micro-ROS on ESP32](article:41-micro-ros-esp32), [micro-ROS and ROS 2 together](article:42-micro-ros-integration).

## Sources
- [micro-ROS: Overview](https://micro.vulcanexus.org/docs/overview/features/)
- [micro-ROS: comparison with ROS 2](https://micro.vulcanexus.org/docs/overview/ROS_2_feature_comparison/)
- [eProsima Micro XRCE-DDS](https://micro-xrce-dds.docs.eprosima.com/)
