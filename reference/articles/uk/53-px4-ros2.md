# PX4 і ArduPilot з ROS 2 (uXRCE-DDS)
<!-- category: Дрони; tags: px4 ros2 ros 2 uxrce-dds xrce microxrceagent агент px4_msgs fmu offboard trajectory_setpoint vehicle_command vehicle_status qos best effort ardupilot ap_dds dds_enable ardupilot_msgs companion computer бортовий комп'ютер; summary: Як польотник PX4 або ArduPilot стає частиною графа ROS 2 через клієнт XRCE-DDS і агента, які теми з'являються, як налаштувати SITL і залізо, QoS і як керувати дроном у режимі Offboard. -->

Обидва автопілоти мають вбудований клієнт **XRCE-DDS** — того ж типу, що й micro-ROS ([micro-ROS](article:40-micro-ros)). На комп'ютері (або бортовому Raspberry Pi / Jetson) працює **агент**, а внутрішні повідомлення польотника стають темами ROS 2.

```
┌──── польотник ────┐  UART / UDP  ┌──── бортовий комп'ютер ─────┐
│ uORB / AP_DDS     │◄────────────►│ MicroXRCEAgent ◄─► ROS 2    │
│ клієнт XRCE-DDS   │              │ ваші вузли (offboard, SLAM) │
└───────────────────┘              └─────────────────────────────┘
```

## PX4
- Клієнт `uxrce_dds_client` вбудований у PX4 v1.14+. Теми: `/fmu/out/...` (вихід: стан, положення, одометрія, батарея) і `/fmu/in/...` (вхід: команди, уставки).
- Набір тем задано у файлі `dds_topics.yaml` прошивки.
- Типи повідомлень — пакет **px4_msgs** у вашому workspace. Його гілка має відповідати версії PX4, інакше дані не розберуться. У нових версіях до імен деяких тем додається суфікс версії повідомлення (`/fmu/out/vehicle_status_v1`).

### SITL
```bash
make px4_sitl gz_x500            # клієнт сам підключиться до агента на localhost:8888 (UDP)
MicroXRCEAgent udp4 -p 8888      # або: ros2 run micro_ros_agent micro_ros_agent udp4 --port 8888
ros2 topic list | grep fmu
```

### Залізо
| Параметр | Значення |
|---|---|
| `UXRCE_DDS_CFG` | порт: TELEM2 або Ethernet |
| `SER_TL2_BAUD` | 921600 (UART) |
| `UXRCE_DDS_AG_IP`, `UXRCE_DDS_PRT` | IP і порт агента (Ethernet) |
| `UXRCE_DDS_DOM_ID` | ROS_DOMAIN_ID |

### QoS
Теми `/fmu/out` публікуються як **best effort**. Підписник із reliable QoS нічого не отримає:
```bash
ros2 topic echo /fmu/out/vehicle_status --qos-reliability best_effort
```
У коді — `rclcpp::SensorDataQoS()` ([QoS](article:33-ros2-qos)).

### Offboard
Керування з ROS 2-вузла:
1. Публікувати `OffboardControlMode` **безперервно, ≥ 2 Гц** (інакше вихід з Offboard — failsafe).
2. Публікувати уставку — `TrajectorySetpoint` (позиція / швидкість).
3. Командою `VehicleCommand` перевести в режим Offboard (`VEHICLE_CMD_DO_SET_MODE`, 1, 6) і озброїти (`VEHICLE_CMD_COMPONENT_ARM_DISARM`).
4. Координати PX4 — **NED** (x — північ, y — схід, z — вниз), а в ROS — ENU: при перетворенні міняйте осі й знак z.

## ArduPilot (AP_DDS)
- ArduPilot 4.5+ з `DDS_ENABLE = 1`. Теми з префіксом `/ap/`: `/ap/navsat`, `/ap/battery`, `/ap/geopose/filtered`, `/ap/pose/filtered`, `/ap/tf_static`, `/ap/clock`; сервіси `/ap/arm_motors`, `/ap/mode_switch`.
- SITL: `sim_vehicle.py -v ArduCopter --enable-dds` — клієнт іде на UDP 2019.
- Залізо: `SERIALn_PROTOCOL = 45`, `SERIALn_BAUD = 115` і агент `serial --dev ... -b 115200`.
- Типи — пакет `ardupilot_msgs` (ROS 2 workspace з `ardupilot_ros`).

## У цій програмі
- **ROS 2 → micro-ROS**: профіль «PX4 → ROS 2» або «ArduPilot → ROS 2» підставляє транспорт і порт, показує параметри, а після підключення — список тем `/fmu/` чи `/ap/`.
- Запуск агента: `ros2 run micro_ros_agent`, Docker або окремий **MicroXRCEAgent** (snap `micro-xrce-dds-agent`).
- **Дрони → SITL і ROS 2**: запуск SITL і перехід до агента однією кнопкою.

> [!TIP] MAVLink і DDS одночасно
> XRCE-DDS не замінює MAVLink: QGroundControl / цю програму по MAVLink можна тримати паралельно для контролю стану й безпеки, а ROS 2 — для обчислень і керування.

## Джерела
- [PX4: ROS 2 User Guide](https://docs.px4.io/main/en/ros2/user_guide.html)
- [PX4: uXRCE-DDS](https://docs.px4.io/main/en/middleware/uxrce_dds.html)
- [PX4: ROS 2 Offboard Control Example](https://docs.px4.io/main/en/ros2/offboard_control.html)
- [ArduPilot: ROS 2](https://ardupilot.org/dev/docs/ros2.html)
- [eProsima Micro XRCE-DDS Agent](https://github.com/eProsima/Micro-XRCE-DDS-Agent)
