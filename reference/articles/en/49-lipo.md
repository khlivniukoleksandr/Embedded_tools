# Drone LiPo batteries
<!-- category: Drones; tags: lipo lihv li-ion battery cell 4s 6s c rating capacity mah charging balancing storage voltage sag internal resistance ir puffing fire safety xt60 xt30; summary: How a LiPo battery works, what S, mAh and C rating mean, which voltages to charge and discharge to, how to store and charge safely and how to judge battery health. -->

## Ratings
- **S**: cells in series. 1 LiPo cell = 3.7 V nominal, 4.2 V full. 4S = 14.8 V, 6S = 22.2 V.
- **P**: cells in parallel (more capacity and current).
- **mAh**: capacity. 1500 mAh = 1.5 Ah.
- **C rating**: maximum current as a multiple of capacity: 1500 mAh × 100C = 150 A. Manufacturers overstate C; plan for about half.
- **Wh** = V × Ah: 6S 1300 mAh ≈ 28.9 Wh. Above 100 Wh air travel restrictions apply.

These calculations are on the **🧮 Calculations** tab of the Drones section.

## Cell voltages
| Chemistry | Nominal | Full | Safe minimum under load | Storage |
|---|---|---|---|---|
| LiPo | 3.7 V | 4.20 V | 3.3–3.5 V | 3.80–3.85 V |
| LiHV | 3.8 V | 4.35 V | 3.3–3.5 V | 3.85 V |
| Li-ion (18650, 21700) | 3.6 V | 4.20 V | 2.8–3.0 V | 3.6–3.7 V |

- Voltage **sags** under load: 3.5 V in flight may be 3.75 V at rest. Judge by the resting voltage after landing: 3.7–3.75 V is a normal end of flight.
- Below 3.0 V at rest the cell is damaged and charging it is dangerous.

## Charging
- Only with a **balance** charger (balance lead), at 1C (1.5 A for 1500 mAh). Faster is allowed if the manufacturer says so, but the battery ages faster.
- Never unattended, on a non-flammable surface or in a LiPo bag.
- If the battery is hot after flying, let it cool before charging.

## Storage
- Not flying for more than 2–3 days: use **Storage** mode (3.8–3.85 V per cell). A fully charged battery left for weeks loses capacity and puffs quickly.
- A cool, dry place in a fire-resistant container.

## Battery health
- **Internal resistance** (IR, shown by most chargers): a new 6S 1300 mAh pack has 2–5 mΩ per cell; double that means a worn pack.
- A **puffed** battery must not be flown again. Discharge it with the charger and take it to recycling.
- More than 0.05 V difference between cells after a balance charge means a weak cell.

## Flight controller setup
- ArduPilot: `BATT_MONITOR`, `BATT_CAPACITY`, `BATT_LOW_VOLT` (3.5 × S), `BATT_CRT_VOLT` (3.3 × S), `BATT_FS_LOW_ACT` = RTL or LAND ([failsafe](article:50-drone-safety)).
- Betaflight: `vbat_warning_cell_voltage`, `vbat_min_cell_voltage`; calibrate the divider `vbat_scale` against a multimeter.
- On the "✈ Flight" tab the **Battery** gauge shows total voltage, cell voltage and percentage; it turns to a warning colour below 3.6 V per cell.

> [!DANGER] A punctured or puffed LiPo can catch fire minutes or hours later
> After a crash, put the battery in a metal bucket of sand and watch it for at least an hour. Never charge damaged batteries.

## Sources
- [ArduPilot: Battery Monitor](https://ardupilot.org/copter/docs/common-powermodule-landingpage.html)
- [ArduPilot: Battery Failsafe](https://ardupilot.org/copter/docs/failsafe-battery.html)
- [Battery University: Lithium-based Batteries](https://batteryuniversity.com/article/bu-205-types-of-lithium-ion)
