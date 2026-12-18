#!/usr/bin/env python3
"""Switch and watch the modem through cpif (telephony M.2, as root)

  cpctl.py state              state
  cpctl.py off                switch the modem off
  cpctl.py srinfo [seconds]   show the info area (crash message of the modem) or log changes

Digit sequences of IMEI/ICCID length are made unrecognizable.
"""
import fcntl
import os
import re
import sys
import time

NAMES = ["OFFLINE", "CRASH_RESET", "CRASH_EXIT", "BOOTING", "ONLINE", "NV_REBUILDING",
         "LOADER_DONE", "SIM_ATTACH", "SIM_DETACH", "CRASH_WATCHDOG"]


def io(nr):
    return (ord("o") << 8) | nr


fd = os.open("/dev/umts_boot0", os.O_RDWR)


def srinfo():
    b = bytearray(4 + 0x400)
    b[0:4] = (0x400).to_bytes(4, "little")
    fcntl.ioctl(fd, io(0x45), b, True)
    return bytes(b[4:4 + int.from_bytes(b[:4], "little")])


def show(d):
    d = re.sub(rb"(?<!\d)\d{14,20}(?!\d)", lambda m: b"#" * len(m[0]), d)
    for o in range(0, len(d), 16):
        z = d[o:o + 16]
        if any(z):
            print("%03x  %-47s  %s" % (o, " ".join("%02x" % x for x in z),
                  "".join(chr(x) if 32 <= x < 127 else "." for x in z)), flush=True)


what = sys.argv[1] if len(sys.argv) > 1 else "state"
if what == "off":
    print("POWER_OFF", fcntl.ioctl(fd, io(0x20)))
if what == "srinfo":
    end = time.monotonic() + (float(sys.argv[2]) if len(sys.argv) > 2 else 0)
    old = None
    while True:
        new = srinfo()
        if new != old:
            print("--- %.3f" % time.clock_gettime(time.CLOCK_MONOTONIC))
            show(new)
            old = new
        if time.monotonic() >= end:
            break
        time.sleep(0.05)
else:
    s = fcntl.ioctl(fd, io(0x27))
    print("State", s, NAMES[s] if s < len(NAMES) else "?")
