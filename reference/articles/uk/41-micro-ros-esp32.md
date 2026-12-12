# micro-ROS на ESP32: перший вузол
<!-- category: ROS 2; tags: micro-ros microros esp32 platformio arduino micro_ros_platformio micro_ros_arduino esp-idf rclc publisher subscriber executor timer wifi udp serial set_microros_transports; summary: Покроково — micro-ROS на ESP32 через PlatformIO (Arduino) і ESP-IDF, вузол з видавцем і підписником, Serial і Wi-Fi транспорт, типові помилки збирання. -->

## Варіант 1: PlatformIO (найпростіший)
`platformio.ini`:
```ini
[env:esp32dev]
platform = espressif32
board = esp32dev
framework = arduino
monitor_speed = 115200
board_microros_distro = jazzy
board_microros_transport = serial          ; або wifi
lib_deps = https://github.com/micro-ROS/micro_ros_platformio
```
Під час першого збирання бібліотека micro-ROS збирається з вихідних кодів (кілька хвилин; потрібні `git`, `cmake`, Python з `venv`).

## Код вузла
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
  CHECK(rclc_executor_init(&exec, &support.context, 2, &alloc));   // 2 = таймер + підписка
  CHECK(rclc_executor_add_timer(&exec, &timer));
  CHECK(rclc_executor_add_subscription(&exec, &sub, &in, &on_led, ON_NEW_DATA));
}

void loop() { rclc_executor_spin_some(&exec, RCL_MS_TO_NS(10)); }
```
Важливо: при Serial-транспорті **UART зайнятий протоколом** — `Serial.println()` для налагодження ламає зв'язок. Друкуйте в інший UART (`Serial2`) або використовуйте Wi-Fi транспорт.

## Запуск
1. Прошити плату (`pio run -t upload`) і **закрити** Serial-монітор — порт має бути вільним.
2. Агент на ПК (у цій програмі: ROS 2 → «micro-ROS» → «Запустити агента»):
   ```bash
   ros2 run micro_ros_agent micro_ros_agent serial --dev /dev/ttyUSB0 -b 115200
   # або без встановлення:
   docker run -it --rm -v /dev:/dev --privileged --net=host microros/micro-ros-agent:jazzy serial --dev /dev/ttyUSB0
   ```
3. Натиснути RESET на платі — в агенті має з'явитися `session established`.
4. Перевірити:
   ```bash
   ros2 node list                      # /esp32_node
   ros2 topic echo /counter --qos-reliability best_effort
   ros2 topic pub --once /led std_msgs/msg/Int32 "{data: 1}"
   ```

## Варіант 2: ESP-IDF
Компонент `micro_ros_espidf_component` клонують у `components/`, транспорт і Wi-Fi налаштовують у `idf.py menuconfig` → micro-ROS Settings. Підходить, коли потрібні FreeRTOS-задачі, кілька ядер і повний контроль над Wi-Fi.

## Часті проблеми
| Симптом | Причина |
|---|---|
| Плата блимає в CHECK одразу після старту | агент не запущений або порт зайнятий монітором |
| `session established`, але тем немає | різний `ROS_DOMAIN_ID` агента й ПК; підписник reliable на best effort-видавця |
| Помилка при створенні 5-го видавця | ліміти статичної пам'яті — змінити `colcon.meta` / `board_microros_user_meta` |
| Wi-Fi: немає з'єднання | IP агента, брандмауер UDP 8888, ESP32 і ПК в одній мережі |
| Після перезапуску агента плата «мовчить» | додайте перевірку `rmw_uros_ping_agent` і перепідключення в коді |

Дивіться також: [Як працює micro-ROS](article:40-micro-ros), [ESP32](article:05-esp32).

## Джерела
- [micro_ros_platformio](https://github.com/micro-ROS/micro_ros_platformio)
- [micro-ROS tutorials: First application](https://micro.vulcanexus.org/docs/tutorials/core/first_application_rtos/freertos/)
- [micro_ros_espidf_component](https://github.com/micro-ROS/micro_ros_espidf_component)
