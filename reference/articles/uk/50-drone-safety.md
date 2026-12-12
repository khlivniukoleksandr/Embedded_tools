# Безпека: перевірка перед польотом і failsafe
<!-- category: Дрони; tags: безпека safety preflight перевірка чекліст prearm arm arming failsafe rc failsafe втрата зв'язку gcs failsafe battery failsafe ekf failsafe геозона geofence rtl land disarm пропелери тест моторів; summary: Чекліст перед польотом, що перевіряють PreArm-перевірки ArduPilot і PX4, які бувають failsafe (втрата пульта, телеметрії, батарея, GPS/EKF, геозона) і як їх налаштувати та перевірити на землі. -->

## Робота на столі
- **Пропелери зняті**, коли батарея підключена й дрон з'єднаний з комп'ютером. Без винятків.
- Arm на столі — лише без пропелерів і з утриманням рами.
- Тест моторів у програмі вмикається лише після підтвердження «Пропелери зняті» й зупиняється, щойно галочку знято.

## Чекліст перед польотом
1. Рама: гвинти, тріщини, пропелери цілі й закріплені, напрям обертання правильний.
2. Батарея заряджена, закріплена, роз'єм цілий.
3. Пульт увімкнений **першим**, вимикається **останнім**.
4. Після подачі живлення — дочекатися GPS-фіксу (якщо режими з GPS) і повідомлення **Ready to arm** / без PreArm-помилок.
5. Перемикачі режимів у безпечному положенні (STABILIZE / ALT_HOLD), газ на нулі.
6. Перевірити failsafe: вимкнути пульт на землі (без пропелерів) і подивитися реакцію.
7. Вільна зона, люди на відстані, погода (вітер < половини максимальної швидкості апарата).

## PreArm-перевірки
Автопілот не дасть озброїти апарат, поки щось не так. Повідомлення приходять як `STATUSTEXT` — у журналі вкладки «✈ Політ» вони жовті або червоні.
| Повідомлення | Причина |
|---|---|
| `PreArm: RC not calibrated` | калібрування пульта не виконане |
| `PreArm: Compass not calibrated` / `inconsistent` | компас ([GPS і компас](article:48-gps-compass)) |
| `PreArm: Need Position Estimate` / `GPS: no fix` | режим з GPS без фіксу |
| `PreArm: Battery below minimum` | `BATT_ARM_VOLT` |
| `PreArm: Throttle too high` | газ не на нулі |
| `PreArm: Accels inconsistent` | калібрування акселерометра / перегрів |

Не вимикайте перевірки (`ARMING_CHECK = 0`) «щоб злетіло» — кожна відповідає реальному способу розбити дрон.

## Failsafe — що робить апарат, коли щось пішло не так
| Подія | ArduPilot | PX4 | Типова дія |
|---|---|---|---|
| Втрата пульта | `FS_THR_ENABLE`, `FS_THR_VALUE` | `COM_RC_LOSS_T`, `NAV_RCL_ACT` | RTL, з малої висоти — LAND |
| Втрата телеметрії (GCS) | `FS_GCS_ENABLE` | `NAV_DLL_ACT` | RTL або продовжити місію |
| Низька батарея | `BATT_FS_LOW_ACT`, `BATT_FS_CRT_ACT` | `COM_LOW_BAT_ACT` | RTL → LAND |
| Збій EKF / GPS | `FS_EKF_ACTION` | `COM_POS_FS_*` | LAND або ALT_HOLD |
| Геозона | `FENCE_ENABLE`, `FENCE_ACTION` | `GF_ACTION` | RTL / LAND |
| Betaflight: втрата сигналу | `failsafe_procedure` | — | DROP (вимкнути мотори) або GPS RESCUE |

### Як приймач повідомляє про втрату сигналу
- ELRS/CRSF, SBUS: приймач передає прапорець failsafe — найнадійніше. Для ELRS встановіть режим failsafe «No Pulses» або залиште за замовчуванням, і FC це побачить ([ELRS](article:51-elrs-crsf)).
- PWM-приймачі: налаштуйте failsafe на газ нижче `FS_THR_VALUE`, інакше FC не відрізнить втрату сигналу від низького газу.

> [!DANGER] Перевіряйте failsafe на землі після кожної зміни пульта чи приймача
> Зніміть пропелери, озбройте апарат у STABILIZE, вимкніть пульт. Мотори мають зупинитися (на землі) або режим має змінитися на RTL/LAND (видно на вкладці «✈ Політ»).

## Disarm у повітрі
Disarm зупиняє мотори — апарат падає. У програмі кнопка Disarm у польоті просить підтвердження й надсилає примусовий disarm лише після нього (аварійна зупинка, наприклад, при втраті керування над людьми).

## Джерела
- [ArduPilot: Pre-Arm Safety Checks](https://ardupilot.org/copter/docs/common-prearm-safety-checks.html)
- [ArduPilot: Failsafe](https://ardupilot.org/copter/docs/failsafe-landing-page.html)
- [PX4: Safety Configuration](https://docs.px4.io/main/en/config/safety.html)
- [Betaflight: Failsafe](https://betaflight.com/docs/wiki/guides/current/Failsafe)
