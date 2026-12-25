"""Покрокові майстри «Що робити, якщо…»: відповідаєте на запитання — отримуєте ймовірну причину й що зробити.

Вузол-запитання: {"q": текст, "hint": підказка, "a": [(відповідь, наступний вузол)]}.
Вузол-висновок: {"cause": причина, "fix": markdown, "see": [id статей]}.
Шлях кодується в посиланні: ts:<майстер>/<вузол>,<вузол>,… — тож «Назад» і крок назад працюють без стану."""
import html

from core.i18n import _T
from . import render

WIZARDS = {
    "flash": {
        "title": _T("Плата не прошивається"),
        "icon": "⚡",
        "summary": _T("esptool, STM32CubeProgrammer, avrdude або UF2 видають помилку чи нічого не відбувається."),
        "start": "chip",
        "nodes": {
            "chip": {"q": _T("Що за плата?"), "a": [
                ("ESP32 / ESP8266", "esp_port"), ("STM32", "stm_how"), ("Arduino (AVR)", "avr_err"),
                ("Raspberry Pi Pico (RP2040)", "pico"), (_T("Luckfox / Rockchip"), "rk")]},
            # ---- ESP
            "esp_port": {"q": _T("Порт /dev/ttyUSB* або /dev/ttyACM* з'являється, коли підключаєте плату?"),
                         "hint": _T("Перевірте: ls /dev/tty{USB,ACM}* або вкладку «USB-пристрої»."),
                         "a": [(_T("Так"), "esp_err"), (_T("Ні"), "noport_cable")]},
            "esp_err": {"q": _T("Що пише esptool?"), "a": [
                ("Failed to connect / Timed out waiting for packet header", "esp_boot"),
                ("Permission denied / could not open port", "perm"),
                ("A fatal error … (invalid head of packet / corrupted)", "esp_speed"),
                (_T("Прошилось, але плата не стартує"), "esp_nostart")]},
            "esp_boot": {"q": _T("Пробували вручну: затиснути BOOT, натиснути й відпустити EN, тоді відпустити BOOT?"),
                         "a": [(_T("Так, не допомагає"), "esp_straps"), (_T("Ні"), "esp_manual")]},
            "esp_manual": {"cause": _T("Плата не входить у режим завантажувача автоматично."),
                           "fix": _T("Автоматичний вхід працює через DTR/RTS і два транзистори. На дешевих платах він "
                                     "часто не встигає.\n\n1. Затисніть **BOOT** (GPIO0).\n2. Коротко натисніть **EN**.\n"
                                     "3. Запустіть прошивку і відпустіть BOOT, коли з'явиться `Connecting...`.\n\n"
                                     "> [!TIP]\n> Постійне рішення — конденсатор 1…10 мкФ між EN і GND: він затримує "
                                     "старт, і автоматика встигає."),
                           "see": ["05-esp32"]},
            "esp_straps": {"q": _T("До GPIO0, GPIO2, GPIO12 або GPIO15 щось під'єднано?"),
                           "a": [(_T("Так"), "esp_strap_fix"), (_T("Ні / не знаю"), "esp_power")]},
            "esp_strap_fix": {"cause": _T("Strapping-піни тягнуть не в той рівень під час старту."),
                              "fix": _T("- **GPIO0** має бути низьким під час старту (режим прошивки).\n"
                                        "- **GPIO2** — низький або вільний.\n"
                                        "- **GPIO12** високий → flash 1,8 В і плата не стартує взагалі.\n"
                                        "- **GPIO15** керує логом ROM.\n\nВід'єднайте периферію від цих пінів на час "
                                        "прошивки або перенесіть її на інші GPIO."),
                              "see": ["05-esp32"]},
            "esp_power": {"cause": _T("Ймовірно, просідає живлення або поганий кабель / USB-UART."),
                          "fix": _T("- Спробуйте інший **кабель** (короткий, з даними) і інший USB-порт, без хаба.\n"
                                    "- Зменште швидкість: `esptool.py --baud 115200 ...`.\n"
                                    "- Від'єднайте всі навантаження (сервоприводи, LED-стрічки).\n"
                                    "- Подивіться в Serial-монітор на 115200 під час натискання EN — якщо там "
                                    "`brownout detector was triggered`, проблема в живленні."),
                          "see": ["05-esp32", "23-power"]},
            "esp_speed": {"cause": _T("Помилки передачі на високій швидкості."),
                          "fix": _T("Знизьте швидкість прошивки до 115200 або 230400 (`--baud 115200`), спробуйте "
                                    "коротший кабель. На CH340 старих ревізій швидкості понад 921600 нестабільні."),
                          "see": ["05-esp32", "01-uart"]},
            "esp_nostart": {"q": _T("Що видно в Serial-моніторі на 115200 після натискання EN?"), "a": [
                ("rst:0x10 / ets_main.c / boot loop", "esp_bootloop"),
                ("Brownout detector was triggered", "esp_brownout"),
                (_T("Нічого"), "esp_silent")]},
            "esp_bootloop": {"cause": _T("Прошивка падає одразу після старту або неправильний розмір / режим flash."),
                             "fix": _T("- Перевірте `Flash mode` (DIO/QIO) і `Flash size` у налаштуваннях збірки.\n"
                                       "- Зітріть flash повністю: `esptool.py erase_flash`, потім прошийте знову.\n"
                                       "- Якщо в лозі `Guru Meditation` — декодуйте backtrace (idf.py monitor або "
                                       "ESP Exception Decoder)."),
                             "see": ["05-esp32"]},
            "esp_brownout": {"cause": _T("Не вистачає струму на живленні — Wi-Fi на старті бере до 500 мА піково."),
                             "fix": _T("Живіть плату від нормального джерела 5 В / 1 А, додайте 100…470 мкФ біля "
                                       "стабілізатора 3,3 В, не живіть сервоприводи й моторчики від 3V3 плати."),
                             "see": ["23-power"]},
            "esp_silent": {"cause": _T("Монітор на іншій швидкості або програма не пише в UART0."),
                           "fix": _T("ROM пише на 115200 бод, а програма — на швидкості з `Serial.begin()`. "
                                     "На ESP32-S3/C3 з USB-CDC вивід може йти в USB, а не в UART: увімкніть "
                                     "`USB CDC On Boot`."),
                           "see": ["05-esp32", "01-uart"]},
            # ---- спільне
            "perm": {"cause": _T("Немає доступу до порту або його тримає інша програма."),
                     "fix": _T("```bash\nsudo usermod -aG dialout $USER   # потім вийти з сеансу й увійти знову\n"
                               "lsof /dev/ttyUSB0                  # хто тримає порт\n```\n\nЗакрийте Serial-монітор "
                               "(і в цій програмі теж) перед прошивкою. На Ubuntu пакет `brltty` іноді захоплює CH340 — "
                               "видаліть його."),
                     "see": ["11-linux", "18-usb"]},
            "noport_cable": {"q": _T("Інший кабель пробували? Багато кабелів — лише для зарядки."),
                             "a": [(_T("Так, теж немає"), "noport_dmesg"), (_T("Ні"), "noport_cable_fix")]},
            "noport_cable_fix": {"cause": _T("Кабель без ліній даних."),
                                 "fix": _T("Візьміть кабель, яким точно передавали файли з телефона. Перевірте в "
                                           "`dmesg -w`: при підключенні мають з'явитися рядки `New USB device`."),
                                 "see": ["18-usb"]},
            "noport_dmesg": {"q": _T("Що показує `sudo dmesg -w` при підключенні?"), "a": [
                (_T("Нічого"), "noport_dead"), ("New USB device … ch341 / cp210x / ftdi", "noport_driver"),
                ("device descriptor read/64, error -71", "noport_power")]},
            "noport_dead": {"cause": _T("Плата не з'являється на USB взагалі — живлення, роз'єм або USB-UART міст."),
                            "fix": _T("- Чи світиться світлодіод живлення?\n- Спробуйте інший порт ПК, без хаба.\n"
                                      "- Перевірте 5 В на піні VIN/5V тестером.\n- Якщо міст згорів, можна шити через "
                                      "окремий USB-UART адаптер на TX/RX + GND (і ручний вхід у завантажувач)."),
                            "see": ["18-usb", "01-uart"]},
            "noport_driver": {"cause": _T("Пристрій видно, але порт не створюється або одразу зникає."),
                              "fix": _T("Найчастіше це `brltty`, який забирає CH340: `sudo apt remove brltty`. "
                                        "Перевірте `ls /dev/ttyUSB*` знову після перепідключення."),
                              "see": ["18-usb", "11-linux"]},
            "noport_power": {"cause": _T("Помилки обміну на USB — поганий контакт, кабель або нестача живлення."),
                             "fix": _T("Замініть кабель, приберіть хаби й подовжувачі, від'єднайте навантаження від "
                                       "плати. Для Pico / STM32 з рідним USB — переконайтесь, що прошивка не вимикає USB."),
                             "see": ["18-usb"]},
            # ---- STM32
            "stm_how": {"q": _T("Чим прошиваєте?"), "a": [
                (_T("ST-Link / SWD"), "stm_swd"), (_T("USB-UART (вбудований загрузчик)"), "stm_uart"),
                (_T("USB DFU"), "stm_dfu")]},
            "stm_swd": {"q": _T("Що пише програматор?"), "a": [
                ("No target / Unable to connect / Target voltage 0V", "stm_swd_wire"),
                (_T("Підключається, але потім губить зв'язок / після прошивки вже не бачить"), "stm_swd_disabled"),
                ("Read out protection / Flash locked", "stm_rdp")]},
            "stm_swd_wire": {"cause": _T("Немає фізичного зв'язку SWD або плата не живиться."),
                             "fix": _T("- Мінімум 4 дроти: **SWDIO, SWCLK, GND, 3V3** (3V3 — щоб програматор бачив "
                                       "напругу цілі).\n- Дроти до 15–20 см.\n- Знизьте частоту SWD до 100…480 кГц.\n"
                                       "- На китайських ST-Link V2 розпіновка на корпусі часто не збігається з "
                                       "реальною — перевірте тестером."),
                             "see": ["06-stm32", "21-swd-gdb"]},
            "stm_swd_disabled": {"cause": _T("Прошивка перепризначила PA13/PA14 або присипляє чип — SWD вимикається."),
                                 "fix": _T("Підключайтесь із затиснутим RESET: у CubeProgrammer режим **Under reset** "
                                           "(`mode=UR`), у OpenOCD — `reset_config srst_only connect_assert_srst`. "
                                           "Або затисніть BOOT0=1 і перезавантажте — тоді користувацька програма не "
                                           "стартує, і SWD вільний.\n\nУ CubeMX: *SYS → Debug: Serial Wire*."),
                                 "see": ["06-stm32", "21-swd-gdb"]},
            "stm_rdp": {"cause": _T("Увімкнено захист від читання (RDP)."),
                        "fix": _T("Зняття RDP Level 1 → 0 стирає всю flash:\n\n"
                                  "```bash\nSTM32_Programmer_CLI -c port=SWD mode=UR -ob RDP=0xAA\n```\n\n"
                                  "> [!DANGER]\n> RDP Level 2 незворотний — чип більше не прошити через SWD."),
                        "see": ["06-stm32"]},
            "stm_uart": {"q": _T("BOOT0 = 1 під час скидання і TX/RX під'єднані до PA9/PA10?"),
                         "a": [(_T("Так"), "stm_uart_more"), (_T("Ні / не впевнений"), "stm_uart_boot")]},
            "stm_uart_boot": {"cause": _T("Чип не в режимі системного загрузчика."),
                              "fix": _T("BOOT0 → 3V3 (на Blue Pill — перемичка BOOT0 в положення 1), натисніть "
                                        "RESET. TX адаптера → **PA10**, RX адаптера → **PA9**, плюс GND. Після "
                                        "прошивки поверніть BOOT0 = 0."),
                              "see": ["06-stm32"]},
            "stm_uart_more": {"cause": _T("Загрузчик не відповідає на 0x7F — перевірте парність і лінії."),
                              "fix": _T("Загрузчик працює з парністю **Even** (8E1). `stm32flash` налаштовує її сам. "
                                        "Перевірте, що адаптер 3,3 В, і що на PA9/PA10 нічого більше не висить."),
                              "see": ["06-stm32", "01-uart"]},
            "stm_dfu": {"cause": _T("DFU є не на всіх STM32 (немає на F103) або чип не в режимі DFU."),
                        "fix": _T("Перевірте `lsusb` — має бути `0483:df11 STM Device in DFU Mode`. На F103 "
                                  "(Blue Pill) вбудованого DFU немає — потрібен STM32duino-bootloader або ST-Link."),
                        "see": ["06-stm32", "18-usb"]},
            # ---- AVR
            "avr_err": {"q": _T("Що пише avrdude?"), "a": [
                ("stk500_recv(): programmer is not responding / not in sync", "avr_sync"),
                ("Device signature = 0x000000 / invalid", "avr_sig"),
                ("Permission denied", "perm")]},
            "avr_sync": {"cause": _T("Загрузчик не відповідає: не той тип плати / загрузчик, зайняті D0/D1 або не "
                                     "спрацював скид."),
                         "fix": _T("- Для клонів Nano оберіть **ATmega328P (Old Bootloader)** — швидкість 57600.\n"
                                   "- Від'єднайте все від D0/D1.\n- Натисніть RESET у момент `Uploading...`.\n"
                                   "- Якщо загрузчика немає — прошийте його через ISP."),
                         "see": ["25-avr-arduino"]},
            "avr_sig": {"cause": _T("ISP не бачить чип: проводка, живлення або занадто висока частота ISP."),
                        "fix": _T("Перевірте MISO/MOSI/SCK/RESET і живлення цілі. Додайте `-B 32` (повільніший ISP) — "
                                  "це рятує чипи з ф'юзами на повільний такт."),
                        "see": ["25-avr-arduino"]},
            # ---- Pico
            "pico": {"q": _T("Коли тримаєте BOOTSEL і підключаєте USB, з'являється диск RPI-RP2?"),
                     "a": [(_T("Так"), "pico_disk"), (_T("Ні"), "noport_cable")]},
            "pico_disk": {"cause": _T("Загрузчик працює — проблема у файлі прошивки або в коді."),
                          "fix": _T("Скопіюйте `.uf2` на диск — він сам відмонтується і плата перезапуститься. Якщо "
                                    "після цього тиша — перевірте, що збирали для правильної плати (`PICO_BOARD=pico_w` "
                                    "для Pico W) і що stdio увімкнене на USB (`pico_enable_stdio_usb`)."),
                          "see": ["24-rp2040"]},
            # ---- Rockchip
            "rk": {"cause": _T("Rockchip прошивається через Maskrom / Loader і upgrade_tool або rkdeveloptool."),
                   "fix": _T("- Затисніть **BOOT** і підключіть USB — у `lsusb` має бути `2207:110c` (Maskrom).\n"
                             "- Потрібні правила udev або sudo.\n- Для Luckfox Pico — образ саме під вашу модель і тип "
                             "пам'яті (SPI NAND / eMMC / SD)."),
                   "see": ["08-luckfox", "28-embedded-linux"]},
        },
    },
    "i2c": {
        "title": _T("I2C нічого не бачить"),
        "icon": "🔗",
        "summary": _T("i2cdetect або сканер не знаходить пристрій, читання повертає помилки."),
        "start": "scan",
        "nodes": {
            "scan": {"q": _T("Що показує сканер (i2cdetect -y 1 або I2C Scanner)?"), "a": [
                (_T("Жодної адреси"), "pullups"), (_T("Усі адреси зайняті / «UU» або сміття"), "sda_low"),
                (_T("Адреса є, але не та, що в бібліотеці"), "addr"), (_T("Сканер зависає"), "hang")]},
            "pullups": {"q": _T("На SDA і SCL є підтяжки до 3,3 В (1…10 кОм)? Модулі часто мають свої."),
                        "hint": _T("Тестером: між SDA і 3V3 при вимкненому живленні має бути кілька кОм."),
                        "a": [(_T("Є"), "wiring"), (_T("Немає / не знаю"), "pullups_fix")]},
            "pullups_fix": {"cause": _T("Без підтяжок лінії I2C не можуть піднятися в 1."),
                            "fix": _T("Поставте 4,7 кОм від SDA і від SCL до 3,3 В (для 400 кГц і довших дротів — "
                                      "2,2 кОм). Внутрішніх підтяжок МК (30…50 кОм) зазвичай замало.\n\n"
                                      ":::calc i2c"),
                            "see": ["02-i2c"]},
            "wiring": {"q": _T("SDA ↔ SDA, SCL ↔ SCL, спільний GND і живлення модуля є?"),
                       "a": [(_T("Так, усе перевірено"), "pins"), (_T("Не впевнений"), "wiring_fix")]},
            "wiring_fix": {"cause": _T("Помилка в проводці — найчастіша причина."),
                           "fix": _T("I2C не перехресний (на відміну від UART): SDA → SDA, SCL → SCL. Перевірте "
                                     "спільну землю і живлення модуля тестером. Дроти — до 20…30 см."),
                           "see": ["02-i2c"]},
            "pins": {"q": _T("Яка плата?"), "a": [("ESP32", "pins_esp"), ("Raspberry Pi / Linux", "pins_pi"),
                                                  ("STM32 / Arduino / Pico", "pins_other")]},
            "pins_esp": {"cause": _T("Не ті піни або не викликано Wire.begin з потрібними пінами."),
                         "fix": _T("Типово SDA = **GPIO21**, SCL = **GPIO22**. Для інших: `Wire.begin(SDA, SCL)`. "
                                   "Не використовуйте GPIO34…39 — це лише входи.\n\n:::pinout esp32-devkit"),
                         "see": ["05-esp32", "02-i2c"]},
            "pins_pi": {"cause": _T("I2C не увімкнено або не та шина."),
                        "fix": _T("```bash\nsudo raspi-config nonint do_i2c 0\nls /dev/i2c-*\ni2cdetect -y 1\n```\n\n"
                                  "На Pi шина 1 — піни 3 (SDA) і 5 (SCL).\n\n:::pinout rpi-40"),
                        "see": ["07-raspberry-pi", "02-i2c"]},
            "pins_other": {"cause": _T("Перевірте, що використовуєте апаратні піни I2C саме тієї шини."),
                           "fix": _T("- Arduino Nano/Uno: SDA = A4, SCL = A5.\n- Blue Pill: I2C1 — PB7/PB6.\n"
                                     "- Pico: будь-яка пара GPx/GPx+1 з однієї шини, `I2C(0, sda=Pin(0), scl=Pin(1))`."),
                           "see": ["24-rp2040", "06-stm32", "02-i2c"]},
            "sda_low": {"cause": _T("Шину тримає в 0 (зависший пристрій) або немає GND."),
                        "fix": _T("Виміряйте напругу на SDA/SCL у спокої — має бути ≈ 3,3 В. Якщо SDA = 0: вимкніть "
                                  "живлення всієї схеми (не лише МК) — пристрій завис посеред передачі. Програмно — "
                                  "9 імпульсів на SCL перед ініціалізацією."),
                        "see": ["02-i2c"]},
            "addr": {"cause": _T("Бібліотека чекає 8-бітну адресу або іншу перемичку адреси."),
                     "fix": _T("i2cdetect показує 7-бітну адресу (0x3C). Деякі даташити пишуть 8-бітну (0x78 = 0x3C << 1). "
                               "Також перевірте піни ADDR/A0 на модулі — вони змінюють адресу."),
                     "see": ["02-i2c"]},
            "hang": {"cause": _T("Сканер чекає на SCL, який хтось тримає (clock stretching) або коротке замикання."),
                     "fix": _T("Від'єднайте модулі по одному, щоб знайти винуватця. Перевірте, що лінії не замкнені "
                               "на GND. На Raspberry Pi зависання зі старими ядрами — через clock stretching (BNO055)."),
                     "see": ["02-i2c"]},
        },
    },
    "serial": {
        "title": _T("Serial: тиша або «сміття»"),
        "icon": "🔌",
        "summary": _T("Порт відкривається, але в моніторі нічого немає або незрозумілі символи."),
        "start": "what",
        "nodes": {
            "what": {"q": _T("Що бачите?"), "a": [(_T("Незрозумілі символи"), "baud"), (_T("Нічого"), "silent"),
                                                (_T("Порт не відкривається"), "perm")]},
            "baud": {"cause": _T("Не збігається швидкість (або частота кварцу)."),
                     "fix": _T("Спробуйте 115200, 9600, 74880 (ROM ESP8266), 1500000 (Rockchip). Якщо швидкість "
                               "точно правильна, а сміття є — частота кварцу в прошивці не та, що на платі "
                               "(8 vs 16 МГц для AVR/STM32).\n\n:::calc uart"),
                     "see": ["01-uart"]},
            "silent": {"q": _T("Це окремий USB-UART адаптер на TX/RX плати?"),
                       "a": [(_T("Так"), "cross"), (_T("Ні, USB плати"), "silent_usb")]},
            "cross": {"cause": _T("TX і RX треба перехрестити, і потрібна спільна земля."),
                      "fix": _T("TX адаптера → **RX** плати, RX адаптера → **TX** плати, GND → GND. Перевірте, що "
                                "рівні збігаються (3,3 В vs 5 В)."),
                      "see": ["01-uart", "10-logic-levels"]},
            "silent_usb": {"cause": _T("Програма пише в інший UART / USB-CDC або плата в скиданні через DTR."),
                           "fix": _T("- Натисніть RESET при відкритому моніторі.\n- ESP32-S3/C3: увімкніть "
                                     "`USB CDC On Boot`.\n- Pico: `pico_enable_stdio_usb(... 1)`.\n- Деякі монітори "
                                     "тримають DTR/RTS і плата висить у скиданні — вимкніть їх."),
                           "see": ["01-uart", "05-esp32", "24-rp2040"]},
        },
    },
    "ssh": {
        "title": _T("Не вдається підключитися по SSH"),
        "icon": "🔐",
        "summary": _T("Connection refused, timeout або відмова в паролі для одноплатника."),
        "start": "err",
        "nodes": {
            "err": {"q": _T("Яка помилка?"), "a": [
                ("Connection timed out / No route to host", "ping"), ("Connection refused", "refused"),
                ("Permission denied", "auth"), ("Host key verification failed", "hostkey")]},
            "ping": {"q": _T("Пристрій відповідає на ping?"), "a": [(_T("Так"), "refused"), (_T("Ні"), "net")]},
            "net": {"cause": _T("Пристрій недосяжний по мережі: інша підмережа, не той IP або мережа не піднялась."),
                    "fix": _T("- Знайдіть IP: вкладка «Сканер мережі», роутер, або `arp -a`.\n- Для USB-мережі "
                              "(Luckfox, Pi Zero) задайте ПК адресу в тій самій підмережі, напр. 172.32.0.100/16.\n"
                              "- Перевірте кабель / Wi-Fi і консоль по UART, якщо є."),
                    "see": ["13-network", "08-luckfox"]},
            "refused": {"cause": _T("Сервер SSH не запущений або слухає інший порт."),
                        "fix": _T("Через UART / ADB: `ps | grep -i ssh`, `netstat -tlnp`. На Raspberry Pi OS SSH "
                                  "вмикається файлом `ssh` на boot-розділі. Luckfox стоковий: SSH на 22, логін root."),
                        "see": ["08-luckfox", "07-raspberry-pi"]},
            "auth": {"cause": _T("Невірний логін / пароль або вхід root по паролю заборонено."),
                     "fix": _T("Перевірте користувача (pi, root, luckfox…). Якщо root заборонено: "
                               "`PermitRootLogin yes` у `/etc/ssh/sshd_config` або вхід ключем."),
                     "see": ["11-linux"]},
            "hostkey": {"cause": _T("Пристрій перепрошили — у нього новий ключ, а ПК пам'ятає старий."),
                        "fix": _T("```bash\nssh-keygen -R <ip>\n```\n\nПотім підключіться знову і підтвердіть новий ключ."),
                        "see": ["11-linux"]},
        },
    },
}
WIZARDS["serial"]["nodes"]["perm"] = WIZARDS["flash"]["nodes"]["perm"]


