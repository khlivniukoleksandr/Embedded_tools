# micro-ROS і ROS 2 разом: як поєднати
<!-- category: ROS 2; tags: micro-ros microros agent агент ros2 integration інтеграція domain qos best_effort time sync час raspberry pi docker systemd launch reconnect bridge міст serial; summary: Як підключити плату з micro-ROS до звичайної системи ROS 2 — де запускати агента, домени й QoS, синхронізація часу, автозапуск, кілька плат і альтернативи micro-ROS. -->

Плата з micro-ROS стає частиною графа ROS 2 через **агента**. Далі все як зазвичай: її теми бачать RViz, Nav2, rosbag і ваші вузли.

## Типова схема робота
```
ESP32 / STM32 (micro-ROS)            Raspberry Pi / Jetson (ROS 2)                 Ноутбук (ROS 2)
 енкодери, IMU, мотори  ──UART──►  micro_ros_agent ─► /odom_raw, /imu, /cmd_vel  ◄─Wi-Fi DDS─►  RViz, rosbag
                                     Nav2, robot_localization, лідар
```
Агент запускайте на тій машині, до якої фізично підключена плата (UART/USB) або яка в одній мережі з нею (UDP).

## Що має збігатися
| Що | Де налаштовується |
|---|---|
| `ROS_DOMAIN_ID` | у середовищі **агента** (плата сама домен не вибирає; або `rcl_init_options_set_domain_id` у коді) |
| RMW на інших машинах | як завжди для ROS 2 ([DDS і мережа](article:34-ros2-dds-network)) |
| Дистрибутив | бібліотека на платі, агент і ROS 2 — однаковий (jazzy з jazzy) |
| QoS | best effort-видавець на платі ⇒ підписник `qos_profile_sensor_data` |
| Типи повідомлень | власні інтерфейси вбудовано і в прошивку, і в робочий простір ПК |

## Автозапуск агента разом з роботом
Через launch-файл:
```python
Node(package="micro_ros_agent", executable="micro_ros_agent",
     arguments=["serial", "--dev", "/dev/ttyACM0", "-b", "921600"], output="screen")
```
Стабільне ім'я порту — правило udev (`/dev/robot_base` замість `/dev/ttyACM0`, що змінюється):
```
SUBSYSTEM=="tty", ATTRS{idVendor}=="303a", ATTRS{idProduct}=="1001", SYMLINK+="robot_base"
```
Або systemd-сервіс з `Restart=always`, якщо агент має жити незалежно від launch.

## Час
У повідомленнях з `header.stamp` плата має ставити час ROS, а не `millis()`:
```c
rmw_uros_sync_session(1000);                         // раз після підключення і періодично
int64_t ns = rmw_uros_epoch_nanos();
msg.header.stamp.sec = ns / 1000000000;  msg.header.stamp.nanosec = ns % 1000000000;
```
Без цього TF і robot_localization відкидатимуть дані як «застарілі».

## Перетворення даних плати на «стандартні» теми
Плата публікує мінімум (наприклад, тики енкодерів у `Int32MultiArray`), а важку роботу робить вузол на ПК: одометрія, `nav_msgs/Odometry`, TF, фільтрація. Так прошивка лишається простою, а логіку легше змінювати без перепрошивки.

## Кілька плат
- Serial: по одному агенту на порт (різні `--dev`).
- UDP: один агент на порту 8888 обслуговує кілька плат; вузли мають різні імена або простори імен.

## Налагодження зв'язку
```bash
ros2 run micro_ros_agent micro_ros_agent serial --dev /dev/ttyUSB0 -v6    # кожен пакет у лозі
ros2 node list                                                             # чи з'явився вузол плати
ros2 topic info /imu --verbose                                             # QoS видавця плати
```
У цій програмі вкладка ROS 2 → «micro-ROS» запускає агента (ros2 run або Docker), показує стан сесії й нові вузли, що з'явилися від плати.

## Коли micro-ROS не потрібен
| Підхід | Плюси | Мінуси |
|---|---|---|
| micro-ROS | справжні теми/сервіси на МК, типи ROS | пам'ять, складніше збирання, потрібен агент |
| Власний протокол по UART + вузол-драйвер на ПК | будь-який МК, повний контроль | драйвер пишете самі |
| Текстовий вивід + **міст Serial ↔ ROS 2** цієї програми | нуль коду на ПК, швидкий прототип | без гарантій формату, для налагодження |
| ros2_control з апаратним інтерфейсом | стандарт для приводів | C++-плагін, більше коду |

Дивіться також: [Як працює micro-ROS](article:40-micro-ros), [micro-ROS на ESP32](article:41-micro-ros-esp32), [ros2_control](article:39-ros2-control).

## Джерела
- [micro-ROS Agent](https://github.com/micro-ROS/micro-ROS-Agent)
- [rmw_microxrcedds (синхронізація часу, ping агента)](https://github.com/micro-ROS/rmw_microxrcedds)
- [micro-ROS tutorials](https://micro.vulcanexus.org/docs/tutorials/)
