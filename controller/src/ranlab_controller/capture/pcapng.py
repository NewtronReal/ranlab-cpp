"""A pcapng reader, just enough for what netd writes (and what Wireshark writes).

Blocks are ``type | total length | body | total length``, 4-byte aligned. A
Section Header Block (SHB) starts each section and fixes the byte order with its
magic 0x1A2B3C4D; Interface Description Blocks (IDB) number the interfaces of the
section from 0; Enhanced Packet Blocks (EPB) carry frames. Unknown blocks are
skipped, which is what the format asks readers to do.

Input is treated as untrusted: every length is checked against what is left,
and a malformed block raises PcapngError instead of reading out of bounds.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from dataclasses import dataclass

SHB, IDB, EPB = 0x0A0D0D0A, 0x00000001, 0x00000006
MAGIC = 0x1A2B3C4D
OPT_END, IF_NAME, IF_TSRESOL, EPB_FLAGS = 0, 2, 9, 2


class PcapngError(ValueError):
    pass


@dataclass(frozen=True)
class Packet:
    ts_ns: int  # nanoseconds since the epoch
    interface: str
    direction: str  # "in", "out" or "" (from the EPB flags)
    data: bytes  # the captured bytes
    length: int  # the length on the wire


@dataclass
class _Iface:
    name: str = ""
    ts_units_per_s: int = 1_000_000  # pcapng's default: microseconds


def _options(body: bytes, order: str) -> Iterator[tuple[int, bytes]]:
    off = 0
    while off + 4 <= len(body):
        code, length = struct.unpack_from(order + "HH", body, off)
        off += 4
        if code == OPT_END:
            return
        if off + length > len(body):
            raise PcapngError("option runs past its block")
        yield code, body[off : off + length]
        off += length + (-length % 4)


def _tsresol(value: bytes) -> int:
    if len(value) != 1:
        raise PcapngError("if_tsresol must be one byte")
    v = value[0]
    exp = v & 0x7F
    if exp > 18:  # beyond nanoseconds-of-nanoseconds: not a real clock
        raise PcapngError(f"unsupported if_tsresol {v:#x}")
    return 2**exp if v & 0x80 else 10**exp  # top bit: a power of two, else of ten


def read_packets(buf: bytes) -> Iterator[Packet]:
    """Every packet in ``buf`` (one or more concatenated sections), in order."""
    off = 0
    order = "<"
    ifaces: list[_Iface] = []
    seen_shb = False
    while off < len(buf):
        if off + 12 > len(buf):
            raise PcapngError(f"truncated block header at {off}")
        # The SHB's type is a byte palindrome (0A 0D 0D 0A), so it can be found before
        # the byte order is known. Every other type is read in the section's order.
        is_shb = buf[off : off + 4] == b"\x0a\x0d\x0d\x0a"
        btype = SHB if is_shb else struct.unpack_from(order + "I", buf, off)[0]
        if btype == SHB:
            (magic,) = struct.unpack_from("<I", buf, off + 8)
            if magic == MAGIC:
                order = "<"
            elif magic == struct.unpack("<I", struct.pack(">I", MAGIC))[0]:
                order = ">"
            else:
                raise PcapngError(f"bad byte-order magic at {off}")
            ifaces = []  # interface ids restart in every section
            seen_shb = True
        elif not seen_shb:
            raise PcapngError("not a pcapng file (no section header)")
        (total,) = struct.unpack_from(order + "I", buf, off + 4)
        if total < 12 or total % 4 or off + total > len(buf):
            raise PcapngError(f"bad block length {total} at {off}")
        (trailer,) = struct.unpack_from(order + "I", buf, off + total - 4)
        if trailer != total:
            raise PcapngError(f"block lengths disagree at {off}")
        body = buf[off + 8 : off + total - 4]
        off += total
        if btype == SHB:
            continue
        if btype == IDB:
            if len(body) < 8:
                raise PcapngError("short interface block")
            iface = _Iface()
            for code, value in _options(body[8:], order):
                if code == IF_NAME:
                    iface.name = value.rstrip(b"\0").decode("utf-8", "replace")
                elif code == IF_TSRESOL:
                    iface.ts_units_per_s = _tsresol(value)
            ifaces.append(iface)
        elif btype == EPB:
            if len(body) < 20:
                raise PcapngError("short packet block")
            if_id, hi, lo, caplen, origlen = struct.unpack_from(order + "5I", body, 0)
            if if_id >= len(ifaces):
                raise PcapngError(f"packet for undeclared interface {if_id}")
            if 20 + caplen > len(body):
                raise PcapngError("packet data runs past its block")
            data = bytes(body[20 : 20 + caplen])
            direction = ""
            for code, value in _options(body[20 + caplen + (-caplen % 4) :], order):
                if code == EPB_FLAGS and len(value) == 4:
                    bits = struct.unpack(order + "I", value)[0] & 0b11
                    direction = {1: "in", 2: "out"}.get(bits, "")
            iface = ifaces[if_id]
            ticks = (hi << 32) | lo
            ts_ns = ticks * 1_000_000_000 // iface.ts_units_per_s
            yield Packet(ts_ns, iface.name, direction, data, origlen)
        # other block types: skipped


# -- writing (a small file for tshark: one section, one interface) -------------------


def _block(btype: int, body: bytes) -> bytes:
    body += b"\0" * (-len(body) % 4)
    total = 12 + len(body)
    return struct.pack("<II", btype, total) + body + struct.pack("<I", total)


def _option(code: int, value: bytes) -> bytes:
    return struct.pack("<HH", code, len(value)) + value + b"\0" * (-len(value) % 4)


_END = struct.pack("<HH", OPT_END, 0)
_DIRECTION_BITS = {"in": 1, "out": 2}


def write_packets(packets: list[Packet], interface: str = "") -> bytes:
    """One little-endian section with nanosecond timestamps holding ``packets``."""
    out = _block(SHB, struct.pack("<IHHq", MAGIC, 1, 0, -1) + _END)
    opts = _option(IF_NAME, interface.encode()) if interface else b""
    out += _block(
        IDB, struct.pack("<HHI", 1, 0, 262144) + opts + _option(IF_TSRESOL, b"\x09") + _END
    )
    for p in packets:
        flags = _DIRECTION_BITS.get(p.direction, 0)
        body = struct.pack(
            "<5I", 0, p.ts_ns >> 32, p.ts_ns & 0xFFFFFFFF, len(p.data), max(p.length, len(p.data))
        )
        body += p.data + b"\0" * (-len(p.data) % 4)
        body += _option(EPB_FLAGS, struct.pack("<I", flags)) + _END
        out += _block(EPB, body)
    return out
