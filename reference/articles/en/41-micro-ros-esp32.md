# micro-ROS on ESP32: the first node
<!-- category: ROS 2; tags: micro-ros microros esp32 platformio arduino micro_ros_platformio micro_ros_arduino esp-idf rclc publisher subscriber executor timer wifi udp serial set_microros_transports; summary: Step by step — micro-ROS on ESP32 with PlatformIO (Arduino) and ESP-IDF, a node with a publisher and a subscriber, serial and Wi-Fi transport, common build errors. -->

## Option 1: PlatformIO (the simplest)
`platformio.ini`:
```ini
[env:esp32dev]
platform = espressif32
board = esp32dev
framework = arduino
monitor_speed = 115200
board_microros_distro = jazzy
board_microros_transport = serial          ; or wifi
lib_deps = https://github.com/micro-ROS/micro_ros_platformio
```
On the first build, the micro-ROS library is compiled from source. It takes a few minutes and needs `git`, `cmake` and Python with `venv`.

## Node code
```cpp
#include <Arduino.h>
#include <micro_ros_platformio.h>
#include <rcl/rcl.h>
#include <rclc/rclc.h>
#include <rclc/executor.h>
#include <std_msgs/msg/int32.h>

rcl_publisher_t pub;  rcl_subscription_t sub;  rcl_timer_t timer;
std_msgs__msg__Int32 out, in;
rclc_executor_t exec;  rclc_support_t support;  rcl_allocator_t alloc;  rcl_node_t node;

#define CHECK(fn) { if ((fn) != RCL_RET_OK) { while (1) { digitalWrite(2, !digitalRead(2)); delay(100); } } }

void on_timer(rcl_timer_t *, int64_t) { out.data++; rcl_publish(&pub, &out, NULL); }
void on_led(const void *m) { digitalWrite(2, ((const std_msgs__msg__Int32 *)m)->data ? HIGH : LOW); }

void setup() {
  pinMode(2, OUTPUT);
  Serial.begin(115200);
  set_microros_serial_transports(Serial);            // Wi-Fi: set_microros_wifi_transports("ssid","pass","192.168.1.10",8888)
  delay(2000);
  alloc = rcl_get_default_allocator();
  CHECK(rclc_support_init(&support, 0, NULL, &alloc));
  CHECK(rclc_node_init_default(&node, "esp32_node", "", &support));
  CHECK(rclc_publisher_init_best_effort(&pub, &node, ROSIDL_GET_MSG_TYPE_SUPPORT(std_msgs, msg, Int32), "counter"));
  CHECK(rclc_subscription_init_default(&sub, &node, ROSIDL_GET_MSG_TYPE_SUPPORT(std_msgs, msg, Int32), "led"));
  CHECK(rclc_timer_init_default(&timer, &support, RCL_MS_TO_NS(100), on_timer));
  CHECK(rclc_executor_init(&exec, &support.context, 2, &alloc));   // 2 = timer + subscription
  CHECK(rclc_executor_add_timer(&exec, &timer));
  CHECK(rclc_executor_add_subscription(&exec, &sub, &in, &on_led, ON_NEW_DATA));
}

void loop() { rclc_executor_spin_some(&exec, RCL_MS_TO_NS(10)); }
```
Important: with the serial transport, the **UART is taken by the protocol**. Debug output with `Serial.println()` breaks the link. Print to another UART (`Serial2`) or use the Wi-Fi transport.

## Running
1. Flash the board (`pio run -t upload`) and **close** the serial monitor: the port must be free.
2. Start the agent on the PC (in this app: ROS 2 → "micro-ROS" → "Start agent"):
   ```bash
   ros2 run micro_ros_agent micro_ros_agent serial --dev /dev/ttyUSB0 -b 115200
   # or without installing:
   docker run -it --rm -v /dev:/dev --privileged --net=host microros/micro-ros-agent:jazzy serial --dev /dev/ttyUSB0
   ```
3. Press RESET on the board. The agent should print `session established`.
4. Check:
   ```bash
   ros2 node list                      # /esp32_node
   ros2 topic echo /counter --qos-reliability best_effort
   ros2 topic pub --once /led std_msgs/msg/Int32 "{data: 1}"
   ```

## Option 2: ESP-IDF
Clone the `micro_ros_espidf_component` component into `components/`, and set up the transport and Wi-Fi in `idf.py menuconfig` → micro-ROS Settings. Choose this when you need FreeRTOS tasks, both cores and full control over Wi-Fi.

## Common problems
| Symptom | Cause |
|---|---|
| The board blinks in CHECK right after boot | the agent isn't running, or the port is held by a monitor |
| `session established`, but no topics | the agent and the PC use different `ROS_DOMAIN_ID`s; a reliable subscriber on a best-effort publisher |
| Error creating the 5th publisher | static memory limits; change `colcon.meta` / `board_microros_user_meta` |
| Wi-Fi: no connection | the agent's IP, UDP 8888 in the firewall, ESP32 and PC on the same network |
| The board goes silent after the agent restarts | add an `rmw_uros_ping_agent` check and a reconnect in your code |

See also: [How micro-ROS works](article:40-micro-ros), [ESP32](article:05-esp32).

## Sources
- [micro_ros_platformio](https://github.com/micro-ROS/micro_ros_platformio)
- [micro-ROS tutorials: First application](https://micro.vulcanexus.org/docs/tutorials/core/first_application_rtos/freertos/)
- [micro_ros_espidf_component](https://github.com/micro-ROS/micro_ros_espidf_component)
