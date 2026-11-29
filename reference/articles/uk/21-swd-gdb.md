# Налагодження: SWD, JTAG, OpenOCD, GDB
<!-- category: Налагодження; tags: swd jtag openocd gdb stlink jlink cmsis-dap debugprobe breakpoint hardfault cfsr debug налагодження; summary: Як під'єднати програматор, запустити OpenOCD і GDB, ставити точки зупину й знаходити причину HardFault. -->

## Сигнали
| Сигнал | SWD | JTAG |
|---|---|---|
| Дані | SWDIO | TMS (той самий пін), TDI, TDO |
| Такт | SWCLK | TCK (той самий пін) |
| Скидання | NRST | nTRST, nRESET |
| Трасування | SWO (на піні TDO) | — |
| Опорна напруга | VTref | VTref |

Мінімум для SWD — **SWDIO, SWCLK, GND**. Плюс VTref (програматор дізнається рівень логіки) і NRST — для підключення «під скиданням».
Роз'єми: ARM Cortex Debug 10-pin 1,27 мм, JTAG 20-pin 2,54 мм, Tag-Connect TC2030 (лише пади на платі).

## Програматори
| Програматор | Конфіг OpenOCD | Нотатки |
|---|---|---|
| ST-Link V2 / V3 | interface/stlink.cfg | дешевий, надійний для STM32 |
| J-Link | interface/jlink.cfg | швидкий, підтримує майже все |
| CMSIS-DAP, DAPLink, Pico debugprobe | interface/cmsis-dap.cfg | відкритий, будь-які Cortex-M |
| ESP-PROG (FT2232H) | interface/ftdi/esp32_devkitj_v1.cfg | JTAG для класичного ESP32 |
| ESP32-S3 / C3 вбудований | board/esp32s3-builtin.cfg | через той самий USB, без програматора |

## OpenOCD + GDB
Термінал 1 — сервер:
```
openocd -f interface/stlink.cfg -f target/stm32f1x.cfg
```
Термінал 2 — клієнт:
```gdb
arm-none-eabi-gdb build/fw.elf
target extended-remote :3333
monitor reset halt
load
break main
continue
```

## Команди GDB
| Команда | Що робить |
|---|---|
| `b file.c:42`, `b func` | точка зупину |
| `c`, `n`, `s`, `finish` | продовжити, наступний рядок, крок усередину, вийти з функції |
| `bt` | стек викликів |
| `p var`, `p/x var`, `p *arr@10` | значення, у hex, 10 елементів масиву |
| `x/16xw 0x20000000` | дамп 16 слів пам'яті |
| `info registers` | регістри процесора |
| `watch var` | зупинитися, коли змінна зміниться |
| `display var` | показувати після кожного кроку |
| `monitor reset halt` | скинути чип через OpenOCD |

## Причина HardFault (Cortex-M3/M4/M7)
1. `b HardFault_Handler`, дочекайтеся зупинки.
2. Регістри статусу: `p/x *(uint32_t*)0xE000ED28` — **CFSR** (причина), `0xE000ED2C` — HFSR, `0xE000ED38` — BFAR (адреса при BusFault).
3. Адреса інструкції, що впала, — у стековому кадрі: `p/x ((uint32_t*)$sp)[6]` (якщо використовувався MSP).
4. `info symbol <адреса>` або `addr2line -e fw.elf <адреса>` → функція й рядок.

| Біт CFSR | Що сталося |
|---|---|
| IACCVIOL / DACCVIOL | доступ до забороненої пам'яті (MPU) |
| PRECISERR (BFAR дійсний) | читання чи запис за неіснуючою адресою — часто NULL-вказівник + зсув |
| IMPRECISERR | те саме, але адреса невідома (буферизований запис) |
| UNDEFINSTR | невідома інструкція — пошкоджений стек або вказівник на функцію |
| INVSTATE | перехід за адресою з нульовим молодшим бітом (не Thumb) |
| UNALIGNED / DIVBYZERO | невирівняний доступ / ділення на нуль (якщо перевірку ввімкнено) |

> [!TIP]
> Serial-монітор цього застосунку сам знаходить HardFault і Guru Meditation у лозі й за ELF-файлом показує функцію та рядок — часто GDB навіть не потрібен.

## Якщо не підключається
- Перевірте VTref і спільну землю; знизьте частоту: `-c "adapter speed 1000"`.
- Прошивка вимкнула піни SWD або заснула → підключення під скиданням: `-c "reset_config srst_only connect_assert_srst"`.
- Захист від читання (RDP Level 1) — допоможе лише повне стирання, дивіться [STM32](article:06-stm32).