def node(wid, nid):
    w = WIZARDS.get(wid)
    return w["nodes"].get(nid) if w else None


def parse_url(u):
    """'ts:flash/chip,esp_port' → ('flash', ['chip', 'esp_port']). Невідоме відкидається."""
    rest = u.split(":", 1)[1] if ":" in u else u
    wid, _s, path = rest.partition("/")
    w = WIZARDS.get(wid)
    if not w:
        return None, []
    ids = [x for x in path.split(",") if x] or [w["start"]]
    ok = [ids[0]] if ids[0] in w["nodes"] else [w["start"]]
    for nid in ids[1:]:
        prev = w["nodes"][ok[-1]]
        if any(nxt == nid for _a, nxt in prev.get("a", [])):
            ok.append(nid)
        else:
            break
    return wid, ok


def url(wid, path):
    return f"ts:{wid}/{','.join(path)}"


def render_wizard(wid, path, t, articles, mono="monospace"):
    """→ html сторінки майстра на поточному кроці."""
    w = WIZARDS[wid]
    titles = {a.id: a for a in articles}
    a_style = f'style="color:{t["accent"]}; text-decoration:none;"'
    out = [f'<p style="margin-bottom:2px;"><span style="color:{t["accent"]}; font-size:small; font-weight:600;">'
           f'🩺 {_T("ЩО РОБИТИ, ЯКЩО…")}</span></p>'
           f'<h1 style="color:{t["heading"]}; font-size:22pt; font-weight:700; margin-top:0px; margin-bottom:4px;">'
           f'{w["icon"]} {html.escape(w["title"])}</h1>'
           f'<p style="color:{t["muted"]}; margin-top:0px;">{html.escape(w["summary"])}</p>'
           f'<hr style="background-color:{t["border"]};">']
    # пройдені кроки
    for k, nid in enumerate(path[:-1]):
        n = w["nodes"][nid]
        ans = next((a for a, nxt in n["a"] if nxt == path[k + 1]), "")
        out.append(f'<p style="margin:2px 0px; color:{t["muted"]};">{k + 1}. {render.inline(n["q"], t, mono)} '
                   f'&nbsp;→&nbsp; <b style="color:{t["text"]};">{html.escape(ans)}</b> &nbsp;'
                   f'<a href="{url(wid, path[:k + 1])}" {a_style}><small>{_T("змінити")}</small></a></p>')
    cur = w["nodes"][path[-1]]
    codes = []
    if "q" in cur:
        out.append(f'<h2 style="color:{t["heading"]}; font-size:15pt; margin-top:14px; margin-bottom:4px;">'
                   f'{len(path)}. {render.inline(cur["q"], t, mono)}</h2>')
        if cur.get("hint"):
            out.append(f'<p style="color:{t["muted"]}; margin-top:0px;">💡 {render.inline(cur["hint"], t, mono)}</p>')
        rows = "".join(
            f'<tr><td bgcolor="{t["card"]}" style="padding:10px 14px;">'
            f'<a href="{url(wid, path + [nxt])}" {a_style}><b>▸ {html.escape(ans)}</b></a></td></tr>'
            for ans, nxt in cur["a"])
        out.append(f'<table width="100%" cellspacing="6" cellpadding="0">{rows}</table>')
    else:
        out.append(render._callout([f"[!NOTE] {_T('Ймовірна причина')}", cur["cause"]], t, mono))
        body, codes = render.render_body(cur["fix"], t, mono)
        out.append(body)
        see = [titles[x] for x in cur.get("see", []) if x in titles]
        if see:
            out.append(f'<p style="color:{t["muted"]}; font-size:small; font-weight:600; margin-top:14px;">'
                       f'{_T("ДОКЛАДНІШЕ")}</p><p>' + " &nbsp;·&nbsp; ".join(
                           f'{render.category_icon(a.category)} <a href="article:{a.id}" {a_style}>'
                           f'{html.escape(a.title)}</a>' for a in see) + "</p>")
    out.append(f'<p style="margin-top:18px;">'
               + (f'<a href="{url(wid, path[:-1])}" {a_style}>← {_T("Крок назад")}</a> &nbsp;&nbsp; '
                  if len(path) > 1 else "")
               + f'<a href="ts:{wid}" {a_style}>↺ {_T("Почати спочатку")}</a> &nbsp;&nbsp; '
                 f'<a href="ts:" {a_style}>🩺 {_T("Усі майстри")}</a></p>')
    return "".join(out), codes


