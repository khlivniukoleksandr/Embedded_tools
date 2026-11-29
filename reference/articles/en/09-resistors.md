# Resistors: color codes, series, formulas
<!-- category: Electronics; tags: resistor color code e12 e24 smd 103 ohm law divider led; summary: Color and SMD codes, E12/E24 series and the formulas you use every day. -->

## Color code
| Color | Digit | Multiplier | Tolerance |
|---|---|---|---|
| Black | 0 | ×1 | |
| Brown | 1 | ×10 | ±1 % |
| Red | 2 | ×100 | ±2 % |
| Orange | 3 | ×1 k | |
| Yellow | 4 | ×10 k | |
| Green | 5 | ×100 k | ±0.5 % |
| Blue | 6 | ×1 M | ±0.25 % |
| Violet | 7 | ×10 M | ±0.1 % |
| Grey | 8 | | |
| White | 9 | | |
| Gold | | ×0.1 | ±5 % |
| Silver | | ×0.01 | ±10 % |

4 bands: digit, digit, multiplier, tolerance. 5 bands: three digits, multiplier, tolerance.
Example: brown-black-orange-gold = 10 × 1 k = **10 kΩ ±5 %**.

:::calc code


## SMD codes
- 3 digits: `103` = 10 × 10³ = 10 kΩ, `472` = 4.7 kΩ, `4R7` = 4.7 Ω.
- 4 digits: `1002` = 100 × 10² = 10 kΩ.
- EIA-96 (2 digits + letter): `01C` = 100 × 100 = 10 kΩ.

## Value series
- **E12** (±10 %): 10 12 15 18 22 27 33 39 47 56 68 82
- **E24** (±5 %): 10 11 12 13 15 16 18 20 22 24 27 30 33 36 39 43 47 51 56 62 68 75 82 91

## Formulas
- Ohm's law: **V = I·R**, power **P = V·I = I²R = V²/R**.
- Divider: **Vout = Vin · R2 / (R1 + R2)** (R2 to ground).
- LED resistor: **R = (Vsupply − Vf) / I**. Vf: red ≈ 2.0 V, yellow/green ≈ 2.1 V, blue/white ≈ 3.0…3.3 V. 2…5 mA is enough for an indicator.
- Parallel: 1/R = 1/R1 + 1/R2 (two equal ones — half).
- RC: τ = R·C, after 5τ the capacitor is 99 % charged.

More calculators — the "Tools" section.

:::calc led

:::calc ohm
