"""The pcapng reader and the light decoders."""

from __future__ import annotations

import ipaddress
import struct

import pytest
from pcapgen import eth, ipv4, packet, section
from ranlab_controller.capture import PcapngError, read_packets, summarize


def test_reader_handles_sections_resolutions_and_byte_orders():
    f1, f2 = eth(0x0800, b"x" * 46), eth(0x0806, b"y" * 46)
    data = (
        section("rlaaa", tsresol=9) + packet(f1, 1_700_000_000_000_000_001, direction=1)
        + section("rlbbb", tsresol=None) + packet(f2, 1_700_000_000_000_002, direction=2)
        + section("rlccc", order=">") + packet(f1, 5, direction=0, order=">")
    )  # fmt: skip
    pkts = list(read_packets(data))
    assert [(p.interface, p.direction, p.data) for p in pkts] == [
        ("rlaaa", "in", f1),
        ("rlbbb", "out", f2),
        ("rlccc", "", f1),
    ]
    assert pkts[0].ts_ns == 1_700_000_000_000_000_001
    assert pkts[1].ts_ns == 1_700_000_000_000_002_000  # default resolution: microseconds
    assert pkts[2].ts_ns == 5  # big-endian section, read through its own magic


def test_unknown_blocks_are_skipped():
    from pcapgen import block

    data = section() + block(0x00000BAD, b"whatever") + packet(eth(0x0800, b""), 1)
    assert len(list(read_packets(data))) == 1


@pytest.mark.parametrize(
    "damage",
    [
        lambda d: d[:-3],  # truncated
        lambda d: d[:-4] + struct.pack("<I", 999),  # trailing length disagrees
        lambda d: b"\0" * 12 + d,  # no section header first
        lambda d: d[:4] + struct.pack("<I", 7) + d[8:],  # length not a multiple of 4
    ],
)
def test_malformed_input_raises_cleanly(damage):
    data = section() + packet(eth(0x0800, b"z" * 40), 1)
    with pytest.raises(PcapngError):
        list(read_packets(damage(data)))


def test_packet_for_an_undeclared_interface():
    from pcapgen import block

    shb = section()[: struct.unpack_from("<I", section(), 4)[0]]  # the SHB alone
    with pytest.raises(PcapngError, match="undeclared"):
        list(read_packets(shb + packet(eth(0x0800, b""), 1)))
    assert block  # imported for symmetry with the test above


def test_ecpri_iq_data_on_a_tagged_frame():
    ecpri = bytes([0x10, 0x00]) + struct.pack("!H", 1200) + struct.pack("!HBB", 0x0102, 7, 0x80)
    s = summarize(eth(0xAEFE, ecpri + b"\0" * 40, vlans=((100, 5),)))
    assert s["vlans"] == [{"id": 100, "pcp": 5}]
    assert (s["ethertype"], s["protocol"]) == ("0xaefe", "eCPRI")
    assert s["info"] == "rev 1 IQ Data payload 1200 pc_id=0x0102 seq=7"


def test_ptp_on_ethernet_and_over_udp():
    ptp = bytearray(44)
    ptp[0], ptp[1], ptp[4] = 0x0B, 0x02, 24  # Announce, v2, domain 24
    ptp[30:32] = struct.pack("!H", 4242)
    s = summarize(eth(0x88F7, bytes(ptp)))
    assert (s["protocol"], s["info"]) == ("PTP", "v2 Announce domain 24 seq 4242")
    udp = struct.pack("!HHHH", 320, 320, 8 + len(ptp), 0) + bytes(ptp)
    s = summarize(eth(0x0800, ipv4(17, udp)))
    assert s["protocol"] == "PTP" and "Announce" in s["info"] and "UDP 320" in s["info"]


def test_arp_icmp_tcp_and_qinq():
    arp = struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1) + bytes.fromhex("020000000001")
    arp += ipaddress.IPv4Address("10.0.0.1").packed + b"\0" * 6
    arp += ipaddress.IPv4Address("10.0.0.2").packed
    assert summarize(eth(0x0806, arp))["info"] == "who has 10.0.0.2? tell 10.0.0.1"
    icmp = summarize(eth(0x0800, ipv4(1, bytes([8, 0]) + b"\0" * 6)))
    assert (icmp["protocol"], icmp["info"]) == ("ICMP", "10.0.0.1 → 10.0.0.2 echo request")
    tcp = struct.pack("!HHIIBBHHH", 830, 40000, 0, 0, 0x50, 0x12, 0, 0, 0)  # NETCONF, SYN+ACK
    s = summarize(eth(0x0800, ipv4(6, tcp)))
    assert (s["protocol"], s["info"]) == ("TCP", "10.0.0.1 → 10.0.0.2 830 → 40000 [SA]")
    qinq = eth(0x0800, ipv4(1, bytes([0, 0])), vlans=((10, 0), (20, 3)))
    qinq = qinq[:12] + b"\x88\xa8" + qinq[14:]  # outer tag is 802.1ad
    assert [v["id"] for v in summarize(qinq)["vlans"]] == [10, 20]


def test_short_and_odd_frames_never_raise():
    for frame in [b"", b"\x01" * 13, eth(0x0800, b"\x45"), eth(0x86DD, b"\x60" * 10),
                  eth(0xAEFE, b"\x10"), eth(0x88F7, b"\x00" * 10), eth(0x002E, b"llc"),
                  eth(0x0806, b"\0" * 5), eth(0x8100, b"\x00")]:  # fmt: skip
        s = summarize(frame)
        assert isinstance(s["info"], str)
