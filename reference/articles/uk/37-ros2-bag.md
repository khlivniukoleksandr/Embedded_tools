# ROS 2: rosbag2 — запис і відтворення
<!-- category: ROS 2; tags: ros2 bag rosbag rosbag2 record play mcap sqlite3 info qos override storage compression filter csv use_sim_time clock; summary: Запис тем у bag, формати mcap і sqlite3, відтворення з годинником, фільтрація, перетворення й аналіз записів. -->

**rosbag2** записує повідомлення тем у файл і відтворює їх, ніби робот працює зараз. Незамінний для налагодження алгоритмів без робота.

## Запис
```bash
ros2 bag record -o run1 /scan /odom /tf /tf_static     # вибрані теми
ros2 bag record -a -o all                              # усе (обережно з камерами)
ros2 bag record -o run2 -e "/camera/.*" -x ".*compressed.*"   # regex включення / виключення
ros2 bag record -o run3 --max-bag-duration 300 /scan   # ділити на файли по 5 хв
```
- Формат за замовчуванням з Iron/Jazzy — **MCAP** (швидкий, відкривається Foxglove); старий — `-s sqlite3`.
- Завжди пишіть `/tf_static` разом з `/tf`, інакше відтворене дерево TF буде неповним.

## Інформація й відтворення
```bash
ros2 bag info run1
ros2 bag play run1 --clock                 # публікувати /clock → вузли з use_sim_time
ros2 bag play run1 -r 0.5 -l               # вдвічі повільніше, по колу
ros2 bag play run1 --topics /scan          # лише одну тему
ros2 bag play run1 --start-offset 30       # з 30-ї секунди
```
Під час відтворення **зупиніть справжні драйвери**, інакше в темі будуть два джерела.

## QoS при відтворенні
Записані QoS відтворюються як є. Карта (`/map`) записується з TRANSIENT_LOCAL; якщо щось не з'єднується — файл перевизначення:
```yaml
/map:
  durability: transient_local
  reliability: reliable
  history: keep_last
  depth: 1
```
`ros2 bag play run1 --qos-profile-overrides-path qos.yaml`

## Аналіз без відтворення
- У цій програмі: ROS 2 → **«Перегляд bag»** — теми з частотами, графік будь-якого числового поля в часі, експорт теми в CSV.
- Python: `rosbag2_py.SequentialReader` + `rclpy.serialization.deserialize_message`.
- `ros2 bag convert` — злиття, розділення, зміна формату.

## Поради
- Перевірте вільне місце: камера 640×480 rgb8 при 30 Гц — ~27 МБ/с.
- Записуйте на SSD; на Raspberry Pi — на USB-SSD, а не SD-карту.
- Записуйте `/rosout` — логи вузлів теж знадобляться.

Дивіться також: [QoS](article:33-ros2-qos), [TF2](article:35-ros2-tf2).

## Джерела
- [Recording and playing back data](https://docs.ros.org/en/jazzy/Tutorials/Beginner-CLI-Tools/Recording-And-Playing-Back-Data/Recording-And-Playing-Back-Data.html)
- [rosbag2 на GitHub](https://github.com/ros2/rosbag2)
