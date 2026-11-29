# Embedded Linux: GPIO, device tree, Buildroot
<!-- category: Embedded Linux; tags: linux gpio libgpiod gpiod gpioset device tree dts overlay оверлей sysfs iio buildroot yocto u-boot i2c-dev spidev; summary: GPIO через libgpiod, де шукати інтерфейси в /dev і /sys, device tree й оверлеї, Buildroot проти Yocto й ланцюжок завантаження. -->

## GPIO: libgpiod замість sysfs
Інтерфейс `/sys/class/gpio` застарів (на нових ядрах номери ще й «зсунуті»). Використовуйте **libgpiod**:
```
gpiodetect
gpioinfo gpiochip0
gpioset gpiochip0 17=1
gpioget gpiochip0 27
gpiomon gpiochip0 27
```
- Це синтаксис **libgpiod 1.x**. У **2.x**: `gpioset -c gpiochip0 17=1` (лінія тримається, доки команда працює), `gpioget -c gpiochip0 27`, або за ім'ям лінії: `gpioset GPIO17=1`. Версію покаже `gpioset --version`.
- Python: пакет `gpiod` (офіційні біндинги), на Raspberry Pi — ще й `gpiozero`.

## Інтерфейси в /dev і /sys
| Що | Де шукати |
|---|---|
| UART | `/dev/ttyS*`, `/dev/ttyAMA*` (Pi), `/dev/ttyFIQ0` (консоль Rockchip) |
| I2C | `/dev/i2c-N` (модуль `i2c-dev`); `i2cdetect -l`, `i2cget`, `i2cset` |
| SPI | `/dev/spidevB.C` — потрібен вузол spidev у device tree |
| ШІМ | `/sys/class/pwm/pwmchipN/` |
| АЦП (IIO) | `/sys/bus/iio/devices/iio:device0/in_voltageN_raw` |
| Світлодіоди | `/sys/class/leds/*/brightness`, `trigger` |
| Температура SoC | `/sys/class/thermal/thermal_zone*/temp` |
| Watchdog | `/dev/watchdog` |

## Device tree
Опис заліза, який завантажувач передає ядру: які контролери є, на яких пінах, які пристрої до них під'єднані.
```
cat /proc/device-tree/model
dtc -I fs -O dts /proc/device-tree 2>/dev/null | less
```
**Оверлеї** вмикають інтерфейси без перезбирання ядра: Raspberry Pi — `dtoverlay=` у config.txt, Armbian — `armbian-config`, Luckfox — `luckfox-config`.

Власний оверлей — датчик BME280 на I2C1:
```dts
/dts-v1/;
/plugin/;
/ {
    fragment@0 {
        target = <&i2c1>;
        __overlay__ {
            status = "okay";
            #address-cells = <1>;
            #size-cells = <0>;
            bme280@76 {
                compatible = "bosch,bme280";
                reg = <0x76>;
            };
        };
    };
};
```
```
dtc -@ -I dts -O dtb -o bme280.dtbo bme280.dts
```

> [!TIP]
> На Raspberry Pi для багатьох датчиків оверлей уже є: `dtoverlay=i2c-sensor,bme280` — і значення з'являться в `/sys/bus/iio/devices/`.

## Збирання системи
| | Buildroot | Yocto |
|---|---|---|
| Поріг входу | низький: `make menuconfig` | високий: шари, рецепти, bitbake |
| Збирання з нуля | 15…60 хв | кілька годин |
| Результат | один образ rootfs | дистрибутив з пакетами, SDK, оновленнями |
| Коли | невеликі пристрої, швидкий старт (SDK Luckfox) | продукти з довгою підтримкою, багато плат |

## Ланцюжок завантаження
BootROM → SPL / U-Boot → ядро + DTB → init (BusyBox або systemd) → ваш застосунок.
- Консоль U-Boot: натисніть будь-яку клавішу під час «Hit any key to stop autoboot». Далі `printenv`, `setenv bootargs …`, `saveenv`, `boot`.
- Параметри ядра поточного запуску — `/proc/cmdline`; змінні U-Boot з Linux — `fw_printenv` (пакет u-boot-tools).

## Корисне на платі
```
uname -a; cat /proc/cpuinfo
dmesg | grep -iE "i2c|spi|tty|error"
lsmod; sudo modprobe i2c-dev
df -h; free -h
```
Дивіться також: [Linux-шпаргалка](article:11-linux), [Luckfox Pico](article:08-luckfox), [Raspberry Pi](article:07-raspberry-pi).
