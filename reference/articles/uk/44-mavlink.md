# MAVLink: протокол дронів
<!-- category: Дрони; tags: mavlink mavlink2 heartbeat sysid compid параметри param mission місія command_long command_ack statustext signing підпис tlog gcs наземна станція 14550 ardupilot px4 протокол кадр crc; summary: Як влаштований MAVLink — кадр v1/v2, ідентифікатори систем і компонентів, HEARTBEAT, частоти повідомлень, мікросервіси параметрів, місій і команд — та типові проблеми зв'язку. -->

**MAVLink** — двійковий протокол обміну між польотником, наземною станцією (GCS), камерою, гімбалом і бортовим комп'ютером. Його використовують ArduPilot, PX4 та десятки пристроїв. Повідомлення описані в XML (`common.xml`, `ardupilotmega.xml`); з цих описів генерують код для C, Python (pymavlink), Rust тощо.

## Кадр
```
MAVLink 2:  FD | len | incompat | compat | seq | sysid | compid | msgid(3) | payload(len) | CRC(2) | [signature 13]
MAVLink 1:  FE | len | seq | sysid | compid | msgid(1) | payload | CRC(2)
```
- **CRC** — X.25 (CRC-16/MCRF4XX) по заголовку й даних, плюс **CRC_EXTRA** — байт, обчислений з опису повідомлення. Якщо у відправника й отримувача різні версії XML, CRC не збіжиться і кадр відкинуть мовчки.
- MAVLink 2 **обрізає нулі** в кінці payload — кадри коротші; отримувач доповнює їх нулями.
- **seq** зростає на 1 у кожному кадрі відправника: пропуски показують втрачені пакети. У розділі «Дрони» це лічильник «втрачено пакетів».
- **Підпис** (signing, 13 байт) — захист від підробки команд; ключ задається і на FC, і в GCS.

## Хто є хто: sysid і compid
- **sysid** — номер апарата (1 за замовчуванням; у рою — різні). GCS зазвичай 255.
- **compid** — компонент усередині апарата: 1 — автопілот, 100 — камера, 154 — гімбал, 191 — бортовий комп'ютер…
- Кожен учасник раз на секунду шле **HEARTBEAT** (тип апарата, автопілот, режим, armed). Нема HEARTBEAT понад 3–5 с — зв'язок вважається втраченим; на це спирається failsafe за телеметрією (GCS failsafe).

## Частоти повідомлень
ArduPilot на USB/радіо шле мало, поки GCS не попросить:
- старий спосіб — `REQUEST_DATA_STREAM` (групи: положення, позиція, RC…) або параметри `SRn_*`;
- новий — `MAV_CMD_SET_MESSAGE_INTERVAL` для конкретного повідомлення (у мікросекундах; −1 вимикає).

На вкладці **🔎 Повідомлення** видно кожен тип, його частоту й поля. Оберіть тип → «Задати для типу» → нова частота. Подвійний клік по полю виводить його на графік.

## Мікросервіси
| Сервіс | Як працює |
|---|---|
| Параметри | `PARAM_REQUEST_LIST` → потік `PARAM_VALUE` (з індексом і загальною кількістю). Пропущені індекси дозапитують `PARAM_REQUEST_READ`. Запис: `PARAM_SET` → апарат відповідає `PARAM_VALUE` з фактичним значенням |
| Команди | `COMMAND_LONG` / `COMMAND_INT` → `COMMAND_ACK` (ACCEPTED, DENIED, UNSUPPORTED, IN_PROGRESS…) |
| Місії | Читання: `MISSION_REQUEST_LIST` → `MISSION_COUNT` → для кожного `MISSION_REQUEST_INT` → `MISSION_ITEM_INT` → `MISSION_ACK`. Запис — навпаки: GCS шле `MISSION_COUNT`, апарат просить кожен елемент. Поле `mission_type`: 0 — місія, 1 — геозона, 2 — точки збору. В ArduPilot елемент 0 місії — точка дому |
| Текст | `STATUSTEXT`: повідомлення автопілота (PreArm, EKF, failsafe) із рівнем важливості |
| Логи | `LOG_REQUEST_LIST` / `LOG_REQUEST_DATA` — завантаження `.bin` з SD без витягання картки |

> [!TIP] Значення параметра — завжди float у кадрі
> Цілі параметри (`int32`) передаються як float. Через це великі цілі (> 16 777 216) втрачають точність, якщо GCS не враховує поле `param_type`. ArduPilot передає їх «побайтово» в тілі float.

## Часті проблеми
- **Немає даних по USB, хоча порт відкрито**: на ArduPilot протокол MAVLink за замовчуванням є на USB (`SERIAL0`). Якщо телеметрійний порт має іншу функцію (`SERIALn_PROTOCOL`), MAVLink там не буде.
- **Сміття замість кадрів на радіо**: швидкості радіомодему й порту FC (`SERIALn_BAUD`, 57 = 57600) не збігаються.
- **Дві GCS одночасно**: обидві працюють, якщо мають різні sysid. MAVProxy або mavlink-router розгалужує потік (`--out udp:...`). У розділі «Дрони» це робить прапорець «↗ GCS»: потік з апарата йде в QGroundControl / Mission Planner на `127.0.0.1:14550`, а їхні команди — назад в апарат.
- **Команда без відповіді**: перевірте target_system / target_component і чи підтримує прошивка цю `MAV_CMD`.

Дивіться також: [режими польоту](article:45-flight-modes), [аналіз логів](article:55-flight-logs), [SITL](article:56-sitl).

## Джерела
- [MAVLink Developer Guide](https://mavlink.io/en/)
- [Serialization (кадр і CRC_EXTRA)](https://mavlink.io/en/guide/serialization.html)
- [Parameter Protocol](https://mavlink.io/en/services/parameter.html)
- [Mission Protocol](https://mavlink.io/en/services/mission.html)
- [ArduPilot: MAVLink Basics](https://ardupilot.org/dev/docs/mavlink-basics.html)
