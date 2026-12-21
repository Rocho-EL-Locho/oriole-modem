#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for oriole-cell-alert on a bus of its own: replacements for the modem service, the notifications, the screen, logind and
PulseAudio (scripts instead of pactl and pacat). Nothing is shown, sounds or vibrates on this computer."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest

from gi.repository import Gio, GLib

sys.dont_write_bytecode = True
T = tempfile.mkdtemp()
os.environ.update(XDG_STATE_HOME=T + "/state", XDG_RUNTIME_DIR=T, PATH=T + "/bin:" + os.environ["PATH"], ORIOLE_ALERT_PANEL=T + "/panel",
                  LANGUAGE="de", FAKE=T)
os.environ.pop("ORIOLE_ALERT_LOUD", None)
os.makedirs(T + "/bin")
FAKES = {"pactl": """import json, os, sys
f = os.environ["FAKE"] + "/sinks"
s = json.load(open(f))
a = sys.argv[1:]
if a[:3] == ["-f", "json", "list"]:
    print(json.dumps(s))
else:
    x = next(x for x in s if x["name"] == a[1])
    if a[0] == "set-sink-mute":
        x["mute"] = a[2] == "1"
    else:
        for c, v in zip(x["volume"].values(), a[2:]):
            c["value"] = int(v)
    json.dump(s, open(f + ".new", "w")); os.rename(f + ".new", f)
""", "pacat": """import json, os, sys, time
s = json.load(open(os.environ["FAKE"] + "/sinks"))
open(os.environ["FAKE"] + "/played", "a").write(json.dumps([sys.argv[1:], {x["name"]: [x["mute"], x["volume"]["l"]["value"]] for x in s}]) + "\\n")
if os.path.exists(os.environ["FAKE"] + "/broken"): sys.exit(1)
time.sleep(float(open(os.environ["FAKE"] + "/length").read()))
"""}
for name, text in FAKES.items():
    with open(T + "/bin/" + name, "w") as f:
        f.write("#!%s -IS\n%s" % (sys.executable, text))
    os.chmod(T + "/bin/" + name, 0o755)
loader = importlib.machinery.SourceFileLoader("cell_alert", os.path.dirname(os.path.abspath(__file__)) + "/../src/oriole-cell-alert")
ca = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(ca)
FL = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
XML = """<node><interface name="org.freedesktop.Notifications"><method name="Notify"><arg type="s" direction="in"/><arg type="u" direction="in"/>
<arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="as" direction="in"/>
<arg type="a{sv}" direction="in"/><arg type="i" direction="in"/><arg type="u" direction="out"/></method>
<method name="CloseNotification"><arg type="u" direction="in"/></method><property name="Inhibited" type="b" access="read"/></interface>
<interface name="org.freedesktop.ScreenSaver"><method name="SimulateUserActivity"/><method name="Inhibit"><arg type="s" direction="in"/>
<arg type="s" direction="in"/><arg type="u" direction="out"/></method><method name="UnInhibit"><arg type="u" direction="in"/></method></interface>
<interface name="org.oriole.Call"><method name="State"><arg type="b" direction="out"/><arg type="b" direction="out"/>
<arg type="b" direction="out"/></method></interface>
<interface name="org.freedesktop.login1.Manager"><method name="Inhibit"><arg type="s" direction="in"/><arg type="s" direction="in"/>
<arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="h" direction="out"/></method></interface>
<interface name="org.freedesktop.ModemManager1.Modem.CellBroadcast"><property name="CellBroadcasts" type="ao" access="read"/></interface>
<interface name="org.freedesktop.ModemManager1.Cbm"><property name="Text" type="s" access="read"/>
<property name="Channel" type="u" access="read"/></interface></node>"""
PLACES = {ca.NOTES: (ca.NOTES, ca.NOTES_PATH), ca.SAVER: (ca.SAVER, ca.SAVER_PATH), ca.CALL: (ca.CALL, ca.CALL_PATH),
          "org.freedesktop.login1.Manager": ("org.freedesktop.login1", "/org/freedesktop/login1"), ca.BROADCAST: (ca.MM, ca.MODEM)}


