# Motors: brushed, stepper, servo and drivers
<!-- category: Electronics; tags: motor dc stepper servo driver l298n tb6612 drv8833 a4988 drv8825 tmc2209 microstep vref h-bridge; summary: How to drive brushed and stepper motors, pick a driver, set the current and not fry the microcontroller. -->

## Brushed (DC) motor
Direction — an H-bridge, speed — PWM at 16…25 kHz (see [PWM and timers](article:15-pwm-timers)).

| Driver | Voltage | Current per channel | Notes |
|---|---|---|---|
| L298N | 5…35 V | 2 A | bipolar switches: 2…3 V drop, runs hot, outdated |
| TB6612FNG | 4.5…13.5 V | 1.2 A (3.2 A peak) | MOSFET, low losses, 2 channels |
| DRV8833 | 2.7…10.8 V | 1.5 A | for small motors and battery power |
| BTS7960 (IBT-2) | 5.5…27 V | up to 43 A | powerful motors |

- Start-up current is 5…10 times the running current — size the driver for the stall current.
- A 100 nF capacitor right on the motor terminals suppresses sparking and RF noise.

## Stepper motor
- NEMA 17: usually 200 steps per revolution (1.8°), 1…2 A per phase.
- Bipolar (4 wires): find the coil pairs with a multimeter — a few ohms between the wires of one coil.
- 28BYJ-48 (unipolar, 5 V) with a ULN2003 — cheap and slow, ≈ 2048 steps per output shaft revolution.

| Driver | Microstepping | Current | Features |
|---|---|---|---|
| A4988 | up to 1/16 | ~1 A, up to 2 A with cooling | cheap, noisy |
| DRV8825 | up to 1/32 | up to 2.2 A with a heatsink | higher voltage than the A4988 |
| TMC2208 | up to 1/256 (interpolated) | 1.4 A RMS | nearly silent (StealthChop) |
| TMC2209 | up to 1/256 (interpolated) | 2 A RMS | silent, UART configuration, StallGuard |

Control: **STEP** — one pulse = one step, **DIR** — direction, **EN** — active low.
```c
digitalWrite(DIR, HIGH);
for (int i = 0; i < 200 * 16; i++) {      // 1 revolution at 1/16 microstepping
    digitalWrite(STEP, HIGH); delayMicroseconds(5);
    digitalWrite(STEP, LOW);  delayMicroseconds(500);
}
```
For smooth acceleration and braking use the AccelStepper library; without ramps the motor skips steps at high speed.

## Driver current (Vref)
| Driver | Formula |
|---|---|
| A4988, Rs = 0.068 Ω (Pololu) | Vref = I · 0.544 |
| A4988, Rs = 0.1 Ω (some clones) | Vref = I · 0.8 |
| DRV8825, Rs = 0.1 Ω | Vref = I / 2 |
| TMC2209 (BigTreeTech modules) | Vref ≈ I_rms · 1.41 (check the module docs) |

Set 70…80 % of the motor's rated current. Measure Vref between the potentiometer and GND with the power on.

> [!DANGER]
> Never connect or disconnect a motor from the driver while powered — the inductive kick destroys the driver. Put an electrolytic capacitor of at least 100 µF on the supply next to the module.

:::calc stepper


## Servos
- A 1…2 ms pulse with a 20 ms period — details in the PWM article.
- SG90 — ~1.8 kg·cm, MG996R — up to ~10 kg·cm and up to 2.5 A when stalled: use a separate 5…6 V supply.
- A jittery servo — supply noise or software PWM; use hardware PWM or a PCA9685 board.

See also: [Power and load switches](article:23-power).
