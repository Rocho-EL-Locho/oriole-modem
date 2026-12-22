#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for oriole-ear on a bus of its own with replacements for oriole-call-audio, oriole-sensors and KWin."""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

from gi.repository import Gio, GLib

sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("oriole_ear", os.path.dirname(os.path.abspath(__file__)) + "/../src/oriole-ear")
ear = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(ear)
FL = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
XML = """<node><interface name="org.oriole.Call"><method name="State"><arg type="b" direction="out"/>
<arg type="b" direction="out"/><arg type="b" direction="out"/></method></interface><interface name="net.hadess.SensorProxy">
<method name="ClaimProximity"/><method name="ReleaseProximity"/><property name="ProximityNear" type="b" access="read"/></interface></node>"""


class FakeScreen:
    all = []

    def __init__(self):
        self.s, self.kwin = socket.socketpair()
        self.state, self.open = {6: ear.ON}, True
        FakeScreen.all.append(self)

    def set_mode(self, mode):
        self.state[6] = mode

    def read(self):
        self.state[6] = self.s.recv(1)[0]

    def close(self):
        self.open = False
        self.s.close()
        self.kwin.close()


class Ear(unittest.TestCase):
    def setUp(self):
        FakeScreen.all.clear()
        bus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
        bus.up()
        self.addCleanup(bus.stop)
        self.d, client = (Gio.DBusConnection.new_for_address_sync(bus.get_bus_address(), FL, None, None) for _ in "12")
        self.claims, self.near, self.audio = [], False, (False, False, False)
        for i, path in zip(Gio.DBusNodeInfo.new_for_xml(XML).interfaces, (ear.CALL_PATH, ear.SENSOR_PATH)):
            self.d.register_object(path, i, self.handle, lambda *_: GLib.Variant("b", self.near), None)
            Gio.bus_own_name_on_connection(self.d, i.name, 0, None, None)
        out = contextlib.redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)
        self.o = ear.Ear(client, FakeScreen)
        self.run_loop()

    def handle(self, v, s, p, i, method, a, r):
        if method == "State":
            return r.return_value(GLib.Variant("(bbb)", self.audio))
        self.claims.append(method == "ClaimProximity")
        return r.return_value(None)

    def run_loop(self, duration=0.15):
        k, end = GLib.MainContext.default(), time.monotonic() + duration
        while time.monotonic() < end:
            k.iteration(False) or time.sleep(0.002)

    def call(self, audio, speaker=False):
        self.audio = (audio, speaker, False)
        self.d.emit_signal(None, ear.CALL_PATH, ear.CALL, "Changed", GLib.Variant("(bbb)", self.audio))
        self.run_loop()

    def proximity(self, near):
        self.near = near
        self.d.emit_signal(None, ear.SENSOR_PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                           GLib.Variant("(sa{sv}as)", (ear.SENSOR, {"ProximityNear": GLib.Variant("b", near)}, [])))
        self.run_loop()

    def bright(self):
        return FakeScreen.all[-1].state[6] == ear.ON if FakeScreen.all else True

    def test_call_at_earpiece(self):
        self.proximity(True)                    # no call: does not matter
        self.assertTrue(self.bright())
        self.near = False
        self.call(True)
        self.assertEqual(self.claims, [True])
        for near in (True, False, True, False):
            self.proximity(near)
            self.assertEqual(self.bright(), not near)
        self.call(False)
        self.assertEqual(self.claims, [True, False])
        self.assertFalse(FakeScreen.all[-1].open)

    def test_already_near_when_dialing(self):
        self.near = True
        self.call(True)
        self.assertFalse(self.bright())

    def test_speakerphone(self):
        self.call(True)
        self.proximity(True)
        self.call(True, speaker=True)           # speaker at the ear: bright at once, sensor off
        self.assertTrue(self.bright())
        self.assertEqual(self.claims, [True, False])
        self.call(True)                         # back to the earpiece, still near
        self.assertEqual(self.claims, [True, False, True])
        self.assertFalse(self.bright())

    def test_bluetooth(self):
        def output(route):
            self.d.emit_signal(None, ear.CALL_PATH, ear.CALL, "Output", GLib.Variant("(s)", (route,)))
        self.call(True)
        self.proximity(True)
        output("bluetooth")
        self.call(True)                         # audio moves to the headset: bright, sensor off
        self.assertTrue(self.bright())
        self.assertEqual(self.claims, [True, False])
        output("earpiece")
        self.call(True)
        self.assertEqual(self.claims, [True, False, True])
        self.assertFalse(self.bright())

    def test_hang_up_at_the_ear(self):
        self.call(True)
        self.proximity(True)
        self.call(False)
        self.assertFalse(self.bright())         # the other side hangs up: dark until the ear is away
        self.assertEqual(self.claims, [True])
        self.proximity(False)
        self.assertTrue(self.bright())
        self.assertEqual(self.claims, [True, False])
        self.assertIsNone(self.o.timer)

    def test_linger_ends(self):
        self.addCleanup(setattr, ear, "LINGER", ear.LINGER)
        ear.LINGER = 0
        self.call(True)
        self.proximity(True)
        self.call(False)
        self.run_loop(1.3)                      # one second timer of GLib
        self.assertEqual(self.claims, [True, False])
        self.assertIsNone(self.o.screen)
        self.assertFalse(self.bright())

    def test_power_key_at_the_ear(self):
        self.call(True)
        self.proximity(True)
        FakeScreen.all[-1].kwin.send(bytes([ear.ON]))
        self.run_loop()
        self.assertFalse(self.o.dark)
        FakeScreen.all[-1].kwin.send(bytes([ear.OFF]))     # off again by itself: "far" then does not switch on
        self.run_loop()
        self.proximity(False)
        self.assertFalse(self.bright())

    def test_kwin_gone(self):
        self.call(True)
        self.proximity(True)
        FakeScreen.all[-1].read = lambda: (_ for _ in ()).throw(OSError("gone"))
        FakeScreen.all[-1].kwin.send(b"x")
        self.run_loop()
        self.proximity(False)
        self.proximity(True)
        self.assertEqual(len(FakeScreen.all), 2)           # new connection
        self.assertFalse(self.bright())



