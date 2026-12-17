"""Sends a few eCPRI and PTP frames out of an interface (run inside a node's
network namespace by the fabric scenario). Usage: send_fronthaul.py IFACE"""

import socket
import struct
import sys


def main() -> None:
    iface = sys.argv[1]
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
    s.bind((iface, 0))
    src = s.getsockname()[4]
    dst = bytes.fromhex("011b19000000")  # the PTP multicast address
    for seq in range(3):
        # eCPRI rev 1, IQ data: PC_ID 0x0102, SEQ_ID seq, then 8 bytes of "IQ".
        body = bytes([0x10, 0x00]) + struct.pack("!HHBB", 12, 0x0102, seq, 0x80) + b"\x11" * 8
        s.send(dst + src + struct.pack("!H", 0xAEFE) + body.ljust(46, b"\0"))
        ptp = bytearray(64)  # Announce, version 2, length 64, domain 24
        ptp[0], ptp[1], ptp[4] = 0x0B, 0x02, 24
        ptp[2:4] = struct.pack("!H", 64)
        ptp[30:32] = struct.pack("!H", 100 + seq)
        s.send(dst + src + struct.pack("!H", 0x88F7) + bytes(ptp))


if __name__ == "__main__":
    main()
