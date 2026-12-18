#!/usr/bin/env python3
"""AT commands to the modem (channel umts_router): at.py [-t seconds] COMMAND... (telephony M.2, as root)

Digit sequences of IMEI/IMSI/ICCID length are made unrecognizable. No commands
that write identifiers (AT+EGMR, AT+GOOGSETNV ...) - the script rejects them.
"""
import os
import re
import select
import sys
import time

FORBIDDEN = re.compile(r"EGMR|SETNV|NVRESET|FACTORY|WIPE|ERASE|IMEI\s*=|CGSN\s*=|\+CLCK|\+CPWD|\+CPIN\s*=|\+CPUK", re.I)
arg = sys.argv[1:]
wait = 3.0
if arg[:1] == ["-t"]:
    wait = float(arg[1])
    arg = arg[2:]
fd = os.open("/dev/umts_router", os.O_RDWR | os.O_NONBLOCK)


def read(seconds, until_end=True):
    buf, end = b"", time.monotonic() + seconds
    while time.monotonic() < end:
        if select.select([fd], [], [], max(0, end - time.monotonic()))[0]:
            try:
                d = os.read(fd, 4096)
            except BlockingIOError:
                continue
            if not d:
                time.sleep(0.05)
                continue
            buf += d
            if until_end and re.search(rb"(?:^|\r\n)(?:OK|ERROR|\+CM[ES] ERROR: [^\r]*)\r\n", buf):
                break
    return buf


old = read(0.2, False)
if old:
    print("before:", repr(old))
for b in arg:
    if FORBIDDEN.search(b):
        print("rejected:", b)
        continue
    t = time.monotonic()
    os.write(fd, b.encode() + b"\r")
    a = read(wait).decode("utf-8", "replace")
    a = re.sub(r"(?<!\d)\d{14,20}(?!\d)", "<id>", a)
    print("> %s   (%.0f ms)" % (b, (time.monotonic() - t) * 1000))
    for z in a.replace("\r", "\n").split("\n"):
        if z.strip() and z.strip() != b:
            print("   ", z)
