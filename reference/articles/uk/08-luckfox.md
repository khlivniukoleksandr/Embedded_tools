# Luckfox Pico: адреси, входи, налаштування
<!-- category: Одноплатні комп'ютери; tags: luckfox pico rv1103 rv1106 rockchip adb rndis maskrom luckfox-config; summary: Моделі, USB-мережа й ADB, режим прошивки та пастки стокових образів Luckfox Pico. -->

## Моделі
| Модель | Чип | ОЗП | Пам'ять | Мережа |
|---|---|---|---|---|
| Pico, Mini A | RV1103 | 64 МБ | microSD | — |
| Mini B | RV1103 | 64 МБ | SPI NAND 128 МБ | — |
| Plus | RV1103 | 64 МБ | SPI NAND 128 МБ | Ethernet |
| Pro / Max | RV1106G2 / G3 | 128 / 256 МБ | SPI NAND 256 МБ | Ethernet |
| Ultra (W) | RV1106G3 | 256 МБ | eMMC 8 ГБ | Ethernet (+ Wi-Fi 6) |

## Підключення по USB
- Плата — це USB-мережа (RNDIS) + ADB. Адреса плати: **172.32.0.93** (Buildroot), **172.32.0.70** (Ubuntu).
- ПК потрібна адреса в тій самій мережі, наприклад **172.32.0.100/24** (розділ «Linux-плати» налаштує сам).
- Входи: Buildroot — `root / luckfox`, Ubuntu — `pico / luckfox`. ADB — без пароля.
- Консоль UART2: 115200 8N1.

## Режим прошивки
Затиснути **BOOT** → підключити USB → відпустити. Або з працюючої плати: `reboot loader`.
Linux: `sudo upgrade_tool uf update.img`. Windows: SocToolKit + RK Driver Assistant.

## На платі
```
luckfox-config            # меню: UART/I2C/SPI/PWM, CSI, USB host/device
luckfox-config show       # розпіновка з позначкою * для ввімкненого
cat /etc/luckfox.cfg      # збережений стан (застосовується при старті)
date -s "2026-01-01 12:00"   # годинника з батарейкою немає
```

## Відомі пастки стокових образів
- SSH не стартує: бракує `libmd.so.0` — розділ «Linux-плати» виправляє.
- `/` і `/root` належать uid 1005 → вхід за ключем мовчки відхиляється (виправлення: `chown 0:0 / /root`).
- telnet без пароля на порту 23 — вимкніть.
- Камера (rkipc) резервує ~24 МБ ОЗП; RTSP: `rtsp://172.32.0.93/live/0`.

:::wizard ssh
