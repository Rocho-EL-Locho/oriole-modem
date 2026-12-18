#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""volume-probe.py: check the voice module and the volume keys without a call (as root on the phone). Pretends a call to
oriole-call-audio, presses simulated keys, changes output and bandwidth. No audio comes from the modem."""
import subprocess
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, "/usr/lib/oriole-modem")
import call_audio as g  # noqa: E402
from evdev import UInput, ecodes  # noqa: E402
from gi.repository import Gio, GLib, GLibUnix  # noqa: E402

g.Gio, g.GLib, g.GLibUnix = Gio, GLib, GLibUnix
g.LEVELS_FILE = "/run/volume-probe.json"
KEYS = [g.VOLUME_DOWN, g.VOLUME_UP, g.POWER_KEY]


def run_loop(s):
    end = time.monotonic() + s
    while time.monotonic() < end:
        GLib.MainContext.default().iteration(False) or time.sleep(0.002)


def press(code, s=0.05):
    u.write(1, code, 1), u.syn(), run_loop(s), u.write(1, code, 0), u.syn(), run_loop(0.1)


subprocess.run(["systemctl", "stop", "oriole-call-audio"], check=True)
try:
    u = UInput({ecodes.EV_KEY: KEYS}, name="probe-keys")
    time.sleep(0.5)
    v = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    Gio.bus_own_name_on_connection(v, g.NAME, 0, None, None)
    silenced = []
    d = g.Service(v)
    d.silence_ringing = lambda *_: silenced.append(time.monotonic())
    run_loop(0.5)
    d.call_state("/probe", 3)
    run_loop(0.3)
    for code, name in ((g.VOLUME_DOWN, "volume down"), (g.POWER_KEY, "power key")):
        n = len(silenced)
        press(code)
        print("it rings,", name, "-> silenced:", len(silenced) == n + 1, "| DSP mode", g.mixer("Audio DSP Mode"))
    print("Music volume before:", g.mixer("PCM Playback Volume"), "DSP mode", g.mixer("Audio DSP Mode"))
    d.call_state("/probe", 4)
    run_loop(0.5)
    print("grabbed:", [x.name for x, _ in d.keys.devices], "| DSP mode", g.mixer("Audio DSP Mode"), "| muted", g.mixer("Incall Sink Mute"))
    for code, name in ((g.VOLUME_UP, "up"), (g.VOLUME_UP, "up"), (g.VOLUME_UP, "up (already highest)"), (g.VOLUME_DOWN, "down")):
        press(code)
        print(name, "-> step", d.audio.levels[d.audio.route] + 1)
    press(g.VOLUME_DOWN, 1.5)
    print("down held -> step", d.audio.levels[d.audio.route] + 1)
    d.speaker = True
    d.audio.switch("speaker")
    press(g.VOLUME_UP)
    print("Speaker, up -> step", d.audio.levels["speaker"] + 1)
    d.audio_format({"rate": 32000})
    run_loop(1)
    d.gone()
    run_loop(0.3)
    print("afterwards: keys free", d.keys is None, "| DSP mode", g.mixer("Audio DSP Mode"), "| remembered", open(g.LEVELS_FILE).read())
    u.close()
finally:
    v.close_sync(None)
    subprocess.run(["systemctl", "start", "oriole-call-audio"], check=True)
