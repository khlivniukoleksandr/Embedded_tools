# ExpressLRS and CRSF
<!-- category: Drones; tags: elrs expresslrs crsf crossfire tbs receiver transmitter tx rx radio edgetx lua packet rate telemetry ratio rssi lq snr bind binding phrase wifi 2.4 900 lora; summary: How ExpressLRS and the CRSF protocol work — packet rate, telemetry, RSSI/LQ/SNR, binding, configuration through the CRSF parameter menu — and how to configure and check the link from a computer. -->

**ExpressLRS (ELRS)** is an open radio control system built on LoRa chips (SX127x for 900 MHz, SX128x for 2.4 GHz, LR1121 for both). Between the receiver and the flight controller ELRS uses the **CRSF** protocol from TBS Crossfire, so the FC sees it as Crossfire.

## CRSF on the wire
- UART, 420,000 baud (ELRS often 420k or higher), 8N1, not inverted.
- Frame: `address | length | type | data | CRC8 (DVB-S2)`. Addresses: `0xC8` flight controller, `0xEA` handset, `0xEC` receiver, `0xEE` TX module.
- Main frames: `RC_CHANNELS_PACKED` (16 channels × 11 bits), `LINK_STATISTICS`, telemetry `BATTERY`, `GPS`, `ATTITUDE`, `FLIGHT_MODE`.
- Extended frames carry destination and origin addresses; the **parameter menu** works this way.

## Link quality
| Field | Meaning | Normal |
|---|---|---|
| **LQ** | % of packets received | 100 %; below 70 %, head back |
| RSSI | signal strength, dBm (two antennas) | 10+ dB above sensitivity |
| SNR | signal to noise, dB | > 0; negative values mean the link is at its edge |
| TX Power | current transmitter power | Dynamic Power lowers it when close |
| RF Mode | mode (packet rate) | — |

Sensitivity depends on the packet rate: at 2.4 GHz, 500 Hz ≈ −105 dBm, 250 Hz ≈ −108, 150 Hz ≈ −112, 50 Hz ≈ −115 dBm. A lower rate gives more range and more latency. The "📡 Radio link budget" on the "🧮 Calculations" tab estimates range.

## Binding
- **Binding phrase**: the same phrase entered when flashing TX and RX, and the pair finds each other without a bind procedure. The most convenient way.
- Without a phrase: power-cycle the receiver three times (bind mode) and run "Bind" on the TX.

## The CRSF parameter menu
The handset (the ELRS Lua script on EdgeTX) reads device settings with the parameter protocol:
1. `PING_DEVICES` → each device answers with `DEVICE_INFO` (name, version, parameter count).
2. `PARAMETER_READ (field, chunk)` → `PARAMETER_SETTINGS_ENTRY`; long entries come in chunks.
3. `PARAMETER_WRITE` changes a value; **commands** (Bind, Enable WiFi) go through START → (CONFIRMATION_NEEDED → CONFIRM) → PROGRESS → READY.

The **📶 ELRS / CRSF** tab of the Drones section does the same: "Find devices" → pick the TX module or receiver → "Read parameters". Values change through drop-downs, commands through the "▶ Run" button.
- Through the FC (passthrough) or receiver UART: sync byte `0xC8`.
- Directly into a TX module (its UART): `0xEE`.

## Typical settings
- **Packet Rate**: freestyle 250–500 Hz; long range 50–150 Hz or 900 MHz.
- **Telem Ratio**: the share of packets used for telemetry. "Std" is the default; more gives faster telemetry at the cost of channel updates.
- **Switch Mode**: Hybrid (8 switches, AUX1 2-position) or Wide (8 switches with 64 positions at a lower rate).
- **Model Match**: the receiver listens only to a model with the same ID on the handset (protects against flying with the wrong model selected).
- Firmware updates: over Wi-Fi ("Enable WiFi" → web page) or with the ExpressLRS Configurator.

> [!WARNING] TX and RX major versions must match
> ELRS 3.x will not bind with 2.x. After updating the TX, update the receivers too.

## Sources
- [ExpressLRS: Getting Started](https://www.expresslrs.org/quick-start/getting-started/)
- [ExpressLRS: Signal Health](https://www.expresslrs.org/info/signal-health/)
- [TBS CRSF Protocol](https://github.com/tbs-fpv/tbs-crsf-spec/blob/main/crsf.md)
