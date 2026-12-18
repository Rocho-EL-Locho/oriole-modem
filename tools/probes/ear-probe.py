#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""ear-probe.py [seconds]: check oriole-ear without a call (as root). Poses as oriole-call-audio and reports a call at the
earpiece, without audio and without radio. For that time the screen goes off if you cover the sensor at the top of the display. Afterwards the
real service runs again. Do not use during a call."""
import subprocess
import sys

from gi.repository import Gio, GLib

NAME, PATH = "org.oriole.Call", "/org/oriole/Call"
XML = """<node><interface name="org.oriole.Call"><method name="State"><arg type="b" direction="out"/><arg type="b" direction="out"/>
<arg type="b" direction="out"/></method></interface></node>"""
audio = True
duration = int(sys.argv[1]) if len(sys.argv) > 1 else 60
v = Gio.bus_get_sync(Gio.BusType.SYSTEM)
state = v.call_sync(NAME, PATH, NAME, "State", None, None, 0, 5000, None).unpack()
if state[0]:
    sys.exit("A call is in progress right now.")


def announce():
    v.emit_signal(None, PATH, NAME, "Changed", GLib.Variant("(bbb)", (audio, False, False)))


def finish():
    global audio
    audio = False
    announce()
    GLib.timeout_add(300, loop.quit)


subprocess.run(["systemctl", "stop", "oriole-call-audio"], check=True)
try:
    loop = GLib.MainLoop()
    v.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0],
                      lambda b, s, p, i, m, a, r: r.return_value(GLib.Variant("(bbb)", (audio, False, False))), None, None)
    Gio.bus_own_name_on_connection(v, NAME, 0, lambda *_: announce(), lambda *_: loop.quit())
    GLib.timeout_add_seconds(duration, finish)
    print("Pretended call, %d s" % duration, flush=True)
    loop.run()
finally:
    v.close_sync(None)
    subprocess.run(["systemctl", "start", "oriole-call-audio"], check=True)