class FakeVibration:
    def __init__(self):
        self.log = []

    def start(self, pattern, seconds):
        self.log.append((tuple(pattern), seconds))

    def stop(self):
        self.log.append("stop")


class World(threading.Thread):
    """the programs around it, in a thread of their own because the calls are synchronous"""

    def __init__(self, address):
        super().__init__(daemon=True)
        self.address, self.ready = address, threading.Event()
        self.notes, self.closed, self.log, self.messages = [], [], [], {}
        self.inhibited = self.in_call = False
        self.lock = None

    def run(self):
        c = GLib.MainContext()
        c.push_thread_default()
        self.v = Gio.DBusConnection.new_for_address_sync(self.address, FL, None, None)
        self.info = {i.name: i for i in Gio.DBusNodeInfo.new_for_xml(XML).interfaces}
        self.info[ca.cbm.INTERFACE] = Gio.DBusNodeInfo.new_for_xml(ca.cbm.INTERFACE_XML).interfaces[0]
        for i, (name, path) in PLACES.items():
            self.v.register_object(path, self.info[i], self.handle, self.get, None)
            self.v.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                             GLib.Variant("(su)", (name, 4)), None, 0, 2000, None)
        self.ready.set()
        self.loop = GLib.MainLoop(c)
        self.loop.run()

    def get(self, v, sender, path, iface, name):
        if name == "CellBroadcasts":
            return GLib.Variant("ao", list(self.messages))
        if name == "Inhibited":
            return GLib.Variant("b", self.inhibited)
        typ = next(p.signature for p in self.info[iface].properties if p.name == name)
        return GLib.Variant(typ, self.messages[path][name])

    def handle(self, v, sender, path, iface, method, args, inv):
        a = args.unpack()
        self.log.append(method)
        if method == "Notify":
            self.notes.append(a)
            inv.return_value(GLib.Variant("(u)", (len(self.notes),)))
        elif method == "CloseNotification":
            self.closed.append(a[0])
            inv.return_value(None)
        elif method == "State":
            inv.return_value(GLib.Variant("(bbb)", (self.in_call, False, False)))
        elif iface.startswith("org.freedesktop.login1"):
            assert a[0] == "sleep" and a[3] == "block"
            self.lock, w = os.pipe()
            fds = Gio.UnixFDList.new()
            n = fds.append(w)
            os.close(w)
            inv.return_value_with_unix_fd_list(GLib.Variant("(h)", (n,)), fds)
        else:
            inv.return_value(GLib.Variant("(u)", (7,)) if method == "Inhibit" else None)

    def message(self, channel, text="Text", signal=True, **k):
        m = dict({"Id": "m%d" % len(self.messages), "Time": int(time.time()), "Language": "de", "Country": "262", "Warning": -1,
                  "Text": text, "Channel": channel}, **k)
        if "Level" not in m:
            m["Level"] = ca.cbm.find(channel, [m["Country"]])[1].level
        path = "/org/freedesktop/ModemManager1/CBM/%d" % len(self.messages)
        for i in (ca.cbm.INTERFACE, ca.MM + ".Cbm"):
            c = threading.Event()
            GLib.MainContext.invoke_full(self.loop.get_context(), 0, lambda i=i, c=c: (self.v.register_object(
                path, self.info[i], self.handle, self.get, None), c.set(), False)[2])
            c.wait(2)
        self.messages[path] = m
        if signal:
            self.v.emit_signal(None, ca.MODEM, ca.BROADCAST, "Added", GLib.Variant("(o)", (path,)))
        return m["Id"]

    def emit(self, name, number, extra):
        self.v.emit_signal(None, ca.NOTES_PATH, ca.NOTES, name, GLib.Variant("(us)" if isinstance(extra, str) else "(uu)", (number, extra)))


