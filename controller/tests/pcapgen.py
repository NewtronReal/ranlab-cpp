"""Test helpers: frames and pcapng files built by hand (independent of netd)."""

from __future__ import annotations

import struct


def block(btype: int, body: bytes, order: str = "<") -> bytes:
    body += b"\0" * (-len(body) % 4)
    total = 12 + len(body)
    return struct.pack(order + "II", btype, total) + body + struct.pack(order + "I", total)


def option(code: int, value: bytes, order: str = "<") -> bytes:
    return struct.pack(order + "HH", code, len(value)) + value + b"\0" * (-len(value) % 4)


def section(ifname: str = "rltest", tsresol: int | None = 9, order: str = "<") -> bytes:
    shb = block(0x0A0D0D0A, struct.pack(order + "IHHq", 0x1A2B3C4D, 1, 0, -1), order)
    opts = option(2, ifname.encode(), order)
    if tsresol is not None:
        opts += option(9, bytes([tsresol]), order)
    opts += struct.pack(order + "HH", 0, 0)
    return shb + block(1, struct.pack(order + "HHI", 1, 0, 262144) + opts, order)


def packet(data: bytes, ts: int, direction: int = 1, order: str = "<") -> bytes:
    body = struct.pack(order + "5I", 0, ts >> 32, ts & 0xFFFFFFFF, len(data), len(data))
    body += data + b"\0" * (-len(data) % 4)
    body += option(2, struct.pack(order + "I", direction), order) + struct.pack(order + "HH", 0, 0)
    return block(6, body, order)


def eth(etype: int, payload: bytes, vlans: tuple[tuple[int, int], ...] = ()) -> bytes:
    """dst ff:..., src 02:00:00:00:00:01, optional (vid, pcp) tags, then the type."""
    out = b"\xff" * 6 + bytes.fromhex("020000000001")
    for vid, pcp in vlans:
        out += struct.pack("!HH", 0x8100, (pcp << 13) | vid)
    return out + struct.pack("!H", etype) + payload


def ipv4(proto: int, payload: bytes, src: str = "10.0.0.1", dst: str = "10.0.0.2") -> bytes:
    import ipaddress

    hdr = struct.pack(
        "!BBHHHBBH4s4s", 0x45, 0, 20 + len(payload), 0, 0, 64, proto, 0,
        ipaddress.IPv4Address(src).packed, ipaddress.IPv4Address(dst).packed,
    )  # fmt: skip
    return hdr + payload
