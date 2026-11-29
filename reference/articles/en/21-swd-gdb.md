# Debugging: SWD, JTAG, OpenOCD, GDB
<!-- category: Debugging; tags: swd jtag openocd gdb stlink jlink cmsis-dap debugprobe breakpoint hardfault cfsr debug; summary: How to connect a debug probe, run OpenOCD and GDB, set breakpoints and find the cause of a HardFault. -->

## Signals
| Signal | SWD | JTAG |
|---|---|---|
| Data | SWDIO | TMS (same pin), TDI, TDO |
| Clock | SWCLK | TCK (same pin) |
| Reset | NRST | nTRST, nRESET |
| Trace | SWO (on the TDO pin) | — |
| Reference voltage | VTref | VTref |

The SWD minimum is **SWDIO, SWCLK, GND**. Add VTref (so the probe knows the logic level) and NRST for connecting under reset.
Connectors: ARM Cortex Debug 10-pin 1.27 mm, JTAG 20-pin 2.54 mm, Tag-Connect TC2030 (just pads on the board).

## Probes
| Probe | OpenOCD config | Notes |
|---|---|---|
| ST-Link V2 / V3 | interface/stlink.cfg | cheap, reliable for STM32 |
| J-Link | interface/jlink.cfg | fast, supports nearly everything |
| CMSIS-DAP, DAPLink, Pico debugprobe | interface/cmsis-dap.cfg | open, any Cortex-M |
| ESP-PROG (FT2232H) | interface/ftdi/esp32_devkitj_v1.cfg | JTAG for the classic ESP32 |
| ESP32-S3 / C3 built-in | board/esp32s3-builtin.cfg | over the same USB, no probe needed |

## OpenOCD + GDB
Terminal 1 — the server:
```
openocd -f interface/stlink.cfg -f target/stm32f1x.cfg
```
Terminal 2 — the client:
```gdb
arm-none-eabi-gdb build/fw.elf
target extended-remote :3333
monitor reset halt
load
break main
continue
```

## GDB commands
| Command | What it does |
|---|---|
| `b file.c:42`, `b func` | breakpoint |
| `c`, `n`, `s`, `finish` | continue, next line, step into, step out |
| `bt` | call stack |
| `p var`, `p/x var`, `p *arr@10` | value, in hex, 10 array elements |
| `x/16xw 0x20000000` | dump 16 words of memory |
| `info registers` | CPU registers |
| `watch var` | stop when the variable changes |
| `display var` | show after every step |
| `monitor reset halt` | reset the chip through OpenOCD |

## Cause of a HardFault (Cortex-M3/M4/M7)
1. `b HardFault_Handler` and wait for the stop.
2. Status registers: `p/x *(uint32_t*)0xE000ED28` — **CFSR** (the cause), `0xE000ED2C` — HFSR, `0xE000ED38` — BFAR (the address on a BusFault).
3. The address of the faulting instruction is in the stack frame: `p/x ((uint32_t*)$sp)[6]` (if MSP was in use).
4. `info symbol <address>` or `addr2line -e fw.elf <address>` → function and line.

| CFSR bit | What happened |
|---|---|
| IACCVIOL / DACCVIOL | access to forbidden memory (MPU) |
| PRECISERR (BFAR valid) | read or write at a nonexistent address — often a NULL pointer + offset |
| IMPRECISERR | the same, but the address is unknown (buffered write) |
| UNDEFINSTR | unknown instruction — corrupted stack or function pointer |
| INVSTATE | jump to an address with bit 0 clear (not Thumb) |
| UNALIGNED / DIVBYZERO | unaligned access / division by zero (when the check is enabled) |

> [!TIP]
> This app's Serial monitor finds HardFaults and Guru Meditations in the log by itself and shows the function and line from the ELF file — often you don't even need GDB.

## If it won't connect
- Check VTref and the common ground; lower the clock: `-c "adapter speed 1000"`.
- The firmware disabled the SWD pins or went to sleep → connect under reset: `-c "reset_config srst_only connect_assert_srst"`.
- Read protection (RDP Level 1) — only a full erase helps, see [STM32](article:06-stm32).
