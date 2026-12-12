# Режими польоту: ArduPilot, PX4, Betaflight
<!-- category: Дрони; tags: режим польоту flight mode stabilize alt_hold loiter poshold guided auto rtl land acro angle horizon position altitude mission offboard return smartrtl brake перемикач aux канал; summary: Які режими польоту бувають, що в кожному робить автопілот і що пілот, яких датчиків вони потребують і як вибрати набір режимів на перемикач пульта. -->

Режим визначає, що керує апаратом: стіки пульта напряму, стабілізація або навігація за GPS. Чим більше автоматики, тим більше датчиків мають працювати справно.

## Сходинки автоматизації
| Рівень | Пілот задає | Потрібно | ArduPilot | PX4 | Betaflight / INAV |
|---|---|---|---|---|---|
| Акро | кутову швидкість | гіроскоп | ACRO | Acro | Acro (без режиму) / ACRO |
| Стабілізація | кут нахилу, газ вручну | гіро + акселерометр | STABILIZE | Stabilized | ANGLE, HORIZON |
| Утримання висоти | нахил, швидкість набору | + барометр | ALT_HOLD | Altitude | — / ALTHOLD |
| Утримання позиції | швидкість у площині | + GPS + компас | LOITER, POSHOLD | Position | GPS Rescue (аварійно) / POSHOLD |
| Автономно | нічого (план або команди) | усе + місія | AUTO, GUIDED | Mission, Offboard | — / WP MISSION |
| Повернення | нічого | GPS + дім | RTL, SMART_RTL | Return | GPS Rescue / RTH |
| Посадка | нічого | висота | LAND | Land | — |

## ArduPilot Copter: основні режими
- **STABILIZE** — газ вручну, кути обмежені (`ANGLE_MAX`). Базовий режим першого зльоту.
- **ALT_HOLD** — газ у центрі = утримання висоти за барометром. Вітер зносить апарат.
- **LOITER** — утримання точки за GPS; стіки задають швидкість. Потрібні якісний GPS (HDOP < 1.5, 8+ супутників) і відкалібрований компас.
- **POSHOLD** — як LOITER, але стіки керують кутом нахилу безпосередньо (ближче до ручного відчуття).
- **AUTO** — виконання місії. **GUIDED** — команди з GCS або бортового комп'ютера («лети в точку», швидкості).
- **RTL** — набір `RTL_ALT`, політ додому, посадка. **SMART_RTL** повертається пройденим маршрутом.
- **BRAKE** — різке зупинення; **LAND** — посадка на місці.

## PX4 Multicopter
Manual / Stabilized → Altitude → Position (основний) → Mission, Return, Land, Hold, Offboard. **Offboard** приймає уставки з бортового комп'ютера (MAVLink або ROS 2) і вимагає потоку команд ≥ 2 Гц, інакше спрацює failsafe ([PX4 і ROS 2](article:53-px4-ros2)).

## Betaflight
Режими вмикаються діапазонами AUX-каналів (`aux` у CLI), а не одним перемикачем:
- без ANGLE/HORIZON дрон летить в **Acro**;
- **ANGLE** обмежує нахил; **HORIZON** — стабілізація біля центру стіка й фліпи на краях;
- **AIR MODE** тримає керованість на нульовому газі (обов'язково для фрістайлу);
- **GPS RESCUE** — аварійне повернення за GPS (не для звичайної навігації);
- **ARM** і **BEEPER** — теж «режими» на AUX.

## Як розкласти режими на пульт
- Перемикач на 3 положення = 3 режими, на 6 — через мікс двох перемикачів. В ArduPilot це канал `FLTMODE_CH` (зазвичай 5) і `FLTMODE1..6` за діапазонами PWM.
- Рекомендований набір для коптера з GPS: **STABILIZE / ALT_HOLD / LOITER** + окремий перемикач **RTL**.
- Перевірте на землі: перемикайте режими й дивіться на назву режиму на вкладці «✈ Політ» розділу «Дрони».

> [!WARNING] Режим з GPS не ввімкнеться без фіксу
> ArduPilot відмовить у переході в LOITER/AUTO (або в arm у цих режимах) з повідомленням `PreArm: Need Position Estimate`. Якщо GPS «загубиться» в польоті, LOITER перейде в LAND або ALT_HOLD залежно від `FS_EKF_ACTION`.

Дивіться також: [безпека й failsafe](article:50-drone-safety), [GPS і компас](article:48-gps-compass).

## Джерела
- [ArduPilot Copter: Flight Modes](https://ardupilot.org/copter/docs/flight-modes.html)
- [PX4: Flight Modes (Multicopter)](https://docs.px4.io/main/en/flight_modes_mc/)
- [Betaflight: вкладка Modes (Auxiliary)](https://betaflight.com/docs/wiki/app/auxiliary-tab)
