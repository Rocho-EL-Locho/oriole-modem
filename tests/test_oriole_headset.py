#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for oriole-headset and the Bluetooth side of call_audio.py on a bus of its own.

ModemManager, BlueZ, mixer, voice module, audio channels and the voice connection are replaced, the headset is the other end of a
socket pair and speaks real AT commands. Both services run unchanged and talk to each other over D-Bus.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import socket
import sys
import tempfile
import time
import types
import unittest

from gi.repository import Gio, GLib, GLibUnix

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__)) + "/../src"


def load(name, file):
    loader = importlib.machinery.SourceFileLoader(name, HERE + "/" + file)
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(m)
    return m


hs, ca = load("oriole_headset", "oriole-headset"), load("call_audio", "call_audio.py")
ca.Gio, ca.GLib, ca.GLibUnix = Gio, GLib, GLibUnix
FL = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
MODEM, DEVICE = hs.MM_PATH + "/Modem/0", "/org/bluez/hci0/dev_AA"
MMXML = """<node><interface name="org.freedesktop.DBus.ObjectManager"><method name="GetManagedObjects">
<arg type="a{oa{sa{sv}}}" direction="out"/></method></interface><interface name="org.freedesktop.ModemManager1.Modem.Voice">
<method name="CreateCall"><arg type="a{sv}" direction="in"/><arg type="o" direction="out"/></method></interface>
<interface name="org.freedesktop.ModemManager1.Call"><method name="Start"/><method name="Accept"/><method name="Hangup"/>
<method name="SendDtmf"><arg type="s" direction="in"/></method><property name="State" type="i" access="read"/></interface>
<interface name="org.bluez.ProfileManager1"><method name="RegisterProfile"><arg type="o" direction="in"/><arg type="s" direction="in"/>
<arg type="a{sv}" direction="in"/></method></interface></node>"""


class VoiceLink:
    """SCO replacement; works[codec] decides whether the setup succeeds"""
    works, all = {}, []

    def __init__(self, number, local, remote, codec, done, lost):
        self.codec, self.lost, self.open, self.addresses = codec, lost, True, (number, local, remote)
        VoiceLink.all.append(self)
        GLib.timeout_add(5, lambda: self.open and done(VoiceLink.works.get(codec, True)) and False)

    def close(self):
        self.open = False


class Channel:
    open = []

    def __init__(self, device, capture):
        Channel.open.append(self)
        self.device = device
        Check.history.append("open %d" % device)

    def close(self):
        if self not in Channel.open:       # a service of an earlier test that is torn down late
            return
        Channel.open.remove(self)
        Check.history.append("close %d" % self.device)


class Module:
    def configure(self, device, rate, level):
        Check.tuning.append((device, rate, level))

    def set_level(self, n):
        Check.tuning.append(n)