def render_index(t):
    a_style = f'style="color:{t["accent"]}; text-decoration:none;"'
    cells = [f'<td width="50%" bgcolor="{t["card"]}" valign="top" style="padding:12px 14px;">'
             f'<a href="ts:{wid}" {a_style}><b style="font-size:11.5pt;">{w["icon"]} {html.escape(w["title"])}</b></a>'
             f'<br><span style="color:{t["text"]};">{html.escape(w["summary"])}</span></td>'
             for wid, w in WIZARDS.items()]
    if len(cells) % 2:
        cells.append('<td width="50%"></td>')
    rows = "".join("<tr>" + "".join(cells[k:k + 2]) + "</tr>" for k in range(0, len(cells), 2))
    return (f'<h2 style="color:{t["heading"]}; margin-top:20px; margin-bottom:2px; font-size:15pt;">'
            f'🩺 {_T("Що робити, якщо…")}</h2>'
            f'<p style="color:{t["muted"]}; margin-top:0px;">'
            f'{_T("Покрокові майстри: відповідаєте на кілька запитань — отримуєте ймовірну причину і що зробити.")}</p>'
            f'<table width="100%" cellspacing="8" cellpadding="0">{rows}</table>')


def lint():
    """Перевірка зв'язності: кожен перехід веде до існуючого вузла, з початку досяжні всі вузли."""
    errs = []
    for wid, w in WIZARDS.items():
        seen, stack = set(), [w["start"]]
        while stack:
            nid = stack.pop()
            if nid in seen:
                continue
            seen.add(nid)
            n = w["nodes"].get(nid)
            if not n:
                errs.append(f"{wid}: немає вузла {nid}")
                continue
            if "q" in n:
                stack += [nxt for _a, nxt in n["a"]]
            elif not n.get("cause"):
                errs.append(f"{wid}/{nid}: ні запитання, ні причини")
        errs += [f"{wid}: недосяжний {x}" for x in set(w["nodes"]) - seen]
    return errs
