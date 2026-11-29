# PWM and timers: frequency, resolution, servos
<!-- category: Microcontrollers; tags: pwm timer duty servo ledc prescaler arr psc frequency; summary: How PWM frequency and resolution relate, how to compute a timer and which frequency to pick for an LED, a motor or a servo. -->

## Basics
- **Period** T = 1 / f, **duty cycle** = t_high / T.
- Average voltage on the load ≈ Vcc · duty — a motor or the eye averages the pulses itself.
- Frequency and resolution are linked: **f_pwm = f_timer / 2^bits**. The higher the frequency, the fewer brightness steps.

## Timer math (STM32 and similar)
**f_pwm = f_clk / ((PSC + 1) · (ARR + 1))**, **duty = CCR / (ARR + 1)**.

| Goal | f_clk | PSC | ARR | Result |
|---|---|---|---|---|
| Servo 50 Hz | 72 MHz | 71 | 19999 | 1 tick = 1 µs, 20 ms period, CCR = pulse width in µs |
| LED 1 kHz | 72 MHz | 71 | 999 | 1000 brightness steps |
| Motor 20 kHz | 72 MHz | 0 | 3599 | 3600 steps, silent |

:::calc tim


## Which frequency to use
| Load | Frequency | Why |
|---|---|---|
| LED | 500 Hz…20 kHz | no visible flicker above ~200 Hz; for filming — 2 kHz and up |
| Brushed motor | 16…25 kHz | above the audible range — no whine |
| Servo | 50 Hz, 1…2 ms pulse | the RC standard |
| Piezo buzzer | 1…5 kHz | the frequency is the tone |
| Heater, SSR | 1…10 Hz | thermal processes are slow |

## Servo
- A **1.0 ms** pulse ≈ 0°, **1.5 ms** — center, **2.0 ms** ≈ 180°. Many servos accept 0.5…2.5 ms — widen the range carefully so you don't hit the end stop.
- 20 ms period (50 Hz); digital servos also work at 100…333 Hz.
- Power them from a **separate** 5…6 V supply with a common ground. A stalled SG90 draws up to ~700 mA.

> [!WARNING]
> Don't power servos or motors from the 5 V pin of a board that is itself powered over USB: the voltage dips will keep resetting the microcontroller.

## ESP32: LEDC
Maximum resolution depends on frequency: **bits ≤ log2(80 MHz / f)**.

| Frequency | Max bits |
|---|---|
| 1 kHz | 16 |
| 5 kHz | 13 |
| 20 kHz | 11 |
| 40 kHz | 10 |

```c
// Arduino-ESP32 3.x
ledcAttach(LED_PIN, 5000, 12);   // pin, frequency, resolution (bits)
ledcWrite(LED_PIN, 2048);        // 50 % of 4096
```

## Raspberry Pi
- Hardware PWM: GPIO12/18 (channel 0) and GPIO13/19 (channel 1).
- In config.txt: `dtoverlay=pwm-2chan`; after a reboot — `/sys/class/pwm/pwmchip0` (the number differs on the Pi 5 — check `ls /sys/class/pwm`).

```
cd /sys/class/pwm/pwmchip0
echo 0 | sudo tee export
echo 20000000 | sudo tee pwm0/period        # ns → 50 Hz
echo 1500000 | sudo tee pwm0/duty_cycle     # 1.5 ms — servo center
echo 1 | sudo tee pwm0/enable
```

## Common problems
- **The motor whines** — the frequency is audible, raise it to 20 kHz.
- **The LED flickers on video** — raise the frequency to 2 kHz or more.
- **Brightness steps look uneven** — the eye is nonlinear: duty = (x / 255)^2.2 (gamma correction).
- **The MOSFET heats up at high frequency** — the gate charges too slowly: use a gate driver or a logic-level MOSFET with low gate charge.

See also: [Motors and drivers](article:30-motors), [Power](article:23-power).
