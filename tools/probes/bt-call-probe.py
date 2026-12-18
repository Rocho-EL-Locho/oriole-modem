#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""bt-call-probe.py: check switching between headset, speaker and earpiece without a call (as root on the phone, headset
connected). Pretends a call to oriole-call-audio; no audio comes from the modem."""
import subprocess
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, "/usr/lib/oriole-modem")
import call_audio as g  # noqa: E402
from gi.repository import Gio, GLib, GLibUnix  # noqa: E402

g.Gio, g.GLib, g.GLibUnix = Gio, GLib, GLibUnix
g.LEVELS_FILE = "/run/bt-call-probe.json"
NAMES = ("BT Mode", "BT_RX Sample Rate", "BT_RX Mixer EP5", "EP4 TX Mixer BT_TX", "TDM_0_RX Mixer EP5", "EP4 TX Mixer INTERNAL_MIC_TX",
         "Voice Call Mic Source", "Audio DSP Mode")


def run_loop(s):
    end = time.monotonic() + s
    while time.monotonic() < end:
        GLib.MainContext.default().iteration(False) or time.sleep(0.002)


def show(what):
    print("%-34s output %-12s %s, channels %d" % (what, d.audio.route, " ".join(str(g.mixer(n)) for n in NAMES), len(d.audio.channels)), flush=True)


def speaker(on):
    v.call(g.NAME, g.PATH, g.NAME, "Speaker", GLib.Variant("(b)", (on,)), None, 0, -1, None, None)
    run_loop(4)


subprocess.run(["systemctl", "stop", "oriole-call-audio"], check=True)
v = Gio.bus_get_sync(Gio.BusType.SYSTEM)
try:
    Gio.bus_own_name_on_connection(v, g.NAME, 0, None, None)
    v.signal_subscribe(None, g.NAME, "Volume", g.PATH, None, 0, lambda c, s, p, i, n, a: print("  Volume", a.unpack()))
    d = g.Service(v)
    run_loop(1)
    print("Mixer:", ", ".join(NAMES))
    show("before")
    d.call_state("/probe", 4)
    show("call starts")
    run_loop(4)
    show("4 s later")
    d.key(-1), run_loop(0.5)
    speaker(True)
    show("speaker on")
    speaker(False)
    show("speaker off")
    d.gone()
    run_loop(1)
    show("hung up")
finally:
    v.close_sync(None)
    subprocess.run(["systemctl", "start", "oriole-call-audio"], check=True)
