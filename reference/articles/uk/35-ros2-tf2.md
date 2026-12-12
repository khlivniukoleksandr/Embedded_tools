# ROS 2: TF2 і системи координат
<!-- category: ROS 2; tags: ros2 tf tf2 transform frame кадр map odom base_link base_footprint laser static_transform_publisher rep-105 view_frames tf2_echo urdf robot_state_publisher; summary: Дерево систем координат робота, кадри map/odom/base_link за REP-105, статичні й динамічні перетворення, інструменти й типові помилки TF. -->

**TF2** зберігає дерево систем координат (кадрів) і відповідає на питання «де точка з кадру лідара в кадрі карти в момент t?». Кожне перетворення — батько → дитина, зсув (x, y, z) і поворот (кватерніон).

## Стандартні кадри (REP-105)
```
map ──► odom ──► base_link ──► laser, camera_link, imu_link …
```
| Кадр | Хто публікує | Властивість |
|---|---|---|
| `map` | локалізація (AMCL, SLAM) | глобальний, без дрейфу, може «стрибати» |
| `odom` | одометрія коліс / IMU (EKF) | плавний, але дрейфує |
| `base_link` | — | центр робота |
| `laser`, `camera_link` | robot_state_publisher / static | закріплені на корпусі — статичні |

Локалізація публікує **map→odom** (а не map→base_link): так дерево лишається деревом, а odom→base_link — плавним.

## Статичні перетворення
```bash
ros2 run tf2_ros static_transform_publisher --x 0.1 --z 0.2 --yaw 0 \
    --frame-id base_link --child-frame-id laser
```
Для реального робота краще описати геометрію в **URDF** і запустити `robot_state_publisher` — він сам опублікує всі статичні й рухомі (за `/joint_states`) кадри.

## Інструменти
```bash
ros2 run tf2_ros tf2_echo map base_link       # поточна поза робота на карті
ros2 run tf2_tools view_frames                # frames.pdf — усе дерево з частотами
ros2 topic echo /tf_static --qos-durability transient_local
```
У цій програмі вкладка **TF** показує дерево з частотою й «віком» кожного кадру і попереджає про кілька коренів, а **Карта** — позу `base_link` у `map`.

## Код: де робот
```python
from tf2_ros import Buffer, TransformListener
self.buf = Buffer()
self.tl = TransformListener(self.buf, self)
t = self.buf.lookup_transform("map", "base_link", rclpy.time.Time())   # Time() — найсвіжіше
```

## Типові помилки
| Повідомлення | Причина |
|---|---|
| `"map" passed to lookupTransform does not exist` | ніхто не публікує map→odom (не запущено локалізацію) |
| `Lookup would require extrapolation into the future` | годинники машин не синхронізовані (chrony/NTP) або дані з затримкою |
| Два корені в дереві | у кадру два батьки або друге дерево не з'єднано (`odom` ↔ `base_footprint`) |
| Робот «стрибає» в RViz | дві ноди публікують одне й те саме перетворення |
| Симуляція: усе «застаріле» | вузли без `use_sim_time:=true` |

Дивіться також: [Lifecycle і Nav2](article:38-ros2-lifecycle-nav2), [ros2_control](article:39-ros2-control).

## Джерела
- [Tf2 tutorials](https://docs.ros.org/en/jazzy/Tutorials/Intermediate/Tf2/Tf2-Main.html)
- [REP 105: Coordinate Frames for Mobile Platforms](https://www.ros.org/reps/rep-0105.html)
