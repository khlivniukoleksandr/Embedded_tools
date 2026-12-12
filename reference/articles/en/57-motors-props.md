# Motors, propellers and thrust-to-weight
<!-- category: Drones; tags: motor brushless bldc kv stator 2207 2306 propeller prop diameter pitch blades thrust thrust-to-weight twr weight auw frame 5 inch cinewhoop efficiency g/w flight time hover current tip speed mach; summary: How to match motors and propellers to a frame and battery — KV and voltage, stator size, prop diameter and pitch, thrust-to-weight, efficiency in g/W, blade tip speed — and how to estimate flight time. -->

## Motor
- **2207 1950KV**: a stator 22 mm in diameter and 7 mm tall; 1950 RPM per volt with no load.
- **KV × voltage** = no-load RPM. Under load it is roughly 75–85 % of that.
- For the same power use a lower KV at a higher voltage (6S 1700–1950KV ≈ 4S 2400–2700KV on a 5" prop). Higher voltage → less current → lower losses in wires and ESCs.
- A larger stator gives more torque (spins up a heavy prop faster) but weighs more.

## Propeller
- **5x4.3x3**: 5" diameter, 4.3" pitch (theoretical advance per revolution), 3 blades.
- More pitch means more speed and current. More blades give more thrust and grip, but lower efficiency.
- **Blade tip speed** = π × D × RPM / 60. Above about Mach 0.8 efficiency drops sharply and noise rises; this limits KV and diameter.

## Thrust-to-weight (TWR)
TWR = total maximum thrust / all-up weight (AUW).
| TWR | Class |
|---|---|
| < 1.5 | too low: barely flies, dangerous in wind |
| 2–3 | cinematic, payload, long flights |
| 4–7 | freestyle |
| 8+ | racing |

- Hover throttle ≈ √(1/TWR): about 50 % at TWR 4, about 70 % at TWR 2. Hovering above 60–70 % throttle leaves little margin for stabilisation and manoeuvres.
- Take motor thrust from the manufacturer's tables **for your prop and voltage**.

## Efficiency and flight time
- **Efficiency, g/W**: grams of thrust per watt in the working range. Large slow props on low KV give 8–12 g/W; a 5" freestyle quad 3–5 g/W in hover.
- Hover power ≈ AUW / efficiency; current = power / voltage.
- Flight time ≈ capacity × 0.8 / average current. Example: 1500 mAh at 18 A → 1.2 Ah / 18 A = 4 min.

## Frame
- Frame size sets the maximum prop: a 5" frame takes 5" props; cinematic "cinewhoops" have ducted props.
- Stiffness matters more than weight: frame resonance gets in the way of the gyro filters ([PID](article:46-pid-tuning)).
- Use motor screws of the right length: a screw that is too long touches the windings and burns the motor.

The **🧮 Calculations** tab of the Drones section covers all of this: "🚀 Thrust and hover", "🌀 Motor and propeller", "⏱ Flight time", "🔋 Battery pack", "⚡ C rating".

## Sources
- [ArduPilot: Choosing a Frame](https://ardupilot.org/copter/docs/choosing-a-frame.html)
- [PX4: Multicopter Racer Build Guide](https://docs.px4.io/main/en/config_mc/racer_setup.html)
- [Betaflight: Motors tab](https://betaflight.com/docs/wiki/app/motors-tab)
