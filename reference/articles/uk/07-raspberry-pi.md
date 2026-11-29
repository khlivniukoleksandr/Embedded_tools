# Raspberry Pi: 40-пінова гребінка і config.txt
<!-- category: Одноплатні комп'ютери; tags: raspberry pi gpio pinout header config.txt overlay uart i2c spi; summary: Розпіновка 40-пінової гребінки, увімкнення інтерфейсів у config.txt і корисні команди. -->

## Розпіновка (Pi 2/3/4/5, Zero)
| Функція | GPIO | Пін | Пін | GPIO | Функція |
|---|---|---|---|---|---|
| 3,3 В | | 1 | 2 | | 5 В |
| I2C1 SDA | 2 | 3 | 4 | | 5 В |
| I2C1 SCL | 3 | 5 | 6 | | GND |
| 1-Wire (типово) | 4 | 7 | 8 | 14 | UART TXD |
| GND | | 9 | 10 | 15 | UART RXD |
| | 17 | 11 | 12 | 18 | PWM0 / PCM CLK |
| | 27 | 13 | 14 | | GND |
| | 22 | 15 | 16 | 23 | |
| 3,3 В | | 17 | 18 | 24 | |
| SPI0 MOSI | 10 | 19 | 20 | | GND |
| SPI0 MISO | 9 | 21 | 22 | 25 | |
| SPI0 SCLK | 11 | 23 | 24 | 8 | SPI0 CE0 |
| GND | | 25 | 26 | 7 | SPI0 CE1 |
| ID EEPROM SDA | 0 | 27 | 28 | 1 | ID EEPROM SCL |
| | 5 | 29 | 30 | | GND |
| | 6 | 31 | 32 | 12 | PWM0 |
| PWM1 | 13 | 33 | 34 | | GND |
| SPI1 MISO | 19 | 35 | 36 | 16 | SPI1 CE2 |
| | 26 | 37 | 38 | 20 | SPI1 MOSI |
| GND | | 39 | 40 | 21 | SPI1 SCLK |

Усі GPIO — **3,3 В, не толерантні до 5 В**. Струм на пін — до ~16 мА.

:::pinout rpi-40


## config.txt
Bookworm і новіші: `/boot/firmware/config.txt`; старіші: `/boot/config.txt`.
```
dtparam=i2c_arm=on        # I2C1 на GPIO2/3
dtparam=spi=on            # SPI0
enable_uart=1             # UART на GPIO14/15
dtoverlay=disable-bt      # Pi 3/4: повноцінний PL011 на GPIO14/15 замість mini-UART
dtoverlay=w1-gpio         # 1-Wire на GPIO4
dtoverlay=pwm-2chan       # апаратний ШІМ на GPIO18/19
```
Після змін — `sudo reboot`. Консоль на UART: `sudo raspi-config` → Interface → Serial.

## Корисне
```
pinctrl                   # стан усіх пінів (Pi 5 / Bookworm)
vcgencmd measure_temp
vcgencmd get_throttled    # 0x0 — живлення в нормі; інше — просідання/перегрів
rpicam-hello --list-cameras
```
