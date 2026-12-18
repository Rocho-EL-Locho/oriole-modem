#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""headset-probe.py [seconds]: check the audio to the Bluetooth headset without a call (as root on the phone, headset connected).

Gets the voice connection through oriole-headset and uses Android's path for internet telephony (PCM 16 and 17, mixer_paths.xml:
voip-playbackP bt, voip-recordC bt-mic): first a tone into the headset, then a recording from its microphone and its playback.
If both stay silent, nothing flows between the AoC and the Bluetooth chip; then it is not the fault of the telephony."""
import array
import math
import os
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, "/usr/lib/oriole-modem")
import call_audio as g  # noqa: E402
from gi.repository import Gio, GLib  # noqa: E402

DURATION = int(sys.argv[1]) if len(sys.argv) > 1 else 4
FORMAT = ["-q", "-t", "raw", "-f", "S16_LE", "-c", "1", "-r", "48000"]       # one channel: stereo would run at half speed
v = Gio.bus_get_sync(Gio.BusType.SYSTEM)


def headset(method, args=None):
    return v.call_sync(g.HEADSET, g.HEADSET_PATH, g.HEADSET, method, args, None, 0, 20000, None).unpack()


def level(raw):
    w = array.array("h", raw[:len(raw) // 2 * 2])
    return 20 * math.log10(max(math.sqrt(sum(x * x for x in w) / max(len(w), 1)), 1) / 32768)


present, name = headset("State")
if not present:
    sys.exit("no headset connected")
rate, nrec = headset("Audio", GLib.Variant("(b)", (True,)))
print("Voice connection is up: %d Hz, noise suppression at the %s" % (rate, "phone" if nrec else "headset"))
sr, kind = g.LINK_TYPE[rate]
before = {}
try:
    time.sleep(g.AFTER_SETUP / 1000)
    for n, w in {"BT_RX Sample Rate": sr, "BT_TX Sample Rate": sr, "BT_RX Format": "S16_LE", "BT_TX Format": "S16_LE", "BT_RX Chan": "One",
                 "BT_TX Chan": "One", "BT Mode": kind, "Audio Capture Mic Source": "BT_MIC", "BT_RX Mixer VOIP": "1",
                 "VOIP TX Mixer BT_TX": "1"}.items():
        before[n] = g.mixer(n, w)
    with tempfile.TemporaryDirectory() as o:
        tone = array.array("h", (int(8000 * math.sin(2 * math.pi * 600 * i / 48000)) for i in range(48000 * DURATION)))
        with open(o + "/tone", "wb") as f:
            tone.tofile(f)
        print("600 Hz tone into the headset ...", flush=True)
        subprocess.run(["aplay", "-D", "hw:0,16", *FORMAT, o + "/tone"])
        print("now speak into the headset for %d s ..." % DURATION, flush=True)
        subprocess.run(["arecord", "-D", "hw:0,17", *FORMAT, "-d", str(DURATION), o + "/rec"])
        if os.path.exists(o + "/rec"):
            with open(o + "/rec", "rb") as f:
                print("Microphone of the headset: %.0f dBFS (silent: below -85)" % level(f.read()))
            print("Playing back the recording ...", flush=True)
            subprocess.run(["aplay", "-D", "hw:0,16", *FORMAT, o + "/rec"])
finally:
    for n, w in reversed(list(before.items())):
        if w is not None:
            g.mixer(n, w)
    headset("Audio", GLib.Variant("(b)", (False,)))