class FakeKWin(threading.Thread):
    """the few requests of Wayland that Screen uses; like libwayland it refuses object numbers that leave a gap"""

    def __init__(self, path):
        super().__init__(daemon=True)
        self.modes, self.error, self.highest, self.dpms = [], None, 1, set()
        self.l = socket.socket(socket.AF_UNIX)
        self.l.bind(path)
        self.l.listen()

    def event(self, obj, number, data):
        self.c.sendall(struct.pack("<II", obj, (8 + len(data)) << 16 | number) + data)

    def new(self, obj):
        if obj > self.highest + 1:
            self.error = "object %d after %d" % (obj, self.highest)
            text = b"invalid arguments\0".ljust(20, b"\0")
            self.event(1, 0, struct.pack("<III", 1, 0, 18) + text)
            raise EOFError
        self.highest = max(self.highest, obj)

    def run(self):
        self.c, rest = self.l.accept()[0], b""
        try:
            while d := self.c.recv(4096):
                rest += d
                while len(rest) >= 8 and len(rest) >= struct.unpack_from("<I", rest, 4)[0] >> 16:
                    obj, h = struct.unpack_from("<II", rest)
                    a, rest = rest[8:h >> 16], rest[h >> 16:]
                    self.request(obj, h & 0xffff, a)
        except (EOFError, OSError):
            pass
        self.c.close()

    def request(self, obj, number, a):
        if obj == 1 and number == 1:                            # get_registry
            self.new(struct.unpack("<I", a)[0])
            for n, name in enumerate((b"wl_output", b"org_kde_kwin_dpms_manager"), 1):
                name += b"\0"
                self.event(2, 0, struct.pack("<II", n, len(name)) + name.ljust((len(name) + 3) // 4 * 4, b"\0") + struct.pack("<I", 1))
        elif obj == 1 and number == 0:                          # sync
            self.new(struct.unpack("<I", a)[0])
            self.event(struct.unpack("<I", a)[0], 0, struct.pack("<I", 0))
        elif obj == 2:                                          # bind: the new number is last
            self.new(struct.unpack_from("<I", a, len(a) - 4)[0])
        elif obj == 4 and number == 0:                          # dpms_manager.get
            self.new(struct.unpack_from("<I", a)[0])
            self.dpms.add(struct.unpack_from("<I", a)[0])
            self.event(struct.unpack_from("<I", a)[0], 1, struct.pack("<I", 3))
        elif obj in self.dpms and number == 0:                  # dpms.set
            self.modes.append(struct.unpack("<I", a)[0])


class ScreenTest(unittest.TestCase):
    def test_switch_on_and_wait(self):
        """what oriole-cell-alert does (on the phone 2026-12-22: "invalid arguments for wl_display#1.sync")"""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        kwin = FakeKWin(d + "/wayland-7")
        kwin.start()
        with unittest.mock.patch.dict(os.environ, XDG_RUNTIME_DIR=d, WAYLAND_DISPLAY="wayland-7"):
            screen = ear.Screen()
        self.assertEqual(list(screen.state.values()), [ear.OFF])
        screen.set_mode(ear.ON)
        screen.flush()
        screen.flush()
        self.assertEqual((kwin.modes, kwin.error), ([ear.ON], None))
        screen.close()


if __name__ == "__main__":
    unittest.main()
