# micro-ROS: як це працює
<!-- category: ROS 2; tags: micro-ros microros xrce-dds xrce agent агент client rclc rcl mcu мікроконтролер esp32 stm32 rp2040 teensy freertos zephyr transport serial udp static memory; summary: Архітектура micro-ROS — клієнт на мікроконтролері, протокол DDS-XRCE і агент на комп'ютері, — обмеження, транспорти й чим micro-ROS відрізняється від звичайного ROS 2. -->

**micro-ROS** — це ROS 2 для мікроконтролерів: вузол на ESP32/STM32/RP2040 має ті самі теми, сервіси й параметри, що й вузол на комп'ютері, і для решти графа виглядає звичайним вузлом.

## Чому не просто ROS 2
Повний DDS потребує мегабайтів пам'яті, потоків і мережі з multicast. На МК з 200–500 КБ ОЗП цього немає. Тому micro-ROS використовує **DDS-XRCE** (eXtremely Resource Constrained Environments) — легкий протокол «клієнт ↔ агент».

## Архітектура
```
┌──────── мікроконтролер ────────┐        ┌────── комп'ютер / Raspberry Pi ──────┐
│ ваш код (rclc API)             │        │                                       │
│ rcl  + rmw_microxrcedds        │  UART  │  micro-ROS Agent  ◄──►  DDS  ◄──►  ROS 2 вузли
│ Micro XRCE-DDS Client          │◄─────►│  (Micro XRCE-DDS Agent)               │
│ FreeRTOS / Zephyr / bare metal │  UDP   │                                       │
└────────────────────────────────┘        └───────────────────────────────────────┘
```
- **Клієнт** на МК не знає про DDS. Він просить агента: «створи учасника, видавця теми `/temp` типу Float32», а потім шле компактні серіалізовані дані.
- **Агент** — звичайна програма на ПК. Від імені клієнта він створює справжні DDS-сутності, тому для інших вузлів ROS 2 теми плати нічим не відрізняються від локальних.
- Без запущеного агента плата **нічого не публікує**: це найчастіша причина «тема не з'являється».

## Що є на мікроконтролері
- API **rclc** (C) поверх `rcl`: вузли, видавці, підписники, сервіси, клієнти, таймери, параметри, executor.
- Повідомлення — ті самі типи ROS 2 (`std_msgs`, `sensor_msgs`, власні інтерфейси, вбудовані під час збирання бібліотеки).
- **Статична пам'ять**: кількість вузлів, видавців, підписників і розміри буферів задаються під час збирання (`colcon.meta`). Не вистачило — `rclc_publisher_init` повертає помилку.
- ОС: FreeRTOS (ESP-IDF, STM32Cube), Zephyr, NuttX, а для Arduino/PlatformIO — готові бібліотеки.

## Транспорти
| Транспорт | Коли | Агент |
|---|---|---|
| Serial (UART, USB-CDC) | плата на кабелі біля ПК/Raspberry | `serial --dev /dev/ttyUSB0 -b 115200` |
| UDP (Wi-Fi, Ethernet) | бездротові плати, ESP32 | `udp4 --port 8888` |
| TCP, CAN-FD, власний | рідше | залежить від порту |

## Best effort і reliable
Видавець micro-ROS буває **reliable** (підтвердження від агента, блокує, повільніше) або **best effort** (швидко, без гарантій). Для датчиків 50–100 Гц обирайте best effort; підписник на ПК тоді має бути теж best effort ([QoS](article:33-ros2-qos)).

## Обмеження, про які варто знати
- MTU транспорту за замовчуванням 512 байт: великі повідомлення (зображення, довгі масиви) — через reliable-потоки з фрагментацією або не на МК взагалі.
- Час: МК не знає реального часу, поки не синхронізується з агентом (`rmw_uros_sync_session`).
- Плата перезавантажилася — сесію треба відновити; агент зазвичай перепідключає її сам, але код має перевіряти зв'язок (`rmw_uros_ping_agent`).

Дивіться також: [micro-ROS на ESP32](article:41-micro-ros-esp32), [micro-ROS і ROS 2 разом](article:42-micro-ros-integration).

## Джерела
- [micro-ROS: Overview](https://micro.vulcanexus.org/docs/overview/features/)
- [micro-ROS: порівняння з ROS 2](https://micro.vulcanexus.org/docs/overview/ROS_2_feature_comparison/)
- [eProsima Micro XRCE-DDS](https://micro-xrce-dds.docs.eprosima.com/)
