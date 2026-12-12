# ROS 2: QoS — чому підписник нічого не отримує
<!-- category: ROS 2; tags: ros2 qos reliability reliable best_effort durability transient_local volatile history depth deadline liveliness sensor_data incompatible qos; summary: Політики якості обслуговування ROS 2, які комбінації несумісні, профілі за замовчуванням і як діагностувати «тема є, а даних немає». -->

Кожен видавець і підписник має **QoS-профіль**. Якщо профілі несумісні, з'єднання мовчки не встановлюється: `ros2 topic list` тему показує, а `echo` нічого не друкує.

## Головні політики
| Політика | Значення | Сенс |
|---|---|---|
| **Reliability** | `RELIABLE` / `BEST_EFFORT` | повторна передача втрачених пакетів або «що дійшло, те дійшло» |
| **Durability** | `VOLATILE` / `TRANSIENT_LOCAL` | чи отримає новий підписник останні повідомлення, опубліковані до нього |
| **History + Depth** | `KEEP_LAST n` / `KEEP_ALL` | скільки повідомлень тримати в черзі |
| Deadline | період | очікуваний максимальний інтервал між повідомленнями |
| Liveliness, Lifespan | — | чи «живий» видавець; скільки повідомлення лишається актуальним |

## Сумісність (видавець → підписник)
| Видавець | Підписник | З'єднання |
|---|---|---|
| RELIABLE | RELIABLE або BEST_EFFORT | ✓ |
| BEST_EFFORT | BEST_EFFORT | ✓ |
| BEST_EFFORT | **RELIABLE** | ✗ |
| TRANSIENT_LOCAL | будь-який | ✓ |
| VOLATILE | **TRANSIENT_LOCAL** | ✗ |

Правило: підписник не може вимагати більше, ніж обіцяє видавець.

## Типові профілі
- **За замовчуванням**: RELIABLE, VOLATILE, KEEP_LAST 10.
- **Sensor data** (`qos_profile_sensor_data`): BEST_EFFORT, KEEP_LAST 5 — драйвери лідарів, камер, IMU. Тому `ros2 topic echo /scan` іноді треба запускати з `--qos-reliability best_effort`.
- **Карта** (`/map` від map_server, `/robot_description`): RELIABLE + TRANSIENT_LOCAL — повідомлення публікується один раз, і пізні підписники теж його отримують.
- **micro-ROS** «best effort»-видавці — те саме, що sensor data.

```python
from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy, qos_profile_sensor_data
self.create_subscription(LaserScan, "/scan", self.cb, qos_profile_sensor_data)
latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL, reliability=ReliabilityPolicy.RELIABLE)
```

## Діагностика
```bash
ros2 topic info /scan --verbose           # QoS кожного видавця й підписника
ros2 topic echo /scan --qos-reliability best_effort
ros2 topic echo /map --qos-durability transient_local --once
```
ROS 2 також друкує попередження `New publisher discovered on topic …, offering incompatible QoS`. У цій програмі вкладка «Теми й графіки» підбирає QoS підписки під видавця автоматично, а «Граф» → інформація про тему показує QoS кожного учасника.

## Поради
- Для керування (`/cmd_vel`) — RELIABLE з малою глибиною: краще втратити старе, ніж їхати за застарілою командою.
- Для великих повідомлень (зображення) у Wi-Fi BEST_EFFORT часто кращий: RELIABLE може «забити» канал повторами.
- Глибина 1 для стану, який має сенс лише останнім.

Дивіться також: [DDS і мережа](article:34-ros2-dds-network), [micro-ROS і ROS 2 разом](article:42-micro-ros-integration).

## Джерела
- [About Quality of Service settings](https://docs.ros.org/en/jazzy/Concepts/Intermediate/About-Quality-of-Service-Settings.html)
