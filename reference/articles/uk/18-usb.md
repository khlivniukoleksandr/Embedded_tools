# USB: VID/PID, USB-UART мости, udev
<!-- category: Інтерфейси; tags: usb vid pid ch340 ch9102 cp2102 ft232 pl2303 cdc acm udev lsusb ttyusb ttyacm brltty cable usb-c; summary: Як Linux бачить USB-пристрої, які бувають USB-UART мости, правила udev і що робити, коли «не бачить порт». -->

## USB-UART мости
| Чип | VID:PID | Пристрій у Linux | Нотатки |
|---|---|---|---|
| CH340 / CH341 | 1a86:7523 | /dev/ttyUSB* | дешевий, на Arduino-клонах і ESP-платах |
| CH9102 / CH343 | 1a86:55d4 | /dev/ttyACM* | нові ревізії ESP32-плат |
| CP2102 / CP2104 | 10c4:ea60 | /dev/ttyUSB* | Silicon Labs, стабільний |
| FT232R / FT231X | 0403:6001 / 0403:6015 | /dev/ttyUSB* | FTDI, часто трапляються підробки |
| PL2303 | 067b:2303 | /dev/ttyUSB* | старі кабелі; підробки блокує драйвер Windows |

## Програматори й нативний USB
| Пристрій | VID:PID | Що це |
|---|---|---|
| ESP32-S3 / C3 / C6 USB Serial/JTAG | 303a:1001 | вбудований USB, /dev/ttyACM* |
| RP2040 / RP2350 у BOOTSEL | 2e8a:0003 / 2e8a:000f | диск RPI-RP2 / RP2350 |
| ST-Link V2 / V2-1 | 0483:3748 / 0483:374b | програматор STM32 |
| STM32 у режимі DFU | 0483:df11 | для dfu-util |
| Rockchip у режимі Maskrom/Loader | 2207:xxxx | Luckfox, Rock — для upgrade_tool |

## Діагностика
```
lsusb
sudo dmesg -w
ls -l /dev/serial/by-id/
udevadm info -a -n /dev/ttyUSB0 | grep -E "idVendor|idProduct|serial"
```
- **У dmesg нічого** — кабель лише для заряджання (без ліній даних) або мертвий порт.
- **Пристрій з'являється і одразу зникає** (Ubuntu, CH340) — служба **brltty** захоплює порт: `sudo apt remove brltty`.
- **Permission denied** — додайте користувача в групу `dialout` (Arch — `uucp`) і перелогіньтеся.
- **Порт зникає під час прошивки** — не вистачає струму через хаб; підключайте напряму.
- `/dev/serial/by-id/…` — ім'я, яке не змінюється між перепідключеннями, на відміну від ttyUSB0/1.

## Правила udev
Постійне ім'я й доступ без sudo:
```
sudo tee /etc/udev/rules.d/99-embedded.rules >/dev/null <<'EOF2'
SUBSYSTEM=="tty", ATTRS{idVendor}=="10c4", ATTRS{idProduct}=="ea60", SYMLINK+="ttyGPS", MODE="0666"
SUBSYSTEM=="usb", ATTRS{idVendor}=="0483", ATTRS{idProduct}=="3748", MODE="0666"
EOF2
sudo udevadm control --reload-rules && sudo udevadm trigger
```
Кілька однакових адаптерів розрізняють за `ATTRS{serial}` (у CH340 серійного номера немає — тоді за `KERNELS==` фізичного порту).

## Швидкості й живлення
| Режим | Швидкість | Струм з порту |
|---|---|---|
| USB Full Speed (більшість МК) | 12 Мбіт/с | 500 мА (порт USB 2.0) |
| USB 2.0 High Speed | 480 Мбіт/с | 500 мА |
| USB 3.x | 5…20 Гбіт/с | 900 мА |
| USB-C без PD | — | 1,5 або 3 А (за резисторами на CC) |

> [!NOTE]
> Саморобна плата з USB-C отримає 5 В від кабелю C–C лише тоді, коли на лініях **CC1 і CC2 стоять резистори 5,1 кОм до GND**. Без них зарядка «з C на C» живлення не дає, а «з A на C» — працює.

## Нативний USB і перезавантаження
- Прошивки з USB CDC (Arduino Leonardo, RP2040, ESP32-S3) перезапускаються в загрузчик, якщо відкрити порт на **1200 бод** і закрити.
- Після падіння прошивки нативний USB зникає разом з нею — допоможе ручний вхід у загрузчик (BOOT / BOOTSEL).
