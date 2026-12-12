# Дрони: ArduPilot, PX4, Betaflight, INAV
<!-- category: Дрони; tags: дрон drone квадрокоптер ardupilot px4 betaflight inav fpv автопілот польотник flight controller fc mavlink msp crsf qgroundcontrol mission planner прошивка вибір; summary: Чим відрізняються чотири найпоширеніші прошивки польотників, для яких апаратів кожна, як вони спілкуються з комп'ютером і що з цим робити в розділі «Дрони». -->

Польотний контролер (FC) — плата з мікроконтролером (STM32 F4/F7/H7), IMU, барометром і виходами на ESC. Що вміє дрон, визначає **прошивка**. Чотири найпоширеніші:

| | ArduPilot | PX4 | Betaflight | INAV |
|---|---|---|---|---|
| Для чого | автономні місії, коптери, літаки, VTOL, ровери, човни | автономія, дослідження, ROS 2, VTOL | FPV-фрістайл і гонки | FPV з GPS: утримання позиції, повернення, місії |
| Протокол з ПК | MAVLink | MAVLink (+ uXRCE-DDS для ROS 2) | MSP + текстовий CLI | MSP + CLI (MAVLink лише телеметрія) |
| Наземна станція | Mission Planner, QGroundControl, MAVProxy | QGroundControl | Betaflight Configurator | INAV Configurator |
| Логи | DataFlash `.bin` на SD | ULog `.ulg` на SD | Blackbox `.bbl` (flash/SD) | Blackbox `.bbl` |
| Ліцензія | GPLv3 | BSD-3 | GPLv3 | GPLv3 |

## ArduPilot
Найбільш «повна» прошивка: понад 20 режимів польоту, місії з десятками команд, геозони, рятувальні сценарії (failsafe) на кожен випадок, підтримка сотень датчиків, DroneCAN, Lua-скрипти на борту. Налаштовується **параметрами** (близько 1000–1500 штук): `ATC_RAT_RLL_P`, `BATT_CAPACITY`, `FS_THR_ENABLE`… Конфігурацію зберігає сам FC; файл параметрів — це повна резервна копія.

## PX4
Модульна архітектура на NuttX: модулі обмінюються повідомленнями uORB (`vehicle_attitude`, `battery_status`…). Саме ці теми через **uXRCE-DDS** виходять у ROS 2 як `/fmu/out/...` — тому PX4 найчастіше обирають для досліджень і керування з комп'ютера ([PX4 і ROS 2](article:53-px4-ros2)). Режими називаються інакше, ніж в ArduPilot (Position, Altitude, Mission, Return), а параметри — `MPC_XY_VEL_MAX`, `COM_RC_LOSS_T`.

## Betaflight
Прошивка для «ручного» FPV-пілотування: мінімальна затримка, цикл PID 4–8 кГц, RPM-фільтр за даними bidirectional DShot. Немає автономних місій і повноцінної навігації (GPS Rescue — лише аварійне повернення). Налаштування — у **CLI**: `set`, `get`, `diff all` ([CLI Betaflight](article:54-betaflight-cli)).

## INAV
Відгалуження від того ж коріння, що й Betaflight, але з навігацією: утримання висоти й позиції, повернення додому, точки маршруту, літаки й крила. Інтерфейс конфігурації подібний до Betaflight (MSP + CLI).

## Як підключитися з цієї програми
1. Розділ **Дрони** → тип з'єднання:
   - USB (польотник як віртуальний COM-порт; швидкість для USB не має значення);
   - телеметрійне радіо SiK / RFD900 (57600);
   - UDP 14550 (SITL, Wi-Fi-міст, MAVProxy `--out`);
   - TCP 5760 (SITL ArduPilot).
2. Протокол — **Автовизначення**: програма слухає кілька секунд і впізнає MAVLink, MSP, CRSF або SLCAN. Betaflight мовчить, поки його не спитати, — тоді програма сама надсилає MSP-запит.
3. Немає заліза? Оберіть **🧪 Симулятор** — віртуальний ArduCopter, Betaflight, ELRS чи DroneCAN-шина.

> [!WARNING] Пропелери знімайте завжди, коли дрон підключений до комп'ютера
> Тест моторів, калібрування ESC, зміна мікшера чи помилковий arm на столі — найчастіші причини травм. Див. [безпеку перед польотом](article:50-drone-safety).

Дивіться також: [MAVLink](article:44-mavlink), [режими польоту](article:45-flight-modes), [налаштування PID](article:46-pid-tuning).

## Джерела
- [ArduPilot: документація](https://ardupilot.org/ardupilot/)
- [PX4 User Guide](https://docs.px4.io/main/en/)
- [Betaflight: документація](https://betaflight.com/docs/wiki)
- [INAV на GitHub](https://github.com/iNavFlight/inav)
