# Raspberry Pi: 40-pin header and config.txt
<!-- category: Single-board computers; tags: raspberry pi gpio pinout header config.txt overlay uart i2c spi; summary: The 40-pin header pinout, enabling interfaces in config.txt and handy commands. -->

## Pinout (Pi 2/3/4/5, Zero)
| Function | GPIO | Pin | Pin | GPIO | Function |
|---|---|---|---|---|---|
| 3.3 V | | 1 | 2 | | 5 V |
| I2C1 SDA | 2 | 3 | 4 | | 5 V |
| I2C1 SCL | 3 | 5 | 6 | | GND |
| 1-Wire (default) | 4 | 7 | 8 | 14 | UART TXD |
| GND | | 9 | 10 | 15 | UART RXD |
| | 17 | 11 | 12 | 18 | PWM0 / PCM CLK |
| | 27 | 13 | 14 | | GND |
| | 22 | 15 | 16 | 23 | |
| 3.3 V | | 17 | 18 | 24 | |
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

All GPIOs are **3.3 V and not 5 V tolerant**. Up to ~16 mA per pin.

:::pinout rpi-40


## config.txt
Bookworm and newer: `/boot/firmware/config.txt`; older: `/boot/config.txt`.
```
dtparam=i2c_arm=on        # I2C1 on GPIO2/3
dtparam=spi=on            # SPI0
enable_uart=1             # UART on GPIO14/15
dtoverlay=disable-bt      # Pi 3/4: full PL011 on GPIO14/15 instead of mini-UART
dtoverlay=w1-gpio         # 1-Wire on GPIO4
dtoverlay=pwm-2chan       # hardware PWM on GPIO18/19
```
Then `sudo reboot`. Serial console: `sudo raspi-config` → Interface → Serial.

## Handy
```
pinctrl                   # state of all pins (Pi 5 / Bookworm)
vcgencmd measure_temp
vcgencmd get_throttled    # 0x0 — power is fine; anything else — undervoltage/overheating
rpicam-hello --list-cameras
```
