# Power: LDO, DC-DC, batteries, sleep
<!-- category: Power; tags: power ldo buck boost dc-dc li-ion 18650 tp4056 battery sleep current ams1117 mosfet; summary: How to choose a regulator, run a device from Li-ion, estimate battery life and cut power consumption. -->

## LDO or DC-DC
| | LDO (linear) | DC-DC (switching) |
|---|---|---|
| Efficiency | ≈ Vout / Vin (5 → 3.3 V — 66 %) | 80…95 % |
| Heat | P = (Vin − Vout) · I | small |
| Output noise | very low | ripple, needs filtering |
| Cost and size | minimal | more expensive, needs an inductor |
| Use when | small drop, analog circuits, up to ~300 mA | large drop, batteries, 0.5 A and more |

Example: 12 V → 3.3 V at 200 mA through an LDO is **1.74 W** of heat; a SOT-223 package without a heatsink will overheat.

:::calc ldo

:::calc smps


## Popular parts
| Part | Type | Current | Notes |
|---|---|---|---|
| AMS1117-3.3 | LDO | 1 A | ~1.1 V dropout, ~5 mA quiescent — bad for batteries |
| ME6211 / XC6206 | LDO | 500 / 200 mA | 0.1…0.25 V dropout, 1…40 µA quiescent |
| HT7333 | LDO | 250 mA | 4 µA quiescent — for battery devices |
| MP1584 | buck | 3 A | input up to 28 V, compact |
| LM2596 | buck | 3 A | 150 kHz, large inductor, lower efficiency |
| MT3608 | boost | 2 A switch | output up to 28 V |
| TPS63020 | buck-boost | 4 A switch | Li-ion 3…4.2 V → steady 3.3 V |

## Li-ion / Li-Po
- **4.2 V** — fully charged, 3.6…3.7 V — nominal, **below 3.0 V** — deep discharge (harmful); below 2.5 V many chargers refuse to charge.
- CC/CV charging at no more than 1C (up to 2 A for 2000 mAh, 0.5C is better).
- **TP4056** — a linear charger up to 1 A (RPROG 1.2 kΩ = 1 A). Modules with DW01 + 8205A add over-discharge and short-circuit protection.
- From 3.0…4.2 V an LDO can't keep 3.3 V once the cell drops below ~3.4 V — use a low-dropout LDO or a buck-boost.

> [!DANGER]
> Don't charge Li-ion without a charge controller, don't parallel cells at different voltages, don't leave a damaged or swollen battery in a device — a lithium fire is very hard to put out.

## Battery life
**t = capacity / Iavg**, **Iavg = (Iactive · tactive + Isleep · tsleep) / (tactive + tsleep)**.

Example: an ESP32 wakes every 5 min for 3 s at 120 mA and sleeps at 10 µA.
Iavg = (120 · 3 + 0.01 · 297) / 300 ≈ **1.21 mA** → a 2000 mAh cell lasts ≈ 1650 h ≈ **69 days** (ignoring self-discharge and converter efficiency).

:::calc bat


## Consumption (rough, chip only)
| Chip | Active | Sleep |
|---|---|---|
| ESP32 | 80…240 mA with Wi-Fi | deep sleep ~10 µA |
| ESP32-C3 | up to ~350 mA peaks | deep sleep ~5 µA |
| ESP8266 | 70…170 mA | deep sleep ~20 µA |
| STM32L0 / L4 | 50…100 µA/MHz | Stop 1…2 µA, Standby under 1 µA |
| ATmega328P | ~10 mA at 16 MHz, 5 V | power-down 0.1…1 µA (no BOD or WDT) |
| RP2040 | 20…25 mA | DORMANT ~0.2 mA (Pico board) |

A finished board draws far more than the chip: an AMS1117 (~5 mA), the power LED (1…5 mA), the USB-UART bridge. For battery use desolder them or pick a board designed for sleep.

## Load switches
- An N-MOSFET on the low side (between the load and GND). To drive it from 3.3 V use only **logic-level** parts (AO3400, IRLZ44N, IRLML6344), not the IRFZ44N.
- 100 Ω in series with the gate and 10…100 kΩ gate-to-source so the switch stays off while the MCU boots.
- Inductive loads (relay, motor, solenoid) need a **diode across the coil** (1N4007, SS14), cathode to plus.

See also: [Motors and drivers](article:30-motors), [Resistors and formulas](article:09-resistors).
