# ROS 2: DDS, домени й кілька комп'ютерів
<!-- category: ROS 2; tags: ros2 dds rmw fastdds fast-dds cyclonedds zenoh ros_domain_id domain localhost discovery multicast firewall wi-fi network мережа discovery server automatic_discovery_range; summary: Як вузли ROS 2 знаходять одне одного через DDS, що таке ROS_DOMAIN_ID і RMW, як з'єднати робота й ноутбук і що робити, коли вузли «не бачать» одне одного. -->

## Як це працює
ROS 2 передає дані через **DDS** — стандарт «видавець/підписник» без центрального сервера (у ROS 1 був `roscore`). Шар **RMW** дозволяє міняти реалізацію DDS:
| RMW | Примітка |
|---|---|
| `rmw_fastrtps_cpp` | Fast DDS, за замовчуванням у Humble і Jazzy |
| `rmw_cyclonedds_cpp` | Cyclone DDS — часто стабільніший у Wi-Fi |
| `rmw_zenoh_cpp` | Zenoh (з Jazzy) — через роутер, добре для поганих мереж |
```bash
export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp   # однаково на всіх машинах!
```
Вузли з різними RMW теоретично сумісні, на практиці — краще однаковий.

## Discovery
Кожен учасник шле **multicast**-оголошення (UDP 7400+) і так знаходить інших у тій самій мережі. Наслідки:
- машини мають бути в одній підмережі, multicast не має блокуватися (роутер, «ізоляція клієнтів» у гостьовому Wi-Fi, VPN);
- брандмауер має пропускати UDP (`sudo ufw allow in proto udp from 192.168.1.0/24`);
- у великих мережах оголошень дуже багато — тоді **Discovery Server** (Fast DDS) або Zenoh.

## ROS_DOMAIN_ID
Число 0–101 (безпечний діапазон для Linux): вузли з різними доменами одне одного не бачать. Дайте кожному роботу/студенту свій домен, щоб графи не змішувалися.
```bash
export ROS_DOMAIN_ID=7
```

## Лише цей комп'ютер
- Humble: `export ROS_LOCALHOST_ONLY=1`.
- Jazzy і новіші: `export ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST` (є ще `SUBNET`, `OFF`) і `ROS_STATIC_PEERS="192.168.1.20"` — явні адреси, коли multicast не працює.

## Робот + ноутбук: перевірка
```bash
# на обох машинах однакові: дистрибутив, ROS_DOMAIN_ID, RMW_IMPLEMENTATION
ros2 run demo_nodes_cpp talker        # на роботі
ros2 run demo_nodes_cpp listener      # на ноутбуці
ros2 multicast receive                # на одній машині
ros2 multicast send                   # на іншій — має дійти
```

## Коли «не бачать»
| Симптом | Що перевірити |
|---|---|
| `node list` порожній на іншій машині | домен, RMW, брандмауер, multicast (`ros2 multicast`) |
| Вузли видно, а дані не йдуть | QoS несумісні; великі повідомлення в Wi-Fi — фрагментація |
| Працює кілька секунд і зникає | Docker без `--net=host`, кілька мережевих інтерфейсів — обмежте DDS одним |
| Повільний discovery | дуже багато вузлів — Discovery Server |
| ROS 2 у Docker | `--net=host --ipc=host`, інакше shared memory і multicast не працюють |

Вкладка «Діагностика» в розділі ROS 2 перевіряє домен, RMW, localhost-режим і запускає `ros2 doctor`.

Дивіться також: [QoS](article:33-ros2-qos), [Вузли й теми](article:31-ros2-basics).

## Джерела
- [About different middleware vendors](https://docs.ros.org/en/jazzy/Concepts/Intermediate/About-Different-Middleware-Vendors.html)
- [The ROS_DOMAIN_ID](https://docs.ros.org/en/jazzy/Concepts/Intermediate/About-Domain-ID.html)
- [Improved dynamic discovery](https://docs.ros.org/en/jazzy/Tutorials/Advanced/Improved-Dynamic-Discovery.html)
