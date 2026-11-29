# Modbus RTU and TCP
<!-- category: Protocols; tags: modbus rtu tcp rs485 register coil crc mbpoll pymodbus 502 slave function; summary: Registers and functions, frame format, CRC, error codes and tools for energy meters, drives and industrial sensors. -->

## Data model
| Type | Access | Size | Read / write | Numbering in docs |
|---|---|---|---|---|
| Coils | read and write | 1 bit | 01 / 05, 15 | 00001… |
| Discrete Inputs | read | 1 bit | 02 | 10001… |
| Input Registers | read | 16 bit | 04 | 30001… |
| Holding Registers | read and write | 16 bit | 03 / 06, 16 | 40001… |

> [!WARNING] Off by one
> "Register 40001" in the documentation is address **0** in the frame. If the values look shifted, try an address one lower.

## RTU frame
`[address][function][data…][CRC low][CRC high]`

Read 2 holding registers starting at 0 from device 1:
```text
→ 01 03 00 00 00 02 C4 0B
← 01 03 04 00 E6 01 F4 CRC      (2 registers: 0x00E6 = 230, 0x01F4 = 500)
```
- Frames are separated by at least 3.5 characters of silence (≈ 4 ms at 9600 baud).
- Usually 9600 8N1 or 19200 8E1 (the standard requires parity or 2 stop bits, but many devices use 8N1).
- Addresses 1…247; 0 is broadcast (writes only, no reply).
- CRC-16/MODBUS: polynomial 0xA001 (reflected 0x8005), initial value 0xFFFF, low byte first. A ready-made function is in the "C" snippets.

## Exception codes
The reply has function | 0x80 (e.g. 0x83) and a one-byte code:

| Code | Meaning |
|---|---|
| 01 | function not supported |
| 02 | illegal data address |
| 03 | illegal data value |
| 04 | device failure |
| 06 | device busy |

No reply at all — wrong address, baud rate or parity, A/B swapped or missing termination (see [CAN and RS-485](article:04-can-rs485)).

## Values wider than 16 bits
float32 and int32 take two registers. Word order depends on the vendor: ABCD (big-endian), CDAB (words swapped), BADC, DCBA. A nonsense value (1.4e−39 instead of 230.5) — swap the registers.

## Modbus TCP
- Port **502**, no CRC, an MBAP header instead: transaction id, protocol id = 0, length, unit id.
- RTU ↔ TCP gateways use the unit id as the device address on the RS-485 bus.

## Tools
```
mbpoll -m rtu -a 1 -b 9600 -P none -r 1 -c 2 -1 /dev/ttyUSB0
mbpoll -m tcp -a 1 -r 1 -c 10 -1 192.168.1.50
```
In mbpoll `-r 1` is the first register in one-based numbering (= address 0 in the frame), `-t 3` — input registers, `-t 0` — coils.

```python
from pymodbus.client import ModbusSerialClient

c = ModbusSerialClient(port="/dev/ttyUSB0", baudrate=9600, parity="N")
c.connect()
r = c.read_holding_registers(0, count=2, device_id=1)   # pymodbus < 3.10: slave=1
print(r.registers)
```

> [!TIP]
> This app's Serial monitor decodes Modbus RTU frames and checks the CRC — handy for sniffing traffic between a master and a device.
