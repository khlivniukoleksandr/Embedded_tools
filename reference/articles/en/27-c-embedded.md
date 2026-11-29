# C for microcontrollers: bits, volatile, structs
<!-- category: Software; tags: c bit mask volatile packed struct endianness register fixed point overflow const progmem; summary: Bit operations on registers, when volatile is needed, packing structs, byte order and integer traps. -->

## Bits
```c
REG |=  (1u << 5);                 // set bit 5
REG &= ~(1u << 5);                 // clear
REG ^=  (1u << 5);                 // toggle
if (REG & (1u << 5)) { }           // test
REG = (REG & ~(0x7u << 4)) | ((val & 0x7u) << 4);   // write a 3-bit field at position 4
```
- Use **unsigned** types (`1u`, `uint32_t`): `1 << 31` on an `int` is undefined behavior.
- A handy macro: `#define BIT(n) (1UL << (n))`.

## volatile
Needed for:
- variables changed by an interrupt (`volatile bool flag;`);
- hardware registers (`*(volatile uint32_t *)0x40020014`);
- memory written by DMA.

Without `volatile` an optimizing compiler may read the variable once — and `while (!flag);` hangs forever.

> [!WARNING]
> `volatile` doesn't make an operation atomic. `counter++` in both an interrupt and the main code can lose increments, and on 8-bit AVR even reading a `uint16_t` takes two instructions. Disable interrupts around the access or use `<stdatomic.h>`.

## Structs and alignment
```c
struct __attribute__((packed)) frame {   // exactly as in the protocol, no padding
    uint8_t  id;
    uint16_t value;      // without packed there would be 1 padding byte before it
    uint32_t ts;
};
_Static_assert(sizeof(struct frame) == 7, "frame size");
```
- Cortex-M0 doesn't support unaligned access: a pointer to a field of a packed struct → HardFault.
- For protocols it's safer to parse the buffer byte by byte than to cast it to a struct.

## Byte order
ARM, ESP32, RISC-V, AVR, x86 are **little-endian**; network protocols and Modbus are **big-endian**.
```c
static inline uint16_t be16(const uint8_t *p) { return (uint16_t)(p[0] << 8 | p[1]); }
static inline uint32_t le32(const uint8_t *p) {
    return p[0] | p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}
```

## Integer traps
| Code | Problem |
|---|---|
| `for (uint8_t i = 0; i < 256; i++)` | endless loop: 255 + 1 = 0 |
| `uint32_t ms = 1000 * 60 * 60;` on AVR | `int` is 16-bit there — it overflows before the assignment; write `1000UL` |
| `if (millis() > start + 1000)` | breaks when the counter wraps (~49.7 days) |
| `if (millis() - start >= 1000)` | correct even across the wrap |
| `uint16_t x = a * b;` (a, b are uint8_t) | the multiply happens in `int`, the result is silently truncated to 16 bits |
| `if (-1 < sizeof(x))` | false: −1 is converted to a huge unsigned value |
| `float t = 5 / 2;` | 2.0 — integer division, write `5.0f / 2` |

## Fixed point instead of float
On MCUs without an FPU (AVR, Cortex-M0) `float` is slow and big. Store the value multiplied by 10, 100 or 2^n:
```c
int32_t t_centi = raw * 625 / 100;   // DS18B20: 1 LSB = 0.0625 °C → hundredths of a degree
printf("%ld.%02ld C\n", t_centi / 100, labs(t_centi % 100));
```

## Memory
- `const` tables on ARM live in flash and take no RAM. On AVR flash is a separate address space: you need `PROGMEM` and `pgm_read_byte()`, and `F("text")` for strings in Arduino.
- A `static` variable inside a function keeps its value between calls and lives in .bss/.data, not on the stack.
- Large local arrays sit on the stack; on MCUs with a 1…4 KB stack make them `static` or global.
- Dynamic memory (`malloc`) fragments in long-running devices — allocate everything at startup.
