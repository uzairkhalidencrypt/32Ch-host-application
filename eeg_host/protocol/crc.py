"""
CRC-16/CCITT-FALSE implementation.

Parameters:
  poly   = 0x1021
  init   = 0xFFFF
  RefIn  = False
  RefOut = False
  XorOut = 0x0000

Standard check: crc16_ccitt_false(b"123456789") == 0x29B1 (wire LE: b"\\xB1\\x29").
"""

import binascii


def crc16_ccitt_false(data: bytes | bytearray | memoryview) -> int:
    """Compute CRC-16/CCITT-FALSE using C-accelerated binascii.crc_hqx."""
    return binascii.crc_hqx(data, 0xFFFF)
