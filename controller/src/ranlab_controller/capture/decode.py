"""Light decoders: one summary line per frame, for the packet list.

Deliberately shallow: Ethernet, 802.1Q/802.1ad tags, ARP, IPv4/IPv6 with ICMP,
UDP and TCP ports, the eCPRI common header and the PTP message type. Deep,
field-by-field decoding is tshark's job (``/decode``). Every read is bounds-
checked: a short or odd frame gives a shorter summary, never an exception.
"""

from __future__ import annotations

import ipaddress
import struct
from typing import Any

ETH_VLAN = {0x8100, 0x88A8}
ECPRI_TYPES = {
    0: "IQ Data",
    1: "Bit Sequence",
    2: "Real-Time Control",
    3: "Generic Data Transfer",
    4: "Remote Memory Access",
    5: "One-Way Delay Measurement",
    6: "Remote Reset",
    7: "Event Indication",
}
PTP_TYPES = {
    0x0: "Sync",
    0x1: "Delay_Req",
    0x2: "Pdelay_Req",
    0x3: "Pdelay_Resp",
    0x8: "Follow_Up",
    0x9: "Delay_Resp",
    0xA: "Pdelay_Resp_Follow_Up",
    0xB: "Announce",
    0xC: "Signaling",
    0xD: "Management",
}
ICMP4 = {0: "echo reply", 3: "unreachable", 8: "echo request", 11: "time exceeded"}
ICMP6 = {
    1: "unreachable",
    128: "echo request",
    129: "echo reply",
    133: "router solicitation",
    134: "router advertisement",
    135: "neighbor solicitation",
    136: "neighbor advertisement",
    143: "MLDv2 report",
}
TCP_FLAGS = "FSRPAU"  # FIN SYN RST PSH ACK URG, bits 0..5
PTP_UDP_PORTS = {319, 320}


def _mac(b: bytes) -> str:
    return ":".join(f"{x:02x}" for x in b)


def _u16(b: bytes, off: int) -> int | None:
    return struct.unpack_from("!H", b, off)[0] if off + 2 <= len(b) else None


def summarize(frame: bytes) -> dict[str, Any]:
    """``{"src", "dst", "vlans": [{"id", "pcp"}], "ethertype", "protocol", "info"}``."""
    out: dict[str, Any] = {"vlans": [], "ethertype": None, "protocol": "?", "info": ""}
    if len(frame) < 14:
        out["info"] = f"runt frame ({len(frame)} bytes)"
        return out
    out["dst"], out["src"] = _mac(frame[0:6]), _mac(frame[6:12])
    off = 12
    etype = _u16(frame, off)
    while etype in ETH_VLAN:
        tci = _u16(frame, off + 2)
        inner = _u16(frame, off + 4)
        if tci is None or inner is None:
            out["info"] = "truncated VLAN tag"
            return out
        out["vlans"].append({"id": tci & 0x0FFF, "pcp": tci >> 13})
        off += 4
        etype = inner
    assert etype is not None
    out["ethertype"] = f"0x{etype:04x}"
    payload = frame[off + 2 :]
    if etype < 0x0600:
        out["protocol"], out["info"] = "LLC", f"802.3 length {etype}"
    elif etype == 0x0806:
        out["protocol"], out["info"] = "ARP", _arp(payload)
    elif etype == 0x0800:
        out["protocol"], out["info"] = _ipv4(payload)
    elif etype == 0x86DD:
        out["protocol"], out["info"] = _ipv6(payload)
    elif etype == 0xAEFE:
        out["protocol"], out["info"] = "eCPRI", _ecpri(payload)
    elif etype == 0x88F7:
        out["protocol"], out["info"] = "PTP", _ptp(payload)
    elif etype == 0x88CC:
        out["protocol"], out["info"] = "LLDP", "link layer discovery"
    else:
        out["protocol"], out["info"] = "Ethernet", f"ethertype 0x{etype:04x}"
    return out