class Alert(unittest.TestCase):
    def setUp(self):
        for f in ("played", "broken", "state/oriole-modem/cell-alerts.json"):
            with contextlib.suppress(OSError):
                os.unlink(T + "/" + f)
        self.length(0.05)
        self.volume((False, 20000), (False, 30000))
        bus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
        bus.up()
        self.addCleanup(bus.stop)
        self.w = World(bus.get_bus_address())
        self.w.start()
        assert self.w.ready.wait(5)
        self.addCleanup(lambda: self.w.loop.quit())
        self.v = Gio.DBusConnection.new_for_address_sync(bus.get_bus_address(), FL, None, None)
        self.out = io.StringIO()
        r = contextlib.redirect_stdout(self.out)
        r.__enter__()
        self.addCleanup(r.__exit__, None, None, None)

    def begin(self):
        self.a = ca.Alerts(self.v, self.v, vibration=FakeVibration())
        self.addCleanup(self.a.end)
        self.a.follow()
        self.settle(0.2)
        return self.a

    def length(self, s):
        with open(T + "/length", "w") as f:
            f.write(str(s))

    def volume(self, *sinks):
        json.dump([{"name": "out%d" % i, "mute": m, "volume": {"l": {"value": v}, "r": {"value": v}},
                    "flags": ["HARDWARE"] if i < 2 else []} for i, (m, v) in enumerate(sinks)], open(T + "/sinks.new", "w"))
        os.rename(T + "/sinks.new", T + "/sinks")

    def sinks(self):
        return [(x["mute"], x["volume"]["l"]["value"]) for x in json.load(open(T + "/sinks"))]

    def played(self):
        try:
            return [json.loads(z) for z in open(T + "/played")]
        except FileNotFoundError:
            return []

    def settle(self, s=0.5):
        c, e = GLib.MainContext.default(), time.monotonic() + s
        while time.monotonic() < e:
            if not c.iteration(False):
                time.sleep(0.005)

    def until(self, f, s=6):
        e = time.monotonic() + s
        while not f() and time.monotonic() < e:
            self.settle(0.03)
        self.assertTrue(f(), self.out.getvalue())

    def test_highest_level(self):
        """muted and do not disturb: sounds all the same, repeats, and OK ends it and restores the volume"""
        self.w.inhibited = True
        self.volume((True, 0), (True, 9000), (False, 100))
        a = self.begin()
        self.w.message(4370, "Wasser <b>abkochen</b> & Radio, https://example.org/a?b=1&c=2. Ende")
        self.until(lambda: len(self.played()) >= 6)
        n = self.w.notes[0]
        self.assertEqual(n[3], "Notfallalarm")
        self.assertEqual(n[4], 'Wasser &lt;b&gt;abkochen&lt;/b&gt; &amp; Radio, <a href="https://example.org/a?b=1&amp;c=2">'
                               'https://example.org/a?b=1&amp;c=2</a>. Ende')
        self.assertEqual((n[6]["urgency"], n[6]["suppress-sound"], n[7], n[5]), (2, True, 0, ["ok", "OK"]))
        args, state = self.played()[0]
        self.assertEqual(state, {"out0": [False, 65536], "out1": [False, 65536], "out2": [False, 100]})
        self.assertEqual({x for p in self.played() for x in p[0] if x.startswith("--device")}, {"--device=out0", "--device=out1"})
        self.assertIn("--volume=65536", args)
        self.assertEqual(a.vibration.log[-1], (ca.cbm.PATTERN_DE_HIGHEST, 300))
        for x in ("SimulateUserActivity", "Inhibit"):
            self.assertIn(x, self.w.log)
        self.w.emit("ActionInvoked", 1, "ok")
        self.until(lambda: self.w.closed == [1])
        self.assertEqual(self.sinks(), [(True, 0), (True, 9000), (False, 100)])
        self.assertEqual(a.vibration.log[-1], "stop")
        k = len(self.played())
        self.settle(0.4)
        self.assertEqual(len(self.played()), k)
        self.assertIn("UnInhibit", self.w.log)
        self.assertEqual(os.read(self.w.lock, 1), b"")      # sleep lock released
        self.assertNotIn("Wasser", self.out.getvalue())

    def test_second_level_once(self):
        a = self.begin()
        self.w.message(4372)
        self.until(lambda: len(self.played()) == 2 and not a.sounding)
        self.assertEqual(self.played()[0][1], {"out0": [False, ca.AUDIBLE], "out1": [False, ca.AUDIBLE]})
        self.assertEqual(a.vibration.log[-1], (ca.cbm.PATTERN_DE, 0))
        self.assertEqual(self.sinks(), [(False, 20000), (False, 30000)])
        self.settle(0.3)
        self.assertEqual(len(self.played()), 2)
        self.assertEqual(self.w.notes[0][3], "Extreme Gefahr")

    def test_muted_and_do_not_disturb(self):
        a = self.begin()
        self.volume((True, 20000), (False, 0))
        self.w.message(4372)
        self.until(lambda: self.w.notes)
        self.settle(0.3)
        self.assertEqual((self.played(), a.vibration.log[-1]), ([], (ca.cbm.PATTERN_DE, 0)))    # muted: vibrates
        self.w.inhibited = True
        self.volume((False, 20000), (False, 20000))
        k = len(a.vibration.log)
        self.w.message(4378)
        self.until(lambda: len(self.w.notes) == 2)
        self.settle(0.3)
        self.assertEqual((self.played(), [x for x in a.vibration.log[k:] if x != "stop"]), ([], []))
        self.assertEqual(self.sinks(), [(False, 20000), (False, 20000)])
        a.loud = {"severe"}         # as the user can set it
        self.w.message(4378)
        self.until(lambda: self.played())
        self.assertEqual(self.played()[0][1]["out0"], [False, 65536])

    def test_information(self):
        self.begin()
        self.w.message(4396)
        self.until(lambda: len(self.played()) == 2)
        self.assertTrue(self.played()[0][0][-1].endswith("oriole-alert-info.raw"))
        self.assertEqual(self.played()[0][1]["out0"], [False, 20000])         # the volume stays

    def test_languages(self):
        self.begin()
        self.w.message(4383, Language="en")
        self.w.message(4385, "deutsch", Language="de")
        self.w.message(4391, "unbekannt", Language="")
        self.w.message(4370, "text in english", Language="en")
        self.until(lambda: len(self.w.notes) == 3)
        self.assertEqual({n[4] for n in self.w.notes}, {"deutsch", "unbekannt", "text in english"})
        self.assertIn("4383 not shown: copy in another language", self.out.getvalue())

    def test_shown_once_and_later(self):
        """messages from before the login are shown, with their time; none is shown twice, also not after a restart"""
        self.w.message(4378, "alt", signal=False, Time=int(time.time()) - 3600)
        self.w.message(4371, signal=False, Level="")
        self.begin()
        self.until(lambda: self.w.notes)
        self.assertRegex(self.w.notes[0][4], r"^Empfangen \d\d\.\d\d\. \d\d:\d\d\nalt$")
        self.w.v.emit_signal(None, ca.MODEM, ca.BROADCAST, "Added", GLib.Variant("(o)", ("/x",)))
        self.settle(0.3)
        self.begin()
        self.settle(0.3)
        self.assertEqual(len(self.w.notes), 1)
        self.assertEqual(os.stat(os.path.dirname(ca.STATE)).st_mode & 0o77, 0)

    def test_earthquake(self):
        self.begin()
        self.w.message(4352, "Earthquake warning", Country="", Warning=0, Language="")
        self.until(lambda: self.w.notes)
        self.assertEqual(self.w.notes[0][3:5], ("Erdbebenwarnung", "Erdbebenwarnung"))

    def test_highest_level_goes_on(self):
        a = self.begin()
        self.length(5)
        one = self.w.message(4370)
        self.until(lambda: len(self.played()) == 2)
        self.w.message(4372)
        self.until(lambda: len(self.w.notes) == 2)
        self.settle(0.3)
        self.assertEqual((a.sounding[0], len(self.played())), (one, 2))
        self.w.emit("NotificationClosed", 2, 2)
        self.settle(0.3)
        self.assertTrue(a.sounding)                                   # only its own notification ends it
        self.w.emit("NotificationClosed", 1, 2)
        self.until(lambda: not a.sounding)
        self.assertEqual(self.sinks(), [(False, 20000), (False, 30000)])

    def test_volume_key(self):
        a = self.begin()
        self.length(5)
        self.w.message(4370)
        self.until(lambda: len(self.played()) == 2)
        self.settle(1.3)
        self.assertTrue(a.sound.on)
        self.volume((False, 65536 - 100), (False, 65536 * 95 // 100))
        self.until(lambda: not a.sound.on)
        self.assertEqual(a.vibration.log[-1], "stop")
        self.assertEqual((self.sinks(), self.w.closed), ([(False, 20000), (False, 30000)], []))     # it stays on the screen

    def test_call_and_no_sound_server(self):
        a = self.begin()
        self.w.in_call = True
        self.w.message(4370)
        self.until(lambda: self.played())
        self.assertIn("--volume=8192", self.played()[0][0])
        a.quiet()
        open(T + "/broken", "w").close()
        self.volume()
        k = len(self.played())
        self.w.message(4372)
        self.until(lambda: len(self.played()) > k)
        os.unlink(T + "/broken")
        self.until(lambda: not a.sounding)
        self.assertGreaterEqual(len(self.played()), k + 2)            # tried again, without a named output
        self.assertFalse([x for x in self.played()[-1][0] if x.startswith("--device")])

    def test_vibration(self):
        """pattern on a replacement device: only the vibrating parts, in order, then closed"""
        v, log = ca.Vibration(), []

        class Device:
            def close(self):
                log.append("closed")
        v.open, v.buzz = Device, log.append
        v.start((0, 30, 20, 40, 20, 10), 0)
        self.until(lambda: "closed" in log)
        self.assertEqual(log, [30, 40, 10, "closed"])
        log.clear()
        v.start((0, 10, 5), 0.1)
        self.until(lambda: "closed" in log)
        self.assertGreater(len(log), 3)
        v.start((0, 1000), 0)
        self.settle(0.05)
        v.stop()
        self.assertIsNone(v.timer)

    def test_tone(self):
        b = ca.alarm()
        self.assertEqual(len(b), int(11 * ca.RATE * 2))
        s = ca.array.array("h", b)
        self.assertLess(max(s), 32000)
        self.assertGreater(max(s), 28000)
        self.assertEqual(set(s[2 * ca.RATE:int(2.5 * ca.RATE)]), {0})
        # exactly the two frequencies (Goertzel over one second)
        part = s[:ca.RATE]
        power = {f: abs(sum(x * ca.math.e ** (-2j * ca.math.pi * f * i / ca.RATE) for i, x in enumerate(part))) / ca.RATE for f in (853, 960, 900)}
        self.assertTrue(power[853] > 7000 and power[960] > 7000 and power[900] < 50, power)
        self.assertTrue(20000 < len(ca.chime()) < 80000)

    def test_demo(self):
        for c, level in ((4370, "presidential"), (4396, "public-safety"), (4352, "etws")):
            self.assertEqual(ca.demo(c)["Level"], level)
        with self.assertRaises(SystemExit):
            ca.demo(1)


if __name__ == "__main__":
    unittest.main()
