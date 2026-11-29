# Sensors: DS18B20, DHT22, I2C and analog
<!-- category: Sensors; tags: ds18b20 1-wire onewire dht11 dht22 am2302 aht20 sht31 bme280 ntc lm35 hc-sr04 pir temperature humidity sensor; summary: Wiring popular temperature, humidity, distance and motion sensors — pull-ups, timing and common mistakes. -->

## DS18B20 (1-Wire)
- TO-92 pins (flat side facing you, legs down): **GND, DQ, VDD**.
- A **4.7 kΩ** pull-up from DQ to VDD is mandatory.
- Supply 3.0…5.5 V; several sensors can share one wire — each has a unique 64-bit ROM code.
- Accuracy ±0.5 °C (−10…+85 °C), resolution 9…12 bits; 12 bits take up to **750 ms** per conversion.

| Cable length | Pull-up |
|---|---|
| up to 5 m | 4.7 kΩ |
| 5…20 m | 2.2…3.3 kΩ, twisted pair |
| over 20 m | active pull-up or a DS2482 bridge |

- **85 °C** — the power-on value: the result was read before the conversion finished, or the supply dipped.
- **−127 °C** (DallasTemperature library) — the sensor doesn't answer: broken wire, no pull-up.

```
# Raspberry Pi, config.txt: dtoverlay=w1-gpio,gpiopin=4
ls /sys/bus/w1/devices/
cat /sys/bus/w1/devices/28-*/temperature
```
The value is in thousandths of a degree (23125 = 23.125 °C).

## DHT11 / DHT22 (AM2302)
| | DHT11 | DHT22 |
|---|---|---|
| Temperature | 0…50 °C, ±2 °C | −40…80 °C, ±0.5 °C |
| Humidity | 20…80 %, ±5 % | 0…100 %, ±2…5 % |
| Polling | at most once per second | at most once per 2 s |
| Supply | 3.3…5.5 V | 3.3…6 V |

- The protocol uses one wire but it is **not 1-Wire**: it needs precise timing. From Linux user space checksum errors are common.
- Pull-up 4.7…10 kΩ (modules already have one).
- Poll more often than allowed and you get stale or zero values.

> [!TIP]
> For new projects prefer **AHT20**, **SHT31** or **BME280** over I2C: more accurate, no timing issues, several on one bus.

## I2C sensors
| Sensor | Measures | Address | Notes |
|---|---|---|---|
| BME280 | temperature, humidity, pressure | 0x76 / 0x77 | BMP280 has no humidity (chip id 0x58 vs 0x60) |
| BME680 | + gas (VOC) | 0x76 / 0x77 | needs warm-up |
| SHT31 | temperature, humidity | 0x44 / 0x45 | ±0.3 °C |
| AHT20 | temperature, humidity | 0x38 | cheap and stable |
| BH1750 | light | 0x23 / 0x5C | lux without calibration |
| INA219 | current, voltage | 0x40…0x4F | 0.1 Ω shunt on the module |
| MPU6050 | accelerometer, gyroscope | 0x68 / 0x69 | |
| VL53L0X | distance up to ~2 m | 0x29 | laser ToF |

The full address list is in the [I2C](article:02-i2c) article.

## Analog and others
- **10 kΩ NTC** (B = 3950) in a divider with 10 kΩ: **T = 1 / (1/T0 + ln(R/R0) / B) − 273.15**, T0 = 298.15 K.
- **LM35**: 10 mV/°C, supply from 4 V.
- **HC-SR04** (ultrasonic): 5 V supply, ECHO output is 5 V → use a divider for 3.3 V MCUs; **distance (cm) = time (µs) / 58**.
- **PIR HC-SR501**: 5…20 V supply, 3.3 V output; it calibrates for ~60 s after power-up and may trigger falsely.

:::calc ntc


## Self-heating
A sensor on the same board as an ESP32 or a regulator reads 2…5 °C high. Put it on a wire, turn Wi-Fi off between measurements, use deep sleep.
