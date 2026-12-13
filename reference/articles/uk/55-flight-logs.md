# Логи польотів: як читати й що шукати
<!-- category: Дрони; tags: лог log dataflash bin ulog ulg tlog blackbox bbl bfl csv аналіз вібрації vibe батарея просідання ekf gps режими err crash аварія mission planner flight review plotjuggler blackbox explorer графік; summary: Які логи пишуть ArduPilot, PX4 і Betaflight, як відкрити їх у розділі «Дрони», і на що дивитися після польоту або аварії — вібрації, живлення, GPS/EKF, відгук PID, повідомлення й режими. -->

## Формати
| Автопілот | Файл | Де | Що всередині |
|---|---|---|---|
| ArduPilot | `.bin` (DataFlash) | SD-картка, `LOG_BACKEND_TYPE` | самоописовий формат: записи FMT описують поля всіх інших (ATT, GPS, BAT, RCIN, VIBE, MSG, PARM…) |
| ArduPilot / PX4 | `.tlog` | пише GCS | телеметрія MAVLink з мітками часу — лише те, що дійшло по радіо |
| PX4 | `.ulg` (ULog) | SD-картка | теми uORB: `vehicle_attitude`, `battery_status`, `vehicle_status`… плюс параметри й повідомлення |
| Betaflight / INAV | `.bbl` / `.bfl` (Blackbox) | flash-чип або SD | gyro, setpoint, PID-члени, мотори з високою частотою (1–2 кГц) |

## Відкрити в програмі
Вкладка **📈 Логи польотів**:
1. «📂 Відкрити лог…» — `.bin`, `.ulg`, `.tlog`, `.bbl/.bfl`, `.csv`. Blackbox розшифровується вбудованим декодером, окремі утиліти не потрібні; якщо у файлі кілька записів (кілька армів), відкривається найдовший.
   «📥 З апарата…» — список логів на SD-картці підключеного по MAVLink апарата і завантаження вибраного без витягання картки (на USB — сотні КБ/с, по радіомодему 57600 — лише кілька КБ/с).
2. Угорі — підсумок: тривалість, шлях, максимальна висота, мінімальна напруга, максимальний струм, кількість помилок і послідовність режимів.
3. Зліва — дерево рядів і полів із кількістю точок і частотою. Позначте поля — вони з'являться на графіку; пошук фільтрує дерево.
4. Графік: колесо — масштаб за часом, перетягування — зсув, подвійний клік — увесь політ. Жовті пунктири — зміни режимів.
5. Карта праворуч показує трек; курсор графіка рухає маркер на карті.
6. Унизу — повідомлення (подвійний клік переносить графік до моменту), параметри з логу, відомості про апарат.
7. «〰 Спектр (FFT)» — спектр позначених полів (до чотирьох) на видимому відрізку графіка з піками й підказкою для notch-фільтра. Беріть сирі дані з високою частотою: `IMU.AccX/Y/Z`, `IMU.GyrX/Y/Z` (ArduPilot, `INS_LOG_BAT_*` для ще вищої частоти), `gyroADC` (Blackbox), `sensor_combined` (PX4).
8. «⤓ CSV вибраних рядів» — для Excel, Python, PlotJuggler.

## Що перевіряти
### Вібрації
- ArduPilot: `VIBE.VibeX/Y/Z` < 30 м/с² — добре; > 60 — проблема (позиція «пливе», можливий збій EKF). `VIBE.Clip0..2` > 0 — акселерометр насичується.
- PX4: `vehicle_acceleration`, `sensor_combined`; у Flight Review — спектр.
- Спектр («〰 Спектр (FFT)»): виражений пік на частоті обертання моторів (≈ 80–250 Гц для 5–10" пропелерів) і його гармоніки. Пік зсувається з газом — це мотори/пропелери; стоїть на місці — резонанс рами. Режекторний фільтр налаштовують на цей пік: ArduPilot `INS_HNTCH_*`, Betaflight — RPM-фільтр і динамічний notch, PX4 `IMU_GYRO_NF0_*`.

### Живлення
- `BAT.Volt` (ArduPilot), `battery_status.voltage_v` (PX4): просідання на газі. Різке падіння на 1+ В на банку — слабка батарея або великий струм.
- `BAT.Curr` порівняйте з C-рейтингом ([LiPo](article:49-lipo)).
- `POWR.Vcc` — 5 В живлення польотника: провали нижче 4.5 В призводять до перезавантажень.

### Позиція
- `GPS.NSats`, `GPS.HDop`, `XKF4.SV` / `SH` (інновації EKF). Стрибки позиції або «EKF variance» — GPS, компас або вібрації ([GPS і компас](article:48-gps-compass)).

### Відгук регуляторів
- `RATE.RDes` vs `RATE.R` (ArduPilot), `vehicle_rates_setpoint` vs `vehicle_angular_velocity` (PX4), `setpoint` vs `gyroADC` (Blackbox). Розходження — привід підстроїти PID ([налаштування PID](article:46-pid-tuning)).
- Насичення моторів: `RCOU` близько максимуму (≈ 1900–2000) — бракує тяги або апарат розбалансований.

### Аварія
1. Знайдіть момент у таблиці повідомлень: `ERR`, `Crash`, `failsafe`, зміна режиму.
2. За 1–3 с до цього: напруга, вібрації, мотори (один на максимумі, інший на мінімумі — відмова мотора, ESC чи пропелера).
3. Режим і команди пульта (`RCIN`) — чи це дія пілота.

> [!TIP] Логи на SD пише сам польотник — навіть коли телеметрії немає
> `.tlog` містить лише те, що дійшло радіоканалом. Для розслідування аварії завжди беріть `.bin` / `.ulg` з картки.

## Джерела
- [ArduPilot: Logs](https://ardupilot.org/copter/docs/common-logs.html)
- [ArduPilot: Measuring Vibration](https://ardupilot.org/copter/docs/common-measuring-vibration.html)
- [PX4: Flight Log Analysis](https://docs.px4.io/main/en/log/flight_log_analysis.html)
- [PX4: ULog File Format](https://docs.px4.io/main/en/dev_log/ulog_file_format.html)
- [Betaflight blackbox-tools](https://github.com/betaflight/blackbox-tools) — еталонний декодер формату Blackbox
- [ArduPilot: Notch filtering](https://ardupilot.org/copter/docs/common-imu-notch-filtering.html)
- [MAVLink: LOG_REQUEST_LIST / LOG_DATA](https://mavlink.io/en/messages/common.html#LOG_REQUEST_LIST)
