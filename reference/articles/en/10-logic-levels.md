# Logic levels 3.3 V / 5 V and level shifting
<!-- category: Electronics; tags: logic level shifter 3.3v 5v tolerant bss138 txs0108 74ahct125 divider; summary: Logic thresholds, which chips tolerate 5 V and how to safely connect 3.3 V and 5 V parts. -->

## Thresholds
| Family | VIH (min "1") | VIL (max "0") | VOH |
|---|---|---|---|
| 5 V TTL (74HCT) | 2.0 V | 0.8 V | ~5 V |
| 5 V CMOS (74HC, ATmega328 at 5 V) | 0.7·Vdd = 3.5 V | 0.3·Vdd = 1.5 V | ~5 V |
| 3.3 V CMOS (ESP32, STM32, RPi) | ~2.0…2.3 V | ~0.8…1.0 V | ~3.3 V |

**3.3 V → 5 V:** into a TTL (HCT) input — works; into 5 V CMOS (ATmega at 5 V) — borderline (3.3 < 3.5), unreliable.
**5 V → 3.3 V:** without shifting you **can kill the input** if the pin is not 5 V tolerant.

## Who is 5 V tolerant
- STM32: pins marked **FT** in the datasheet (not in analog mode).
- ESP32, ESP8266, Raspberry Pi, RP2040, Luckfox — **no**.

## How to shift
| Task | Solution |
|---|---|
| I2C, bidirectional | BSS138 MOSFET + pull-ups on both sides (ready-made modules) |
| Fast one-way (SPI, WS2812) 3.3 → 5 V | 74AHCT125 / 74HCT245 powered from 5 V |
| 5 → 3.3 V slow input | divider 1 kΩ + 2 kΩ (or 10 kΩ + 20 kΩ) |
| Many lines | TXS0108E (light loads only, not I2C with strong pull-ups), TXB0108 (not for I2C) |

## WS2812 / NeoPixel from 3.3 V
The strip runs at 5 V and "1" must be ≥ 0.7·5 = 3.5 V. Options: 74AHCT125, power the first LED through a diode (~4.3 V), or a 330 Ω series resistor and a short data line.
