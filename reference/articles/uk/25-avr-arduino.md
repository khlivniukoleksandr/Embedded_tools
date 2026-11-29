# AVR і Arduino: avrdude, загрузчик, ф'юзи
<!-- category: Мікроконтролери; tags: avr arduino atmega328p avrdude fuses ф'юзи bootloader загрузчик usbasp isp optiboot nano uno attiny updi; summary: Прошивка Arduino з командного рядка, ISP-програматори, ф'юзи, відновлення загрузчика й розшифровка помилок avrdude. -->

:::pinout arduino-nano


## Прошивка через загрузчик (USB-UART)
```
avrdude -c arduino -p m328p -P /dev/ttyUSB0 -b 115200 -U flash:w:firmware.hex:i
```
| Плата | -c | -b |
|---|---|---|
| Uno, Nano (новий загрузчик) | arduino | 115200 |
| Nano «Old Bootloader» | arduino | 57600 |
| Pro Mini 3,3 В / 8 МГц | arduino | 57600 |
| Leonardo, Pro Micro (ATmega32U4) | avr109 | 57600 |
| Mega 2560 | wiring | 115200 |

Leonardo і Pro Micro: перед прошивкою відкрийте порт на **1200 бод** — плата на ~8 с перейде в загрузчик з іншим іменем порту.

## ISP-програматор
6-pin ISP: MISO, SCK, RESET, MOSI, VCC, GND. Програматори: USBasp (`-c usbasp`), Arduino as ISP (`-c stk500v1 -b 19200`), AVRISP mkII.
```
avrdude -c usbasp -p m328p -U flash:w:firmware.hex:i
avrdude -c usbasp -p m328p -U lfuse:r:-:h -U hfuse:r:-:h -U efuse:r:-:h
```

> [!NOTE]
> Запис через ISP **стирає загрузчик**: після цього завантаження по USB не працює, поки не запишете загрузчик знову (Arduino IDE → «Записати загрузчик»).

## Ф'юзи ATmega328P
| Конфігурація | lfuse | hfuse | efuse |
|---|---|---|---|
| Arduino Uno (кварц 16 МГц, Optiboot) | 0xFF | 0xDE | 0xFD |
| Заводські (внутрішні 8 МГц / 8 = 1 МГц) | 0x62 | 0xD9 | 0xFF |
| Внутрішні 8 МГц без поділу | 0xE2 | 0xD9 (з Optiboot — 0xDE) | 0xFF |

> [!DANGER] Ф'юзи, що «замикають» чип
> **RSTDISBL** (RESET стає звичайним піном) і вимкнений **SPIEN** відключають ISP — відновити можна лише високовольтним програматором (12 В). Неправильно вибране джерело такту (зовнішній генератор замість кварцу) — чип «мовчить», поки не подасте такт на XTAL1. Перевіряйте значення в калькуляторі ф'юзів перед записом.

## Помилки avrdude
| Повідомлення | Причина |
|---|---|
| `programmer is not responding` | не той порт чи швидкість (Old Bootloader), немає загрузчика, порт зайнятий Serial-монітором |
| `not in sync: resp=0x00` | те саме; також CH340 без драйвера (Windows) |
| `initialization failed, rc=-1` (ISP) | немає живлення, переплутані MISO/MOSI, чип тактується надто повільно — додайте `-B 32` |
| `Device signature = 0x000000` | немає зв'язку з чипом взагалі |
| `Expected signature for ATmega328P is 1E 95 0F` | стоїть ATmega328 без «P» (1E 95 14) — `-p m328` |

:::wizard flash


## ATtiny
- ATtiny85: 8 КБ flash, 5 GPIO (+ RESET), прошивається через ISP або загрузчиком Micronucleus (Digispark).
- Нові ATtiny 0/1/2-series і AVR Dx — через **UPDI** (один дріт): ядро megaTinyCore / DxCore, у avrdude — `-c serialupdi` з USB-UART адаптером і резистором.

## Скидання по DTR
Arduino перезавантажується при відкритті порту: DTR через конденсатор 100 нФ іде на RESET. Щоб плата **не** скидалася (наприклад, логер), — конденсатор 10 мкФ між RESET і GND або вимкнути DTR у Serial-моніторі.
