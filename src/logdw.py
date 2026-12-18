#!/usr/bin/env python3
"""Print Android's liblog messages (socket logdw) as text (telephony M.2).

  logdw.py <socket path>

Digit sequences of IMEI/IMSI/ICCID length (14-20) are made unrecognizable:
identifiers of the device and the SIM do not belong in any log.
"""
import os
import re
import socket
import struct
import sys
import time

DIGITS = re.compile(r"(?<!\d)\d{14,20}(?!\d)")
path = sys.argv[1]
try:
    os.unlink(path)
except FileNotFoundError:
    pass
s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
s.bind(path)
os.chmod(path, 0o666)
while True:
    d = s.recv(65536)
    if len(d) < 13:
        continue
    _, tid, sec, ns = struct.unpack_from("<BHII", d)
    prio = "?" * 2 + "VDIWEF"
    p = d[11]
    parts = d[12:].split(b"\0")
    tag = parts[0].decode("utf-8", "replace")
    text = parts[1].decode("utf-8", "replace") if len(parts) > 1 else ""
    for z in DIGITS.sub("<id>", text).splitlines() or [""]:
        print("%s.%03d %5d %s %s: %s" % (time.strftime("%H:%M:%S", time.localtime(sec)),
              ns // 1000000, tid, prio[p] if p < len(prio) else "?", tag, z), flush=True)
