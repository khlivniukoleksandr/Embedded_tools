import base64
import binascii
import struct

import pytest

from firmware import esp_extra as x

esp_core = pytest.importorskip("esp_coredump.corefile.elf")


def _make_dump(tmp_path):
    from esp_coredump.corefile.elf import ElfFile, ESPCoreDumpElfFile, EspTaskStatus
    from esp_coredump.corefile.loader import EspCoreDumpLoader, EspCoreDumpV2Header
    from esp_coredump.corefile.xtensa import PrStatus
    note = EspCoreDumpLoader._build_note_section

    def prstatus(tcb, regs):
        return PrStatus.build(dict(si_signo=0, si_code=0, si_errno=0, pr_cursig=0, pr_pad0=0, pr_sigpend=0,
                                   pr_sighold=0, pr_pid=tcb, pr_ppid=0, pr_pgrp=0, pr_sid=0, pr_utime=0, pr_stime=0,
                                   pr_cutime=0, pr_cstime=0)) + struct.pack(f"<{len(regs)}I", *regs)

    def task(i, tcb, name):
        return EspTaskStatus.build(dict(task_index=i, task_flags=0, task_tcb_addr=tcb, task_stack_start=0x3fc90000,
                                        task_stack_len=0x400, task_name=name.ljust(16, b"\0")))
    notes = (note("CORE", 1, prstatus(0x3fc8a000, [0x42000a10, 0x42000b20, 0x3fc8f000] + [0] * 29))
             + note("CORE", 1, prstatus(0x3fc8b000, [0x40380100, 0x40380200, 0x3fc91000] + [0] * 29))
             + note("TASK_INFO", ESPCoreDumpElfFile.PT_ESP_TASK_INFO, task(0, 0x3fc8a000, b"main"))
             + note("TASK_INFO", ESPCoreDumpElfFile.PT_ESP_TASK_INFO, task(1, 0x3fc8b000, b"IDLE"))
             + note("EXTRA_INFO", ESPCoreDumpElfFile.PT_ESP_EXTRA_INFO,
                    struct.pack("<5I", 0x3fc8a000, 0x342, 5, 0x343, 0xdeadbeef))
             + note("ESP_PANIC_DETAILS", ESPCoreDumpElfFile.PT_ESP_PANIC_DETAILS,
                    b"Guru Meditation Error: Core 0 panic'ed (Load access fault)\0"))
    elf = ESPCoreDumpElfFile(e_type=ElfFile.ET_CORE, e_machine=243)
    elf.add_segment(0, notes, ElfFile.PT_NOTE, 0)
    elf.add_segment(0x3fc8f000, b"\0" * 64, ElfFile.PT_LOAD, 6)
    p = tmp_path / "core.elf"
    elf.dump(str(p))
    data = p.read_bytes()
    ver = (5 << 16) | EspCoreDumpLoader.ELF_CRC32_V2      # ESP32-C3
    hdr = EspCoreDumpV2Header.build(dict(tot_len=EspCoreDumpV2Header.sizeof() + len(data) + 4, ver=ver,
                                         task_num=2, tcbsz=0, segs_num=1))
    return hdr + data + struct.pack("<I", binascii.crc32(hdr + data) & 0xffffffff)


def test_decode_riscv_coredump(tmp_path):
    info = x.decode_coredump(_make_dump(tmp_path) + b"\xff" * 1000)
    assert "Load access fault" in info.panic
    assert info.excvaddr == 0xdeadbeef
    names = [t.name for t in info.tasks]
    assert names == ["main", "IDLE"]
    crashed = [t for t in info.tasks if t.crashed]
    assert len(crashed) == 1 and crashed[0].name == "main" and crashed[0].pc == 0x42000a10


def test_coredump_from_uart_log(tmp_path):
    raw = _make_dump(tmp_path)
    b64 = base64.b64encode(raw).decode()
    log = ("boot...\n================= CORE DUMP START =================\n"
           + "\n".join(b64[i:i + 76] for i in range(0, len(b64), 76))
           + "\n================= CORE DUMP END =================\nrst:0xc\n")
    extracted = x.extract_b64_from_log(log)
    assert extracted == raw
    assert [t.name for t in x.decode_coredump(extracted).tasks] == ["main", "IDLE"]


def test_empty_flash_rejected():
    assert x.is_empty_flash(b"\xff" * 4096)
    with pytest.raises(ValueError):
        x.decode_coredump(b"\xff" * 4096)