def _arp(p: bytes) -> str:
    if len(p) < 28:
        return "truncated"
    op = _u16(p, 6)
    sha, spa, tpa = p[8:14], ipaddress.IPv4Address(p[14:18]), ipaddress.IPv4Address(p[24:28])
    if op == 1:
        return f"who has {tpa}? tell {spa}"
    if op == 2:
        return f"{spa} is at {_mac(sha)}"
    return f"op {op}"


def _ports(proto: str, p: bytes) -> tuple[str, str]:
    sport, dport = _u16(p, 0), _u16(p, 2)
    if sport is None or dport is None:
        return proto, "truncated"
    if proto == "UDP" and (sport in PTP_UDP_PORTS or dport in PTP_UDP_PORTS):
        return "PTP", f"{_ptp(p[8:])} (UDP {dport})"
    info = f"{sport} → {dport}"
    if proto == "TCP" and len(p) >= 14:
        flags = "".join(c for i, c in enumerate(TCP_FLAGS) if p[13] & (1 << i))
        info += f" [{flags}]"
    return proto, info


def _ipv4(p: bytes) -> tuple[str, str]:
    if len(p) < 20 or p[0] >> 4 != 4:
        return "IPv4", "truncated"
    ihl = (p[0] & 0x0F) * 4
    src, dst = ipaddress.IPv4Address(p[12:16]), ipaddress.IPv4Address(p[16:20])
    proto, rest = p[9], p[ihl:]
    if proto == 1:
        kind = ICMP4.get(rest[0], f"type {rest[0]}") if rest else "truncated"
        return "ICMP", f"{src} → {dst} {kind}"
    if proto in (6, 17):
        name, info = _ports("TCP" if proto == 6 else "UDP", rest)
        return name, f"{src} → {dst} {info}"
    return "IPv4", f"{src} → {dst} protocol {proto}"


def _ipv6(p: bytes) -> tuple[str, str]:
    if len(p) < 40 or p[0] >> 4 != 6:
        return "IPv6", "truncated"
    src, dst = ipaddress.IPv6Address(p[8:24]), ipaddress.IPv6Address(p[24:40])
    nh, rest = p[6], p[40:]
    if nh == 0 and len(rest) >= 8:  # hop-by-hop options (MLD uses them): skip once
        nh, rest = rest[0], rest[(rest[1] + 1) * 8 :]
    if nh == 58:
        kind = ICMP6.get(rest[0], f"type {rest[0]}") if rest else "truncated"
        return "ICMPv6", f"{src} → {dst} {kind}"
    if nh in (6, 17):
        name, info = _ports("TCP" if nh == 6 else "UDP", rest)
        return name, f"{src} → {dst} {info}"
    return "IPv6", f"{src} → {dst} next header {nh}"


def _ecpri(p: bytes) -> str:
    # Common header: revision (4 bits) | reserved (3) | C (1); message type;
    # payload size (16 bits). Then, for IQ data and real-time control, the
    # PC_ID/RTC_ID and SEQ_ID (16 bits each).
    if len(p) < 4:
        return "truncated"
    rev, concat = p[0] >> 4, p[0] & 1
    mtype, size = p[1], _u16(p, 2)
    info = f"rev {rev} {ECPRI_TYPES.get(mtype, f'type {mtype}')} payload {size}"
    if mtype in (0, 2) and len(p) >= 8:
        info += f" {'pc_id' if mtype == 0 else 'rtc_id'}=0x{_u16(p, 4):04x} seq={p[6]}"
    if concat:
        info += " (concatenated)"
    return info


def _ptp(p: bytes) -> str:
    # messageType is the low nibble of byte 0; versionPTP the low nibble of byte 1;
    # domainNumber byte 4; sequenceId bytes 30-31.
    if len(p) < 34:
        return "truncated"
    kind = PTP_TYPES.get(p[0] & 0x0F, f"type {p[0] & 0x0F}")
    return f"v{p[1] & 0x0F} {kind} domain {p[4]} seq {_u16(p, 30)}"
