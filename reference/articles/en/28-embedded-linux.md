# Embedded Linux: GPIO, device tree, Buildroot
<!-- category: Embedded Linux; tags: linux gpio libgpiod gpiod gpioset device tree dts overlay sysfs iio buildroot yocto u-boot i2c-dev spidev; summary: GPIO with libgpiod, where to find interfaces in /dev and /sys, device tree and overlays, Buildroot vs Yocto and the boot chain. -->

## GPIO: libgpiod instead of sysfs
The `/sys/class/gpio` interface is deprecated (and on newer kernels the numbers are offset). Use **libgpiod**:
```
gpiodetect
gpioinfo gpiochip0
gpioset gpiochip0 17=1
gpioget gpiochip0 27
gpiomon gpiochip0 27
```
- That's the **libgpiod 1.x** syntax. In **2.x**: `gpioset -c gpiochip0 17=1` (the line is held while the command runs), `gpioget -c gpiochip0 27`, or by line name: `gpioset GPIO17=1`. `gpioset --version` shows which one you have.
- Python: the `gpiod` package (official bindings); on Raspberry Pi also `gpiozero`.

## Interfaces in /dev and /sys
| What | Where |
|---|---|
| UART | `/dev/ttyS*`, `/dev/ttyAMA*` (Pi), `/dev/ttyFIQ0` (Rockchip console) |
| I2C | `/dev/i2c-N` (the `i2c-dev` module); `i2cdetect -l`, `i2cget`, `i2cset` |
| SPI | `/dev/spidevB.C` — needs a spidev node in the device tree |
| PWM | `/sys/class/pwm/pwmchipN/` |
| ADC (IIO) | `/sys/bus/iio/devices/iio:device0/in_voltageN_raw` |
| LEDs | `/sys/class/leds/*/brightness`, `trigger` |
| SoC temperature | `/sys/class/thermal/thermal_zone*/temp` |
| Watchdog | `/dev/watchdog` |

## Device tree
A description of the hardware that the bootloader hands to the kernel: which controllers exist, on which pins, what is attached to them.
```
cat /proc/device-tree/model
dtc -I fs -O dts /proc/device-tree 2>/dev/null | less
```
**Overlays** enable interfaces without rebuilding the kernel: Raspberry Pi — `dtoverlay=` in config.txt, Armbian — `armbian-config`, Luckfox — `luckfox-config`.

Your own overlay — a BME280 sensor on I2C1:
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
> On Raspberry Pi many sensors already have an overlay: `dtoverlay=i2c-sensor,bme280` — and the values show up in `/sys/bus/iio/devices/`.

## Building the system
| | Buildroot | Yocto |
|---|---|---|
| Learning curve | low: `make menuconfig` | steep: layers, recipes, bitbake |
| Clean build | 15…60 min | several hours |
| Output | a single rootfs image | a distribution with packages, an SDK, updates |
| Use for | small devices, quick start (Luckfox SDK) | long-lived products, many boards |

## Boot chain
BootROM → SPL / U-Boot → kernel + DTB → init (BusyBox or systemd) → your application.
- U-Boot console: press any key during "Hit any key to stop autoboot". Then `printenv`, `setenv bootargs …`, `saveenv`, `boot`.
- The current kernel parameters are in `/proc/cmdline`; U-Boot variables from Linux — `fw_printenv` (u-boot-tools package).

## Handy on the board
```
uname -a; cat /proc/cpuinfo
dmesg | grep -iE "i2c|spi|tty|error"
lsmod; sudo modprobe i2c-dev
df -h; free -h
```
See also: [Linux cheat sheet](article:11-linux), [Luckfox Pico](article:08-luckfox), [Raspberry Pi](article:07-raspberry-pi).
