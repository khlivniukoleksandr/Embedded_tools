"""Декодери популярних протоколів для Serial-монітора."""
from .can import SlcanDecoder
from .fc import MspDecoder, SmartPortDecoder
from .gnss import GnssDecoder
from .mavlink import MavlinkDecoder
from .modbus import ModbusRtuDecoder
from .rc import CrsfDecoder, IbusDecoder, SbusDecoder

PROTOCOLS = [GnssDecoder, CrsfDecoder, MavlinkDecoder, MspDecoder, SbusDecoder, IbusDecoder, SmartPortDecoder,
             ModbusRtuDecoder, SlcanDecoder]
BY_KEY = {c.key: c for c in PROTOCOLS}
