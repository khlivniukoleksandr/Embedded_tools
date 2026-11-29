# Logic analyzer and oscilloscope
<!-- category: Debugging; tags: logic analyzer oscilloscope scope sigrok pulseview fx2 sampling probe ground trigger; summary: What to measure with which tool, how to choose the sample rate, how to connect a probe and not blow up the scope. -->

## Which tool for what
| Task | Tool |
|---|---|
| Decode UART, I2C, SPI, CAN, 1-Wire | logic analyzer |
| Check levels, edges, ringing, supply noise | oscilloscope |
| Timing between many signals | logic analyzer (8–16 channels) |
| DC-DC ripple, dips when Wi-Fi starts | oscilloscope: AC coupling, falling-edge trigger |

## Sample rate
- Rule of thumb: **at least 4…10 samples per shortest pulse**.
- UART 115200 → 8.7 µs per bit → 1 MHz is enough. SPI 8 MHz → you need 32…50 MHz.
- A cheap **FX2 (CY7C68013A)** analyzer — 24 MHz, 8 channels: enough for UART, 400 kHz I2C, SPI up to ~4 MHz.
- FX2 clone inputs are made for 3.3/5 V — anything higher without protection kills them.

## sigrok and PulseView
```
sigrok-cli --scan
sigrok-cli -d fx2lafw --config samplerate=4m --samples 4m -P uart:rx=D0:baudrate=115200 -A uart=rx-data
```
- In PulseView add a protocol decoder, assign the channels and the speed.
- Set a trigger (CS falling for SPI, SDA falling while SCL is high — START for I2C) so you don't search for a packet among millions of samples.

## Oscilloscope: probe and ground
- **×10** is the main mode: it loads the circuit less (10 MΩ, ~15 pF) and has more bandwidth. Set ×10 in the channel settings too.
- A long ground clip is an antenna: fake ringing appears on edges. For fast signals use a short ground spring.
- Compensate the probe on the built-in 1 kHz square wave (the trimmer screw) so the edges are square.

> [!DANGER] The scope ground is mains earth
> The ground clip of a bench oscilloscope is connected to protective earth. Clipping it onto a live point (non-isolated circuits, mains power supplies, the middle of an H-bridge) is a short circuit and a burnt probe or board. Use a differential probe or measure the difference of two channels (CH1 − CH2).

## What to look for
- **UART**: bit time = 1 / baud. Measured 104 µs — that's 9600.
- **I2C**: "shark fin" edges — pull-up too weak or bus capacitance too high; a high 9th bit (NACK) — wrong address.
- **SPI**: SCK idle level is CPOL, the edge where data is stable is CPHA (see [SPI](article:03-spi)).
- **Power**: a dip over 10 % when Wi-Fi or a motor turns on — add capacitance, thicker wires, shorter cables.
- **Buttons**: contact bounce lasts 1…10 ms — easy to see in single-shot mode.

> [!TIP]
> The "Buses & adapters" section has a logic analyzer based on sigrok-cli with its own waveform viewer and protocol decoders.
