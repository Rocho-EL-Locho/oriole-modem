#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""call-watch.py [minutes]: watch a real call and check it afterwards (as the logged-in user, changes nothing, never dials).

Notes output, volume steps, bandwidth, screen and the end of the call, without phone numbers. After the call it prints what was
seen of: all 7 steps on earpiece and speaker, screen off at the ear and on again, also when the other side hangs up. Echo and
loudness only people can judge. Waits for one call that is answered, by default 15 minutes."""
import json
import os
import re
import subprocess
import sys
import time

CALL, CALL_PATH = "org.oriole.Call", "/org/oriole/Call"
UNITS = ["_SYSTEMD_UNIT=oriole-modem.service", "_SYSTEMD_UNIT=oriole-call-audio.service", "_SYSTEMD_USER_UNIT=oriole-ear.service"]
WANTED = re.compile(r"^(Call \d+: |Call ended|Voice bandwidth|Voice tuning|Audio |Screen|Volume|Mixer|Output:|Headset|Sleep lock)")
ERROR = re.compile(r"^(Voice tuning: |Volume: |Volume keys: |Mixer |Output: |Audio does not work|Screen: |Sleep lock: )|Error")
AFTERWARDS = 20             # s: oriole-ear waits up to 15 s for the phone to leave the ear


class Watch:
    def __init__(self):
        self.start, self.route, self.steps = time.monotonic(), "", {"earpiece": set(), "speaker": set()}
        self.screen, self.errors, self.ended, self.hangup_here, self.in_call = [], [], None, False, False
        self.talking = self.seen = False            # this call was answered; there was a call at all

    def note(self, text):
        print("%7.1f s  %s" % (time.monotonic() - self.start, text), flush=True)

    def signal(self, name, values):
        if name == "Output" and values[0] != self.route:
            self.route = values[0]
            self.note("output: " + (self.route or "none"))
        elif name == "Volume":
            self.steps.setdefault(self.route, set()).add(values[0])
            self.note("volume: step %d of %d (%s)" % (*values, self.route))
        elif name == "RingingSilenced":
            self.note("ringing silenced")

    def message(self, text):
        """one line of the services; -> "start" when a call begins, "end" when an answered one has ended"""
        if ERROR.search(text):
            self.errors.append(text)
        elif not WANTED.match(text):
            return None
        self.note(text)
        m = re.match(r"Voice tuning (\w+), \d+ Hz, step (\d)", text)
        if m:               # the step at which the call starts counts, too
            self.steps.setdefault(m[1], set()).add(int(m[2]))
        if text in ("Screen on", "Screen off"):
            self.screen.append((time.monotonic(), text[7:]))
        self.hangup_here |= text.endswith("hangup requested")
        m = re.match(r"Call \d+: (\d+) -> (\d+)", text)
        if m and m[1] == "0":
            self.seen, self.talking, self.hangup_here = True, False, False
            return "start"
        if m and m[2] == "4":
            self.talking = self.in_call = True
        if m and m[2] == "7":
            if self.talking:
                self.ended = time.monotonic()
                return "end"
            self.note("was not answered, waiting for the next call")
        return None

    def result(self):
        """-> list of (what, True, False or None = not tried, detail)"""
        r = [("call was connected", self.in_call, "")]
        for route in ("earpiece", "speaker"):
            s = self.steps[route]
            r.append(("7 steps on the " + route, len(s) == 7 if len(s) > 1 else None, " ".join(map(str, sorted(s)))))
        offs = [t for t, z in self.screen if z == "off"]
        r.append(("screen off at the ear", True if offs else None, "%d times" % len(offs)))
        r.append(("screen on again", self.screen[-1][1] == "on" if offs else None, ""))
        dark = [z for t, z in self.screen if self.ended and t < self.ended][-1:] == ["off"]
        r.append(("other side hung up at the ear, screen on again", self.screen[-1][1] == "on"
                  if dark and not self.hangup_here else None, ""))
        r.append(("no errors", not self.errors, "; ".join(self.errors)))
        return r


def main(minutes):
    from gi.repository import Gio, GLib
    w, loop = Watch(), GLib.MainLoop()
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    bus.signal_subscribe(CALL, CALL, None, CALL_PATH, None, 0, lambda c, s, p, i, n, a: w.signal(n, a.unpack()))
    args = sum(([u, "+"] for u in UNITS), [])[:-1]
    j = subprocess.Popen(["journalctl", "-f", "-n0", "-o", "json", *args], stdout=subprocess.PIPE)
    GLib.timeout_add_seconds(int(minutes * 60), loop.quit)

    rest, leaving = b"", None

    def read(*_):
        nonlocal rest, leaving
        chunk = os.read(j.stdout.fileno(), 65536)
        if not chunk:
            loop.quit()
            return GLib.SOURCE_REMOVE
        *lines, rest = (rest + chunk).split(b"\n")
        for z in lines:
            text = json.loads(z).get("MESSAGE")
            what = w.message(text) if isinstance(text, str) else None
            if what and leaving:            # another call right after the last one: stay
                GLib.source_remove(leaving)
                leaving = None
            if what == "end":
                leaving = GLib.timeout_add_seconds(AFTERWARDS, loop.quit)
        return GLib.SOURCE_CONTINUE
    GLib.io_add_watch(j.stdout.fileno(), GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN | GLib.IOCondition.HUP, read)
    print("Watching, waiting for a call (at most %g minutes)" % minutes, flush=True)
    try:
        loop.run()
    finally:
        j.terminate()
    if not w.seen:
        sys.exit("No call seen.")
    print()
    for what, ok, detail in w.result():
        print("%-10s %s%s" % ({True: "ok", False: "FAILED", None: "not tried"}[ok], what, " (%s)" % detail if detail else ""))


if __name__ == "__main__":
    main(float(sys.argv[1]) if len(sys.argv) > 1 else 15)
