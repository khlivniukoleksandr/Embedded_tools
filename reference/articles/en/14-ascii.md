# ASCII, control characters, ANSI colors
<!-- category: Software; tags: ascii hex control characters cr lf escape ansi color terminal; summary: Control characters, line endings and ANSI colors in the terminal. -->

## Control characters
| Hex | Dec | Name | Escape | Where you see it |
|---|---|---|---|---|
| 00 | 0 | NUL | `\0` | end of a C string |
| 02 | 2 | STX | | start of frame in protocols |
| 03 | 3 | ETX | | end of frame; Ctrl+C |
| 04 | 4 | EOT | | Ctrl+D — end of input |
| 06 | 6 | ACK | | acknowledge |
| 07 | 7 | BEL | `\a` | bell |
| 08 | 8 | BS | `\b` | Backspace |
| 09 | 9 | TAB | `\t` | |
| 0A | 10 | LF | `\n` | new line (Linux) |
| 0D | 13 | CR | `\r` | carriage return; Windows uses `\r\n` |
| 15 | 21 | NAK | | negative acknowledge |
| 1A | 26 | SUB | | Ctrl+Z |
| 1B | 27 | ESC | `\x1b` | start of an ANSI sequence |
| 7F | 127 | DEL | | |

Printable characters — **0x20 (space) … 0x7E (~)**. Digits: 0x30…0x39. "A" = 0x41, "a" = 0x61 (difference 0x20).

## ANSI terminal colors
`\x1b[<code>m`: 0 — reset, 1 — bold, 30…37 — text color, 40…47 — background, 90…97 — bright.

| Code | Color |
|---|---|
| 30 / 90 | black / grey |
| 31 / 91 | red |
| 32 / 92 | green |
| 33 / 93 | yellow |
| 34 / 94 | blue |
| 35 / 95 | magenta |
| 36 / 96 | cyan |
| 37 / 97 | white |

```c
printf("\x1b[32mOK\x1b[0m\n");          // green "OK"
printf("\x1b[2J\x1b[H");                // clear screen
```
The app's Serial monitor renders ANSI colors.
