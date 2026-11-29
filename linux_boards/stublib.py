"""Порожня спільна бібліотека ARM (ELF32, EABI5 hard-float) з потрібним SONAME — без крос-компілятора.

Навіщо: в образах Luckfox Pico (Buildroot 2023.02, липень 2024) OpenSSH зібрано з залежністю libmd.so.0, але саму
бібліотеку в rootfs не поклали — sshd, ssh-keygen і sftp-server не запускаються («can't load library 'libmd.so.0'»).
Жодного символу з libmd ці програми не імпортують (лише запис DT_NEEDED), тож завантажувачу uClibc досить файлу
з таким SONAME: порожня таблиця символів, хеш-таблиця, секція DYNAMIC."""
import struct

EM_ARM = 40
EF_ARM_EABI5_HARD = 0x05000400
PT_LOAD, PT_DYNAMIC = 1, 2
DT_NULL, DT_HASH, DT_STRTAB, DT_SYMTAB, DT_STRSZ, DT_SYMENT, DT_SONAME = 0, 4, 5, 6, 10, 11, 14


def empty_shared_object(soname="libmd.so.0", machine=EM_ARM, flags=EF_ARM_EABI5_HARD):
    ehsize, phsize, nph = 52, 32, 2
    off = ehsize + phsize * nph
    dynsym_off = off
    dynsym = b"\0" * 16                                   # STN_UNDEF
    dynstr_off = dynsym_off + len(dynsym)
    dynstr = b"\0" + soname.encode() + b"\0"
    hash_off = (dynstr_off + len(dynstr) + 3) & ~3
    hash_ = struct.pack("<4I", 1, 1, 0, 0)                 # nbucket=1, nchain=1, bucket[0]=0, chain[0]=0
    dyn_off = (hash_off + len(hash_) + 7) & ~7
    entries = [(DT_HASH, hash_off), (DT_STRTAB, dynstr_off), (DT_SYMTAB, dynsym_off), (DT_STRSZ, len(dynstr)),
               (DT_SYMENT, 16), (DT_SONAME, 1), (DT_NULL, 0)]
    dyn = b"".join(struct.pack("<iI", t, v) for t, v in entries)
    size = dyn_off + len(dyn)

    ident = b"\x7fELF" + bytes([1, 1, 1, 0]) + b"\0" * 8   # ELFCLASS32, LSB, EV_CURRENT, SYSV
    eh = ident + struct.pack("<HHIIIIIHHHHHH", 3, machine, 1, 0, ehsize, 0, flags,
                             ehsize, phsize, nph, 40, 0, 0)  # ET_DYN, без секцій
    ph_load = struct.pack("<8I", PT_LOAD, 0, 0, 0, size, size, 4 | 2, 0x1000)     # R|W
    ph_dyn = struct.pack("<8I", PT_DYNAMIC, dyn_off, dyn_off, dyn_off, len(dyn), len(dyn), 4 | 2, 4)
    body = bytearray(size)
    body[:len(eh)] = eh
    body[ehsize:ehsize + phsize] = ph_load
    body[ehsize + phsize:off] = ph_dyn
    body[dynsym_off:dynsym_off + 16] = dynsym
    body[dynstr_off:dynstr_off + len(dynstr)] = dynstr
    body[hash_off:hash_off + 16] = hash_
    body[dyn_off:dyn_off + len(dyn)] = dyn
    return bytes(body)
