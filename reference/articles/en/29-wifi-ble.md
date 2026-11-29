# Wi-Fi and Bluetooth LE for IoT
<!-- category: Networking; tags: wifi ble bluetooth rssi 2.4ghz channel gatt uuid advertising nus esp32 bluetoothctl; summary: Channels and RSSI, why an ESP won't join Wi-Fi, how BLE works — advertising, GATT, UUIDs — and how to check all of it. -->

## Wi-Fi 2.4 GHz
- ESP32, ESP8266 and Pico W work on **2.4 GHz only** (the ESP32-C5 also does 5 GHz).
- Channels 1, 6 and 11 don't overlap. If devices keep dropping off, set a fixed channel and 20 MHz width on the router.
- Channels 12–13 are allowed in Europe but devices configured for the US don't see them.

| RSSI | Link quality |
|---|---|
| above −55 dBm | excellent |
| −55…−67 dBm | good |
| −67…−75 dBm | works, some loss |
| below −80 dBm | unstable |

## If the ESP won't connect
- The router serves 2.4 and 5 GHz under one name — a separate 2.4 GHz SSID sometimes helps.
- WPA3-only mode — older firmware doesn't support it; switch to WPA2/WPA3.
- ESP-IDF disconnect reasons: `NO_AP_FOUND` — the network isn't visible (5 GHz, too far), `AUTH_FAIL` / `4WAY_HANDSHAKE_TIMEOUT` — usually a wrong password, `BEACON_TIMEOUT` — weak signal or interference.
- Reboots while connecting — brownout: Wi-Fi draws 300–500 mA peaks, you need a capacitor and a proper supply.
- Ping latency in the hundreds of ms — modem power saving; `WiFi.setSleep(false)` removes it at the cost of consumption.

## Bluetooth LE: how it works
- **Advertising**: a peripheral sends a short packet (up to 31 bytes) every 20 ms…10 s: name, service UUIDs, manufacturer data.
- **Scanning**: a central (phone, PC, gateway) listens to the adverts. Connecting is optional — beacons and many sensors put their data right in the advert.
- **GATT** after connecting: service → characteristics → descriptors. Operations: read, write, write without response, notify, indicate.

| UUID | What it is |
|---|---|
| 0x180F / 0x2A19 | Battery Service / battery level, % |
| 0x180A | Device Information |
| 0x181A / 0x2A6E | Environmental Sensing / temperature |
| 6E400001-B5A3-F393-E0A9-E50E24DCCA9E | Nordic UART Service — a "serial port" over BLE |

- The default MTU is 23 bytes (20 usable); more after an MTU exchange (up to 247 or 517).
- Connection interval 7.5 ms…4 s: shorter is faster but draws more power.

## BLE on Linux
```text
bluetoothctl
power on
scan on
connect AA:BB:CC:DD:EE:FF
menu gatt
list-attributes
```
- `rfkill list` — check for blocking; `rfkill unblock bluetooth` — remove it.
- `btmon` — the raw HCI log, for when you need to know who is at fault.

> [!TIP]
> The "IoT & network" section has a BLE scanner with GATT connect, read, write and notify — handy for testing your own peripheral.