class Check(unittest.TestCase):
    history, tuning = [], []

    def settle(self):
        """After the bus is gone the services get their "name vanished" callbacks; let them run now, quietly, so that they do not
        touch the replacements of the next test"""
        with contextlib.redirect_stderr(io.StringIO()):
            self.run_loop(0.2)

    def setUp(self):
        self.addCleanup(self.settle)         # runs last: cleanups run in reverse order
        for lst in (VoiceLink.all, Channel.open, Check.history, Check.tuning):
            lst.clear()
        VoiceLink.works = {}
        self.mixer = {}

        def mixer(name, value=None):
            old = self.mixer.get(name, "before")
            if value is not None:
                self.mixer[name] = str(value)
                Check.history.append("%s=%s" % (name, value))
            return old
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        ca.mixer, ca.PcmChannel, ca.BEFORE_FILE, ca.LEVELS_FILE = mixer, Channel, folder.name + "/before", folder.name + "/levels"
        ca.LEGACY_LEVELS_FILE = folder.name + "/no-such-file"
        ca.voice = types.SimpleNamespace(VoiceModule=Module, EARPIECE=0, SPEAKER=32, BLUETOOTH=67, BLUETOOTH_NREC=68)
        ca.Keys = lambda pressed, e=None: types.SimpleNamespace(close=lambda: None)
        ca.AFTER_SETUP = 10
        hs.RING, hs.NEGOTIATE = 400, 500
        bus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
        bus.up()
        self.addCleanup(bus.stop)
        self.mm, a, b, self.k = (Gio.DBusConnection.new_for_address_sync(bus.get_bus_address(), FL, None, None) for _ in range(4))
        self.calls, self.objects = [], {MODEM: {"": {"State": ("i", 8), "SignalQuality": ("(ub)", (70, True)), "OwnNumbers": ("as", ["+49111"])},
                                               ".Modem3gpp": {"RegistrationState": ("u", 1), "OperatorName": ("s", "Telekom.de")}}}
        i = {x.name: x for x in Gio.DBusNodeInfo.new_for_xml(MMXML).interfaces}
        self.kinds = i
        for p, kind in ((hs.MM_PATH, hs.OM), (MODEM, hs.MM + ".Modem.Voice"), ("/", hs.OM), ("/org/bluez", "org.bluez.ProfileManager1")):
            self.mm.register_object(p, i[kind], self.handle, None, None)
        for n in (hs.MM, hs.BLUEZ):
            Gio.bus_own_name_on_connection(self.mm, n, 0, None, None)
        out = contextlib.redirect_stdout(io.StringIO())
        self.output = out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)
        self.display = []
        self.k.signal_subscribe(None, ca.NAME, None, ca.PATH, None, 0, lambda c, s, p, i, n, a: self.display.append((n, *a.unpack())))
        self.h = hs.Service(a, VoiceLink)
        Gio.bus_own_name_on_connection(a, hs.NAME, 0, None, None)
        self.g = ca.Service(b)
        Gio.bus_own_name_on_connection(b, ca.NAME, 0, None, None)
        self.hf = None
        self.run_loop(0.2)

    def tearDown(self):
        self.h.shutdown()
        if self.hf:
            self.hf.close()
        self.run_loop(0.05)

    def run_loop(self, duration=0.15):
        k, end = GLib.MainContext.default(), time.monotonic() + duration
        while time.monotonic() < end:
            k.iteration(False) or time.sleep(0.002)

    @staticmethod
    def values(o, prefix):
        return {hs.MM + prefix + k: {n: GLib.Variant(*w) for n, w in e.items()} for k, e in o.items()}

    def handle(self, v, s, p, i, method, a, r):
        if method == "GetManagedObjects":
            if p == "/":
                ad = lambda x: {"Address": GLib.Variant("s", x), "Alias": GLib.Variant("s", "Car")}
                o = {"/org/bluez/hci0": {"org.bluez.Adapter1": ad("00:11:22:33:44:55")}, DEVICE: {"org.bluez.Device1": ad("AA:AA:AA:AA:AA:AA")}}
            else:
                o = {q: self.values(w, ".Modem" if q == MODEM else ".Call") for q, w in self.objects.items()}
            return r.return_value(GLib.Variant("(a{oa{sa{sv}}})", (o,)))
        self.calls.append((method, *a.unpack()))
        if method == "CreateCall":
            return r.return_value(GLib.Variant("(o)", (self.call(8 + len([x for x in self.objects if "Call" in x]) + 1, 0, 2, a.unpack()[0]["number"]),)))
        return r.return_value(None)

    # --- Modem
    def call(self, nr, state, direction, number):
        p = hs.MM_PATH + "/Call/%d" % nr
        self.objects[p] = {"": {"State": ("i", state), "Direction": ("i", direction), "Number": ("s", number)}}
        self.mm.register_object(p, self.kinds[hs.MM + ".Call"], self.handle, lambda v, s, p, i, n: GLib.Variant("i", 0), None)
        self.mm.emit_signal(None, hs.MM_PATH, hs.OM, "InterfacesAdded", GLib.Variant("(oa{sa{sv}})", (p, self.values(self.objects[p], ".Call"))))
        if state:
            self.state(p, state)
        return p

    def state(self, p, new):
        self.mm.emit_signal(None, p, hs.PROPS, "PropertiesChanged", GLib.Variant("(sa{sv}as)", (hs.MM + ".Call", {
            "State": GLib.Variant("i", new)}, [])))
        self.mm.emit_signal(None, p, hs.MM + ".Call", "StateChanged", GLib.Variant("(iiu)", (0, new, 0)))
        self.run_loop()

    # --- Headset
    def connect(self, hf=0x80 | 0x10, codecs="1,2", sdp=0x20):
        self.hf, side = socket.socketpair()
        self.hf.setblocking(False)
        fds = Gio.UnixFDList.new()
        n = fds.append(side.fileno())
        self.mm.call_with_unix_fd_list(self.h.v.get_unique_name(), hs.PROFILE_PATH, "org.bluez.Profile1", "NewConnection", GLib.Variant(
            "(oha{sv})", (DEVICE, n, {"Features": GLib.Variant("q", sdp)})), None, 0, -1, fds, None, None)
        self.run_loop()
        side.close()
        self.say("AT+BRSF=%d" % hf)
        if hf & 0x80:
            self.say("AT+BAC=" + codecs)
        self.say("AT+CIND=?")
        self.start = self.say("AT+CIND?")
        self.say("AT+CMER=3,0,0,1")
        self.say("AT+CLIP=1")

    def listen(self):
        self.run_loop(0.06)
        try:
            return [z for z in self.hf.recv(4096).decode().split("\r\n") if z]
        except BlockingIOError:
            return []

    def say(self, command):
        self.hf.send(command.encode() + b"\r")
        return self.listen()

    def agree(self, codec):
        """Confirm the codec and wait for the setup"""
        self.assertIn("+BCS: %d" % codec, self.listen())
        self.assertEqual(self.say("AT+BCS=%d" % codec), ["OK"])
        self.run_loop()

    def on_headset(self):
        return self.mixer.get("BT_RX Mixer EP5") == "1" and self.mixer.get("TDM_0_RX Mixer EP5") == "0"

    # --- AT commands
    def test_setup(self):
        self.connect()
        battery = hs.Phone().battery()
        self.assertEqual(self.start, ["+CIND: 0,0,1,4,0,%d,0" % battery, "OK"])
        self.assertIs(self.h.active.f.ready, True)
        self.assertTrue(self.g.headset)
        self.assertEqual(self.say("AT+COPS?"), ['+COPS: 0,0,"Telekom.de"', "OK"])
        self.assertEqual(self.say("AT+CNUM"), ['+CNUM: ,"+49111",145,,4', "OK"])
        self.assertEqual(self.say("AT+BIND?"), ["+BIND: 1,1", "+BIND: 2,1", "OK"])
        self.assertEqual(self.say("AT+CHLD=?"), ["+CHLD: (0,1)", "OK"])

    def test_nonsense(self):
        self.connect()
        for b in ("AT+XAPL=1,2", "AT+VGS=", "AT+VGS", "AT+BRSF=x", "ATD>1;", "AT", "X", "AT+CHLD=3", "AT+VTS=ab", "AT+CLIP=?", "ATA", "AT+BLDN"):
            self.assertEqual(self.say(b), ["ERROR"], b)
        self.say("AT+CMEE=1")
        self.assertEqual(self.say("AT+XAPL=1,2"), ["+CME ERROR: 4"])
        self.hf.send(b"A" * 5000)
        self.run_loop()
        self.assertEqual(self.say("AT+CLCC"), ["OK"])
        self.hf.send(b"AT+CL")                  # command in two pieces, two in one
        self.run_loop(0.05)
        self.assertEqual(self.say("CC\rAT+COPS=3,0"), ["OK", "OK"])

    def test_incoming_call(self):
        self.connect()
        p = self.call(1, 3, 1, "+49222")
        self.assertEqual(self.listen(), ["+CIEV: 2,1", "RING", '+CLIP: "+49222",145'])
        self.run_loop(0.3)
        self.assertEqual(self.listen(), ["RING", '+CLIP: "+49222",145'])
        self.assertEqual(self.say("AT+CLCC"), ['+CLCC: 1,1,4,0,0,"+49222",145', "OK"])
        self.assertEqual(Channel.open, [])       # no audio before answering
        self.assertIn("OK", self.say("ATA"))
        self.assertIn(("Accept",), self.calls)
        self.state(p, 4)
        z = self.listen()
        self.assertEqual([x for x in z if x != "RING" and "CLIP" not in x], ["+CIEV: 1,1", "+CIEV: 2,0", "+BCS: 2"])
        self.say("AT+BCS=2")
        self.run_loop()
        self.assertTrue(self.on_headset())
        self.assertEqual(self.mixer["BT Mode"], "ESCO")
        self.assertEqual(self.mixer["BT_RX Sample Rate"], "SR_16K")
        self.assertEqual(Check.tuning[-1], (68, 16000, 6))
        self.assertEqual(len(Channel.open), 2)
        self.assertEqual(VoiceLink.all[-1].addresses, (0, "00:11:22:33:44:55", "AA:AA:AA:AA:AA:AA"))
        self.assertIn(("Output", "bluetooth"), self.display)
        self.state(p, 7)
        self.assertEqual(self.listen(), ["+CIEV: 1,0"])
        self.assertFalse(VoiceLink.all[-1].open)
        self.assertEqual(Channel.open, [])
        self.assertEqual(set(self.mixer.values()) - {"0"}, {"before"})      # everything restored

    def test_reject_and_hang_up(self):
        self.connect()
        p = self.call(1, 3, 1, "0222")
        self.say("AT+CHUP")
        self.assertIn(("Hangup",), self.calls)
        self.state(p, 7)
        self.assertIn("+CIEV: 2,0", self.listen())
        self.run_loop(0.5)
        self.assertEqual(self.listen(), [])     # does not keep ringing

    def test_dial(self):
        self.connect()
        self.assertEqual(self.say("ATD0 222-33;"), ["OK"])
        self.assertIn(("CreateCall", {"number": "022233"}), self.calls)
        self.assertIn(("Start",), self.calls)
        p = hs.MM_PATH + "/Call/9"
        self.assertEqual(self.say("AT+CLCC"), ["OK"])         # created, not yet dialed
        self.state(p, 1)
        self.assertEqual(self.listen(), ["+CIEV: 2,2", "+BCS: 2"])     # audio already while dialing, like Android
        self.assertEqual(self.say("AT+BCS=2"), ["OK"])
        self.state(p, 2)
        self.assertIn("+CIEV: 2,3", self.listen())
        self.assertEqual(self.say("AT+CLCC")[0], '+CLCC: 1,0,3,0,0,"022233",129')
        self.assertEqual(self.say("ATD123;"), ["ERROR"])      # there is already a call
        self.state(p, 4)
        self.say("AT+VTS=5")
        self.assertIn(("SendDtmf", "5"), self.calls)
        self.state(p, 7)
        self.listen()
        self.calls.clear()
        self.assertEqual(self.say("AT+BLDN"), ["OK"])
        self.assertIn(("CreateCall", {"number": "022233"}), self.calls)

    def test_switched_off_indicators(self):
        self.connect()
        self.say("AT+BIA=0,0,0,0,0,0,0")
        self.mm.emit_signal(None, MODEM, hs.PROPS, "PropertiesChanged", GLib.Variant("(sa{sv}as)", (hs.MM + ".Modem", {
            "SignalQuality": GLib.Variant("(ub)", (10, True))}, [])))
        self.run_loop()
        self.assertEqual(self.listen(), [])
        self.call(1, 3, 1, "0222")
        self.assertIn("+CIEV: 2,1", self.listen())              # calls always

    # --- Audio
    def talk(self):
        p = self.call(1, 4, 1, "0222")
        self.run_loop()
        return p

    def test_narrowband(self):
        self.connect(hf=0)
        self.talk()
        self.assertNotIn("+BCS: 1", self.listen())
        self.assertEqual((self.mixer["BT Mode"], self.mixer["BT_TX Sample Rate"]), ("SCO", "SR_8K"))

    def test_wideband_only_if_stated_everywhere(self):
        self.connect(sdp=0)
        self.talk()
        self.agree(1)
        self.assertEqual(self.mixer["BT Mode"], "SCO")

    def test_fall_back_to_narrowband(self):
        VoiceLink.works = {hs.MSBC: False}
        self.connect()
        self.talk()
        self.assertIn("+BCS: 2", self.listen())
        self.assertEqual(self.say("AT+BCS=2"), ["OK", "+BCS: 1"])
        self.assertEqual(self.say("AT+BCS=1"), ["OK"])
        self.run_loop()
        self.assertEqual(self.mixer["BT Mode"], "SCO")
        self.assertTrue(self.on_headset())

    def test_no_audio_then_at_the_phone(self):
        VoiceLink.works = {hs.MSBC: False, hs.CVSD: False}
        self.connect()
        self.talk()
        self.assertIn("+BCS: 2", self.listen())
        self.assertEqual(self.say("AT+BCS=2"), ["OK", "+BCS: 1"])
        self.assertEqual(self.say("AT+BCS=1"), ["OK"])
        self.run_loop()
        self.assertFalse(self.on_headset())
        self.assertEqual(Check.tuning[-1][0], 0)
        self.assertEqual(len(Channel.open), 2)

    def test_headset_does_not_answer(self):
        self.connect()
        self.talk()
        self.run_loop(1.2)                      # negotiating twice without an answer
        self.assertFalse(self.on_headset())
        self.assertEqual(VoiceLink.all, [])
        self.assertIsNone(self.g.request)

    def test_replug_with_closed_channels(self):
        self.connect()
        self.talk()
        Check.history.clear()
        self.agree(2)
        v = Check.history
        self.assertLess(v.index("close 4"), v.index("BT_RX Mixer EP5=1"))
        self.assertLess(v.index("BT Mode=ESCO"), v.index("BT_RX Mixer EP5=1"))
        self.assertLess(v.index("BT_RX Mixer EP5=1"), v.index("open 4"))

    def speaker(self, on):
        self.k.call(ca.NAME, ca.PATH, ca.NAME, "Speaker", GLib.Variant("(b)", (on,)), None, 0, -1, None, None)
        self.run_loop()

    def test_speaker_and_back(self):
        self.connect()
        self.talk()
        self.agree(2)
        self.speaker(True)
        self.assertFalse(self.on_headset())
        self.assertFalse(VoiceLink.all[-1].open)
        self.assertEqual(self.mixer["BT Mode"], "Unconfigured")
        self.assertEqual(Check.tuning[-1][0], 32)
        self.assertIn(("Changed", True, True, False), self.display)
        self.speaker(False)
        self.agree(2)
        self.assertTrue(self.on_headset())

    def test_switched_on_the_headset(self):
        self.connect()
        self.talk()
        self.agree(2)
        s = VoiceLink.all[-1]
        s.open = False
        s.lost()                                # button "to the phone" on the headset
        self.run_loop()
        self.assertFalse(self.on_headset())
        self.assertEqual(len(Channel.open), 2)
        self.assertEqual(self.listen(), [])     # does not take the audio back at once
        self.assertEqual(self.say("AT+BCC")[0], "OK")
        self.run_loop()
        self.assertEqual(self.say("AT+BCS=2"), ["OK"])
        self.run_loop()
        self.assertTrue(self.on_headset())

    def test_headset_drops_out_and_comes_back(self):
        self.connect()
        self.talk()
        self.agree(2)
        self.hf.close()
        self.run_loop()
        self.assertFalse(self.on_headset())
        self.assertFalse(self.g.headset)
        self.assertEqual(len(Channel.open), 2)
        self.connect()                          # in the middle of the call
        self.assertEqual(self.start[0][:10], "+CIND: 1,0")
        self.say("AT+BCS=2")
        self.run_loop()
        self.assertTrue(self.on_headset())

    def test_hang_up_while_negotiating(self):
        self.connect()
        p = self.talk()
        self.state(p, 7)
        self.say("AT+BCS=2")
        self.run_loop()
        self.assertEqual([s for s in VoiceLink.all if s.open], [])
        self.assertFalse(self.on_headset())
        self.assertEqual(Channel.open, [])

    def test_volume(self):
        self.connect()
        self.say("AT+VGS=9")
        self.talk()
        self.agree(2)
        self.g.key(1)
        self.assertEqual(self.listen(), ["+VGS: 10"])
        self.assertIn(("Volume", 10, 15), self.display)
        self.say("AT+VGS=3")
        self.assertIn(("Volume", 3, 15), self.display)
        self.assertEqual([x for x in Check.tuning if isinstance(x, int)], [])      # voice module stays at full

    def test_noise_suppression_in_the_headset(self):
        self.connect()
        self.say("AT+NREC=0")
        self.talk()
        self.agree(2)
        self.assertEqual(Check.tuning[-1][0], 67)

    def test_without_headset_as_before(self):
        p = self.talk()
        self.assertEqual(Check.tuning, [(0, 16000, 4)])
        self.assertNotIn("BT_RX Mixer EP5", self.mixer)
        self.speaker(True)
        self.assertEqual(Check.tuning[-1], (32, 16000, 4))
        self.assertEqual(Check.history.count("open 4"), 1)    # channels stay open
        self.state(p, 7)
        self.assertEqual(Channel.open, [])


if __name__ == "__main__":
    unittest.main()
