# Embedded Dev Toolkit

**Усе для роботи з мікроконтролерами в одному вікні**: SSH до плат, Serial-монітор, прошивка ESP32 / STM32 / RP2040 / AVR / nRF, налагодження через SWD, шини I2C/SPI, логічний аналізатор, MQTT/BLE, збірка проєктів і два десятки інженерних калькуляторів.

Замість десятка утиліт (PuTTY, esptool, STM32CubeProgrammer, minicom, mosquitto, nRF Connect, sigrok, flashrom…) один застосунок на PyQt6 з єдиним інтерфейсом, підказками українською й поясненнями типових помилок.

![Головний екран](docs/screenshots/ui_dark_home.png)

---

## Зміст

- [Можливості](#можливості)
- [Встановлення](#встановлення)
- [Перший запуск і використання](#перший-запуск-і-використання)
- [Доступ до портів і USB (Linux)](#доступ-до-портів-і-usb-linux)
- [Збірка власного бінарника](#збірка-власного-бінарника)
- [Тести і CI](#тести-і-ci)
- [Діагностика проблем](#діагностика-проблем)
- [Структура проєкту](#структура-проєкту)
- [Стан перевірки на залізі](#стан-перевірки-на-залізі)

---

## Можливості

Розділи згруповані в бічній панелі. Між першими дев'ятьма розділами можна перемикатися клавішами **Ctrl+1 … Ctrl+9**, а панель можна згорнути до вузької смуги з іконками. Є темна й світла тема.

### 🔗 Зв'язок

#### SSH & SFTP
- Профілі підключень з групами, пошуком і швидким перемикачем (**Ctrl+Shift+K**). Паролі зберігаються в системному сховищі (Secret Service / KWallet / Keychain), а не у файлі.
- Справжній термінал: одна постійна bash-сесія, ANSI-кольори, прогрес-бари, кнопка Ctrl+C. Пейджери (`less`) вимкнено, тож `systemctl status` і `git log` не зависають.
- Файловий менеджер SFTP: завантаження з відсотками й швидкістю, вбудований редактор, робоча директорія синхронізується з `cd` у терміналі.
- Сервіси systemd: статус, запуск, перезапуск, unit-файл, живі логи, майстер створення нового сервісу.
- GPIO на віддаленій платі (Raspberry Pi тощо), виконання `.sh`-скриптів.
- Моніторинг груп пристроїв: онлайн/офлайн, метрики CPU, RAM і температури з історією, експорт у Excel.
- Keepalive й автоматичне перепідключення при обриві.

#### Serial-монітор
![Serial-монітор](docs/screenshots/ui_dark_serial.png)
- Термінал Text/HEX, макроси, різні закінчення рядків, мітки часу.
- **Живі графіки** чисел з потоку (`temp=23.4 hum=51` або CSV).
- **Пакети** з перевіркою CRC (8/16/32, Modbus, CCITT тощо) за вашим описом формату.
- **Декодери протоколів**: NMEA/UBX (GPS), CRSF/ELRS, MAVLink, MSP, SBUS, iBUS, SmartPort, Modbus RTU, SLCAN. Можна описати й власний протокол.
- **Розшифровка падінь**: знаходить у логу Guru Meditation, abort, watchdog чи HardFault, а з ELF-файлу показує функцію й `файл:рядок`. Підходить для ESP32, ESP8266, ESP32-C3/C6 (RISC-V) і Cortex-M, працює навіть без встановленого тулчейну.
- Мережеві «порти» (TCP-клієнт, TCP-сервер, UDP), наприклад для ser2net, ESP-Link або MAVLink з SITL на UDP 14550.
- Запис сесії у `.serrec` з точними мітками часу і відтворення як віртуального порту.

#### IoT і мережа
![IoT](docs/screenshots/ui_dark_iot.png)
- **MQTT-клієнт**: підписки з wildcard, публікація, retain/QoS, графіки числових значень з топіків, інспектор повідомлень (JSON).
- **Вбудований MQTT-брокер** (3.1.1) запускається однією кнопкою, mosquitto не потрібен.
- **BLE-сканер**: RSSI, виробник, сервіси; підключення до GATT, читання, запис і підписка на notify. Якщо Bluetooth вимкнено або заблоковано (rfkill), застосунок пропонує його ввімкнути.
- **mDNS / Zeroconf**: пошук ESP, OTA-пристроїв, принтерів і Home Assistant у локальній мережі.

### ⚡ Прошивка

#### ESP32 / ESP8266
![ESP32](docs/screenshots/ui_dark_esp32.png)
- Визначення чипа, кварцу, MAC, розміру й виробника flash.
- Прошивка з перетягнутих `.bin` або цілої папки збірки (ESP-IDF `build/`, PlatformIO `.pio/build/<env>`, Arduino export): адреси підставляються автоматично.
- Стирання, бекап flash у файл, об'єднання в один `.bin`, Security info. Після прошивки можна одразу відкрити Serial-монітор.
- **Таблиця розділів**: читання з плати, візуальна карта flash, редактор, шаблони, перевірка перекриттів і вирівнювання, експорт у CSV/BIN.
- **NVS**: перегляд усіх ключів і значень з плати, генерація образу NVS із CSV.
- **eFuse**: лише читання з поясненнями й попередженнями (Secure Boot, Flash Encryption, JTAG вимкнено тощо).
- **Core dump**: зчитування з розділу й розшифровка без gdb (задачі, регістри, backtrace із символами з ELF). Також витягує base64-дамп із логу UART.

#### STM32
- Вбудований **UART-загрузчик** без жодних утиліт: визначення чипа, запис, читання, верифікація, стирання, зняття Read Protection.
- **ST-Link (SWD)** і **USB DFU**.

#### Інші МК
- **RP2040 / RP2350**: копіювання `.uf2` на диск RPI-RP2, перетворення `.bin`/`.hex` в UF2, `picotool` (info, reboot у BOOTSEL).
- **AVR / Arduino** через `avrdude`: Uno, Nano (старий і новий загрузчик), Mega, Leonardo, USBasp; фʼюзи.
- **Zephyr / nRF** через **MCUmgr (SMP)** по UART: список образів, завантаження, test/confirm, reset.
- **ESP OTA по Wi-Fi** (протокол ArduinoOTA) з пошуком пристроїв через mDNS.

### 🔧 Залізо

#### Налагодження (SWD)
![Налагодження](docs/screenshots/ui_dark_debug.png)
Працює через **pyOCD** (ST-Link, CMSIS-DAP / DAPLink, J-Link) або через запущений **OpenOCD**.
- **RTT-консоль**: сам знаходить керуючий блок SEGGER RTT у RAM, читає всі канали й дозволяє писати в down-канал.
- **Регістри периферії з SVD**: 80+ описів чипів уже вбудовано, можна підставити свій `.svd`. Показує поля регістрів з розшифровкою значень і дозволяє їх редагувати.
- **Пам'ять і живі змінні**: глобальні змінні з ELF (DWARF) з типами, оновлення в реальному часі, графік.
- **SWO / ITM**: декодер стимул-портів (printf через ITM).
- Halt / Resume / Reset.

#### Шини й адаптери
![Шини](docs/screenshots/ui_dark_buses.png)
Адаптери: **FT232H/FT2232H** (pyftdi), **Bus Pirate** (бінарний режим), **CH341A**, Linux **i2c-dev / spidev** (Raspberry Pi).
- **I2C**: сканер шини сіткою 0x00–0x7F, **визначення датчика** за адресою й ID-регістром (BME280, MPU6050, SHT3x, INA219, OLED SSD1306 та інші), читання й запис регістрів.
- **SPI**: довільні транзакції, читання JEDEC ID флешки.
- **SPI-flash програматор** на базі `flashrom`: probe, читання, запис, верифікація, стирання. Помилки «чип не знайдено» чи «немає прав» пояснюються простими словами.
- **Логічний аналізатор** через `sigrok-cli` (Saleae-клони fx2lafw тощо): захоплення, власний переглядач сигналів, декодери UART, I2C, SPI, CAN, 1-Wire, WS2812 та ІЧ NEC.

#### USB і доступ
- Підключені USB-пристрої з VID:PID, драйвером і портом `/dev`, а також підказка, що це за плата.
- Права на `/dev/tty*`: чи є доступ, чи ви в групі `dialout`.
- **Хто тримає порт**: показує процес і дозволяє звільнити порт.
- Попередження про `brltty` і ModemManager, які «крадуть» CH340/CP210x.
- **Генератор udev-правил** для ST-Link, J-Link, CMSIS-DAP, FTDI, CH341A, ESP і RP2040 з установкою в один клік через `pkexec`.

### 🛠 Розробка

#### Збірка
![Збірка](docs/screenshots/ui_dark_build.png)
- Профілі проєктів **PlatformIO / ESP-IDF / CMake / Make**: тип визначається автоматично.
- Кнопка **«Зібрати → Прошити → Монітор»** запускає весь цикл в один клік.
- Помилки й попередження компілятора таблицею; подвійний клік відкриває файл у вашому редакторі на потрібному рядку.
- Розмір прошивки (Flash/RAM) і **різниця з попередньою збіркою**.

#### Конструктор плат
- Проєкти підключень: плата (ESP32, STM32, Arduino, RP2040…), датчики й модулі з бібліотеки, дроти між пінами.
- Перевірка помилок: конфлікти пінів, рівні 5 В / 3.3 В, strapping-піни, бюджет живлення.
- Генерація `pins.h` та інструкції зі збирання.

#### Симулятор пристроїв
- Віртуальні пристрої без заліза: GPS (NMEA/UBX), приймач ELRS/CRSF, MAVLink-дрон чи ровер, MSP, Modbus, CAN, JSON-телеметрія, власний протокол.
- Потік віддається в Serial-монітор або назовні через TCP, UDP чи **псевдотермінал `/dev/pts/N`**, тож до нього можна підключити Mission Planner, QGroundControl, Betaflight Configurator або власний скрипт.

#### Інструменти
![Інструменти](docs/screenshots/ui_dark_tools.png)
- **22 калькулятори схем**: дільник напруги, резистор для LED, RC-фільтр, UART baud error, таймери, LDO (нагрів), buck/boost (L і C), CAN bit timing (BTR), ширина доріжки (IPC-2221), резистор бази транзистора, IWDG, dBm↔mW, пропускна здатність, заряд RC та інші.
- CRC і контрольні суми, конвертер чисел, генератор LUT-таблиць (NTC, синус, довільна формула), C-структури (вирівнювання й упаковка), кодування кадрів (COBS, SLIP, base64), regex і printf, файл → C-масив.
- **Розмір прошивки з ELF**: розділи, символи, розбивка за файлами, порівняння двох збірок.

---

## Встановлення

Готові збірки для **Linux, Windows і macOS** лежать у [Releases](https://github.com/khlivniukoleksandr/Embedded_tools/releases): стабільні версії й `nightly`, яка автоматично збирається з кожного коміту в `main`. Python і залежності для них не потрібні.

| ОС | Файл | Як встановити |
|---|---|---|
| Ubuntu / Debian / Mint | `dev-toolkit_X.Y.Z_amd64.deb` | `sudo apt install ./dev-toolkit_*.deb`, після чого програма з'явиться в меню |
| Будь-який Linux | `Dev_Toolkit-X.Y.Z-x86_64.AppImage` | `chmod +x Dev_Toolkit-*.AppImage` і запуск |
| Linux (архів) | `dev-toolkit-X.Y.Z-linux-x86_64.tar.gz` | розпакувати й запустити `dev-toolkit/dev-toolkit` |
| Windows 10/11 x64 | `Dev_Toolkit-X.Y.Z-windows-x64-setup.exe` | інсталятор зі значком у меню «Пуск»; права адміністратора не потрібні |
| Windows (портативна) | `dev-toolkit-X.Y.Z-windows-x64-portable.zip` | розпакувати й запустити `dev-toolkit.exe` |
| macOS 11+ (Apple Silicon) | `Dev_Toolkit-X.Y.Z-macos-arm64.dmg` | перетягнути в «Програми» |

> **Збірки не підписані сертифікатом розробника**, тому під час першого запуску система попередить:
> - **Windows** (SmartScreen): «Докладніше» → «Виконати в будь-якому разі».
> - **macOS** (Gatekeeper): правий клік на застосунку → «Відкрити» → «Відкрити». Або в терміналі: `xattr -dr com.apple.quarantine "/Applications/Dev Toolkit.app"`.

> **Підтримка ОС.** Основна платформа — Linux, на ній перевірено все. На Windows і macOS CI щоразу проганяє автотести, запускає зібрану програму й перевіряє, що всі компоненти на місці, але робота з реальним залізом там не перевірялася. Лише в Linux працюють udev-правила, i2c-dev/spidev, «хто тримає порт» і віртуальний порт `/dev/pts` у симуляторі. На Windows для USB-адаптерів (FT232H, CH341A, ST-Link) може знадобитися драйвер WinUSB через [Zadig](https://zadig.akeo.ie/).

Якщо в Linux вікно не відкривається з помилкою про плагін `xcb`:

```bash
sudo apt install libxcb-cursor0
```

### Варіант 2: з вихідних кодів

Потрібен **Python 3.10+** (перевірено на 3.12).

```bash
git clone https://github.com/khlivniukoleksandr/Embedded_tools.git
cd Embedded_tools

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python main.py
```

### Системні утиліти (за бажанням)

Основні функції працюють на чистому Python. Кілька вкладок використовують зовнішні програми. Якщо програми немає, вкладка підкаже, що встановити.

```bash
sudo apt install avrdude flashrom sigrok-cli openocd libxcb-cursor0
```

| Утиліта | Для чого |
|---|---|
| `avrdude` | AVR / Arduino |
| `picotool` | RP2040: info, reboot у BOOTSEL. Копіювання UF2 працює й без нього. На Ubuntu 24.04 / Mint 22 його немає в apt, тож зберіть із [github.com/raspberrypi/picotool](https://github.com/raspberrypi/picotool) або встановіть разом із Pico SDK |
| `flashrom` | SPI-flash програматор |
| `sigrok-cli` | Логічний аналізатор і декодери протоколів |
| `openocd` | Альтернативний до pyOCD бекенд налагодження |
| PlatformIO / ESP-IDF / arm-none-eabi-gcc | Сторінка «Збірка» запускає ваш тулчейн, якщо він є в `PATH` |

---

## Перший запуск і використання

1. **Дайте доступ до портів** (один раз), інакше `/dev/ttyUSB0` відкриється з помилкою «Permission denied»:
   ```bash
   sudo usermod -aG dialout $USER   # потім перелогіньтеся
   ```
   Або відкрийте сторінку **USB і доступ → udev-правила → Встановити**.
2. Підключіть плату. Вона з'явиться на **головному екрані** в блоці «Підключені пристрої», а тип визначиться за USB VID:PID.

### Типові сценарії

**Прошити ESP32 зібраним проєктом**
ESP32 → *Імпорт папки збірки* → оберіть `build/` (ESP-IDF) або `.pio/build/<env>` → **Прошити**. Після прошивки автоматично відкриється Serial-монітор.

**Розібратися, чому ESP32 перезавантажується**
Serial-монітор → вкладка *Збої* → вкажіть ELF прошивки. Backtrace з'явиться з іменами функцій і рядками коду. Якщо в прошивці увімкнено core dump у flash: ESP32 → *Core dump* → *Прочитати з плати*.

**Подивитися printf зі STM32 без UART**
Додайте в прошивку SEGGER RTT, підключіть ST-Link → **Налагодження** → *Підключити* → вкладка *RTT*.

**Знайти датчик на I2C**
Шини й адаптери → оберіть адаптер (FT232H, Bus Pirate, CH341A або `/dev/i2c-1`) → *Сканувати*. Знайдені адреси підсвітяться з назвою ймовірного чипа.

**Перевірити MQTT-пристрій без брокера**
IoT → MQTT → *Запустити локальний брокер* → вкажіть пристрою IP цього комп'ютера й порт 1883.

**Розробляти парсер без заліза**
Симулятор пристроїв → наприклад, GPS або CRSF → *Запустити* → *Віддати назовні як /dev/pts/N*. Тепер ваша програма читає «справжній» порт.

---

## Доступ до портів і USB (Linux)

| Симптом | Причина й рішення |
|---|---|
| `Permission denied` на `/dev/ttyUSB0` | Немає групи `dialout`: `sudo usermod -aG dialout $USER` і перелогіньтеся |
| CH340 / CP210x з'являється й одразу зникає | `brltty` забирає порт: `sudo apt remove brltty` |
| Порт зайнятий | USB і доступ → *Хто тримає порт*: покаже процес (ModemManager, інший монітор) |
| ST-Link / J-Link / FT232H «not found» або «access denied» | Потрібне udev-правило: USB і доступ → *udev-правила* |
| BLE: «Bluetooth вимкнено» | Застосунок запропонує `rfkill unblock` і ввімкнення адаптера |

---

## Збірка власного бінарника

Бінарник збирається через PyInstaller за готовим `main.spec`. Усі дані бібліотек (описи SVD для pyOCD, libusb, таргети esptool тощо) збираються автоматично.

```bash
source .venv/bin/activate
pip install pyinstaller pillow
python packaging/make_icons.py          # іконки .png/.ico/.icns з core/appicon.py
pyinstaller --noconfirm main.spec
```

- **Linux, за замовчуванням:** один файл `dist/dev-toolkit`. Після збірки spec копіює його на Робочий стіл; у CI цього не відбувається.
- **`EDT_ONEDIR=1` (і завжди на macOS):** папка `dist/dev-toolkit/` (на macOS — `dist/Dev Toolkit.app`), з якої пакуються інсталятори:
  - Linux: `packaging/linux/build_packages.sh <версія> release` → AppImage, .deb, tar.gz (`SKIP_APPIMAGE=1` пропускає AppImage);
  - Windows: `packaging/windows/installer.iss` (Inno Setup 6);
  - macOS: `packaging/macos/build_dmg.sh <версія> release`.

Перевірити зібрану програму:

```bash
./dist/dev-toolkit --self-test               # OK / ERR на кожен компонент
python packaging/smoke.py dist/dev-toolkit   # self-test + 12 с роботи вікна без дисплея
```

## Тести і CI

```bash
pip install pytest
python -m pytest -q tests
```

Понад 100 тестів без заліза перевіряють:
- формати ESP (таблиця розділів, NVS, eFuse, core dump), SVD, RTT, ITM/SWO, UF2, MCUmgr (SMP), CRC, COBS/SLIP/HDLC;
- протоколи за схемою «симулятор → декодер»: CRSF, MAVLink, MSP, SBUS, iBUS, SmartPort, Modbus, SLCAN, NMEA;
- розшифровку падінь, MQTT-брокер, ESP OTA на фальшивому пристрої, калькулятори з некоректним введенням;
- відкриття всіх сторінок інтерфейсу.

GitHub Actions (`.github/workflows/ci.yml`) на кожен push:
1. запускає тести на Linux, Windows і macOS;
2. збирає програму під кожну ОС і перевіряє її через `packaging/smoke.py`;
3. пакує AppImage, .deb, tar.gz, інсталятор і zip для Windows, .dmg;
4. публікує пакети в Releases: push у `main` оновлює пререліз `nightly`, тег `vX.Y.Z` створює стабільний реліз.

**Як випустити версію:** змініть `VERSION` у `core/version.py`, закомітьте, потім `git tag v1.2.0 && git push origin v1.2.0`.

## Діагностика проблем

- **Застосунок закрився або показав помилку.** Непередбачені винятки не «вбивають» програму: показується вікно з помилкою, а подробиці записуються в `crash.log`.
- **Де лежать налаштування й логи:**
  - Linux: `~/.config/ssh-sftp-manager/` (профілі, налаштування, `crash.log`, історія метрик, знімки розміру збірок);
  - портативний режим: якщо поруч із програмою є файл `portable` або старі `ssh_sessions.json`, дані зберігаються в її папці.
- **`--self-test`** допомагає швидко перевірити програму на іншій машині.
- Повідомляючи про помилку, додайте `crash.log`, вивід `--self-test` і модель плати чи адаптера.

---

## Структура проєкту

```
main.py               точка входу, обробники аварій, --self-test
main.spec             конфігурація PyInstaller (onefile / onedir / .app)
packaging/            іконки, AppImage/.deb, інсталятор Windows, .dmg, smoke-перевірка збірки
tests/                автотести (pytest)
.github/workflows/    CI: тести й збірка під Linux / Windows / macOS, публікація в Releases
shell/                головне вікно, навігація, головний екран
core/                 тема, стилі, іконки розділів, спільні віджети, шляхи до даних
ssh/                  SSH-термінал, SFTP, systemd, GPIO, моніторинг і метрики
serial_tools/         Serial-монітор, графіки, декодери протоколів, розшифровка падінь,
  devtools/           калькулятори, CRC, кодування, розмір ELF
  sim/                симулятор пристроїв
firmware/             ESP32 (esptool, розділи, NVS, eFuse, core dump), STM32
flashers/             RP2040/UF2, AVR, MCUmgr (SMP), ESP OTA
debug/                pyOCD/OpenOCD, RTT, SVD, ITM
buses/                адаптери I2C/SPI, визначення датчиків, flashrom, sigrok, VCD
devices/              USB-пристрої, права, udev
iot/                  MQTT-клієнт і брокер, BLE, mDNS
projects/             сторінка «Збірка»
board_designer/       конструктор плат і бібліотека модулів
docs/screenshots/     скриншоти для README
```

---

## Стан перевірки на залізі

| Перевірено на реальному пристрої | Перевірено на імітаторах |
|---|---|
| ESP32-C3: визначення чипа, прошивка, розділи, NVS, eFuse, core dump | Bus Pirate, MCUmgr (Zephyr), ESP OTA, диск RP2040 UF2 |
| BLE-сканер на вбудованому адаптері | RTT / SVD / змінні (симульований таргет), SWO по TCP |
| MQTT-клієнт і вбудований брокер, mDNS | Логічний аналізатор (згенерований VCD), збірка Make-проєкту |

Підтримка ST-Link / J-Link, FT232H, CH341A, справжнього Bus Pirate, логічних аналізаторів, RP2040, AVR і nRF написана за документацією і пройшла тести на імітаторах, але на справжньому залізі ще не перевірялася. Якщо щось не працює з вашим пристроєм, створіть issue з `crash.log` і моделлю пристрою.

---

## Залежності

PyQt6 · PyQt6-Fluent-Widgets · paramiko · pyte · keyring · pyserial · esptool · esp-idf-nvs-partition-gen · esp-coredump · pyelftools · pyocd · pyftdi · smbus2 · paho-mqtt · bleak · zeroconf · cbor2 · openpyxl
