# ADC: reference voltage, dividers, noise
<!-- category: Microcontrollers; tags: adc analog analogread vref divider noise oversampling esp32 stm32 rp2040; summary: How to turn ADC counts into volts, measure higher voltages through a divider and get rid of noise. -->

## Formula
**U = raw / (2^N − 1) · Vref**, where N is the resolution.

| MCU | Resolution | Range / Vref |
|---|---|---|
| ATmega328P (Uno, Nano) | 10 bit | 5 V (AVcc) or the internal 1.1 V |
| STM32F1 / F4 | 12 bit | VDDA, usually 3.3 V |
| ESP32 | 12 bit | depends on attenuation, nonlinear |
| RP2040 | 12 bit (≈ 9 effective bits) | 3.3 V (ADC_VREF) |
| ESP8266 | 10 bit | 0…1 V on pin A0 (NodeMCU has a divider for 3.3 V) |

:::calc adc


## A divider for higher voltages
**Uadc = Uin · R2 / (R1 + R2)**, R2 goes to ground.
- 12 V → 3.3 V: R1 = 27 kΩ, R2 = 10 kΩ → 3.24 V.
- Li-ion 4.2 V → ESP32: R1 = R2 = 100 kΩ → 2.1 V.
- Large resistors plus the ADC input capacitance cause errors: add **100 nF** from the ADC pin to GND.

> [!TIP]
> A divider drains the battery all the time: 100 k + 100 k is 21 µA at 4.2 V. Switch it on with a transistor only while measuring, or use ~1 MΩ resistors with a capacitor.

:::calc div


## ESP32
- **ADC2 doesn't work while Wi-Fi is on** — use ADC1 (GPIO32…39).
- Recommended linear ranges: 0 dB — 0.1…0.95 V, 2.5 dB — up to 1.25 V, 6 dB — up to 1.75 V, 11 dB — 0.15…2.45 V (above that — up to ~3.1 V but with large error).
- Instead of the manual formula use `analogReadMilliVolts()`: it applies the eFuse calibration.

## STM32
- Filter VDDA: a ferrite bead + 100 nF + 1 µF.
- The real VDDA can be measured through the VREFINT channel: **VDDA = Vcal · VREFINT_CAL / VREFINT_DATA** (Vcal is 3.0 or 3.3 V, see the series datasheet).
- The higher the source impedance, the longer the sampling time has to be.

## Noise
- Averaging N samples reduces noise by √N; 4^k samples give +k bits of resolution (oversampling — works when noise is ≥ 1 LSB).
- A median filter removes single spikes (from a relay, for example).
- Keep analog traces away from PWM and DC-DC converters; tie the ADC ground at a single point.
- Don't measure while Wi-Fi transmits or a motor starts — a supply dip means a jump in the readings.

```c
uint32_t sum = 0;
for (int i = 0; i < 16; i++) sum += analogRead(PIN);
uint16_t avg = sum / 16;           // 4× less noise
```

## Verification
- Apply a known voltage (two or three points: near 0, mid-scale, near the top) and compare against a multimeter.
- If the reading drifts with temperature, the reference is unstable; use the internal reference or an external one (TL431, REF3030).
