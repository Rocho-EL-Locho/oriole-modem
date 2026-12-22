#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Warning messages against a simulated modem: dbus-run-session -- python3 test_cell_broadcast.py

The messages are made up and never leave this computer: the channel is a socket pair. MODEM_XML can point to the interface
files of another ModemManager version (the property Language of a message exists since 1.26)."""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

from gi.repository import Gio, GLib

H = os.path.dirname(os.path.realpath(__file__)) + "/../src"
T = tempfile.mkdtemp()
XML = os.environ.get("MODEM_XML", "/usr/share/dbus-1/interfaces")
shutil.copytree(XML, T + "/xml", ignore=lambda d, n: [x for x in n if not x.startswith("org.freedesktop.ModemManager1")])
for kind, name, typ in (("Modem", "IgnoredPorts", "as"), ("Bearer", "DisconnectRequest", "b"), ("Call", "DtmfToneDuration", "u")):
    f = "%s/xml/org.freedesktop.ModemManager1.%s.xml" % (T, kind)     # older ModemManager
    x = open(f).read()
    if 'name="%s"' % name not in x:
        open(f, "w").write(x.replace("<property ", '<property name="%s" type="%s" access="read" />\n    <property ' % (name, typ), 1))
os.environ.update(MODEM_TEST_BUS="1", MODEM_SMS=T + "/sms", MODEM_SERVICE_FILE=T + "/service.json", MODEM_STATE=T + "/state",
                  MODEM_SIM_FILE=T + "/sim", MODEM_CBM_FILE=T + "/cbm.json", MODEM_XML=T + "/xml", MODEM_OEM="/nonexistent",
                  MODEM_CHANNEL="/nonexistent", MODEM_AT="/nonexistent")
json.dump({"ims": False}, open(T + "/service.json", "w"))
sys.dont_write_bytecode = True
sys.path.insert(0, H)
ld = importlib.machinery.SourceFileLoader("om", H + "/oriole-modem")
om = importlib.util.module_from_spec(importlib.util.spec_from_loader("om", ld))
ld.exec_module(om)
cbm = om.cbm
log = []
om.log = lambda *a: log.append(" ".join(str(x) for x in a))
DE = [(4370, 4370), (4372, 4372), (4378, 4378), (4383, 4383), (4385, 4385), (4391, 4391), (4396, 4397)]
SECRET = "Probealarm im Test"


class Modem:
    """answers like the modem, remembers what it was asked"""

    def __init__(self):
        self.got, self.radio, self.network, self.cell, self.error = [], 0, b"26201", 77, 0
        self.channels, self.active = b"\0", None
        self.connect()

    def connect(self):
        self.ours, self.theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        om.open_channel = lambda: os.dup(self.ours.fileno())
        threading.Thread(target=self.run, args=(self.theirs,), daemon=True).start()

    def ind(self, mid, d):
        self.theirs.send(struct.pack("<BBHH", 2, 0, mid, 8 + len(d)) + b"\0\0" + d)

    def broadcast(self, pdu):
        self.ind(cbm.INDICATION, struct.pack("<h", len(pdu)) + pdu)

    def run(self, s):
        while True:
            m = s.recv(70000)
            if not m:
                return
            _, _, mid, n, sn, _, _ = struct.unpack_from("<BBHHIBB", m)
            assert n == len(m)
            d, r, e = m[12:], b"", 0
            self.got.append((mid, d))
            if mid == 0x800:
                self.radio = d[0]
            elif mid in (0x700, 0x701):
                r = bytearray(64)
                r[0], r[2], r[3] = self.radio == 2 and (1 if self.network == b"26201" else 5), 14, 14
                r[0xD:0x11], r[0x15:0x19] = struct.pack("<I", 5), struct.pack("<I", self.cell)
            elif mid == 0x702:
                r = self.network + b"#" + b"Test".ljust(32, b"\0") + b"Test".ljust(64, b"\0") + bytes(5)
            elif mid == cbm.CONFIG:
                e = self.error
                if not e:
                    assert len(d) == 1 + 7 * d[0]
                    self.channels = bytes(d)
            elif mid == cbm.ACTIVATION:
                assert len(d) == 4
                self.active = d[0] == 0
            elif mid == cbm.READ:
                r = self.channels
            s.send(struct.pack("<BBHHIBB", 1, 0, mid, 12 + len(r), sn, e, 0) + r)
            if mid == 0x800:
                self.ind(0x802, struct.pack("<I", d[0]))


def at(c, seconds=8):
    if c == "AT+CFUN=4":
        i = bytearray(207)
        for o, t in ((0x0C, b"89000000000000000000"), (0x21, b"262010000000000"), (0x42, b"Telekom.de")):
            i[o:o + len(t)] = t
        i[0x41] = 2
        modem.ind(0x4602, bytes(i[8:]))
        modem.ind(0x4601, struct.pack("<II", 1, 0))
    return {"AT+CGSN": "\r\nIMEI 1: 000000000000000\r\n", "ATI": "g5123b-test"}.get(c)


def mmcli(*x):
    r = subprocess.run(("mmcli",) + x, capture_output=True, text=True, timeout=40,
                       env=dict(os.environ, LC_ALL="C.UTF-8", DBUS_SYSTEM_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"]))
    return r.stdout + r.stderr


def until(f, seconds=10):
    e = time.monotonic() + seconds
    while time.monotonic() < e:
        if f():
            return True
        time.sleep(0.05)
    return False


def inside(f):
    """run f in the main loop of the service -> result"""
    done = threading.Event()
    out = []

    def run():
        out.append(f())
        done.set()
        return False
    GLib.idle_add(run)
    assert done.wait(5)
    return out[0]


def properties(path, interface):
    return bus.call_sync(om.MM, path, "org.freedesktop.DBus.Properties", "GetAll", GLib.Variant("(s)", (interface,)), None, 0, 5000,
                         None).unpack()[0]


def messages():
    p = om.ROOT + "/Modem/0"
    paths = properties(p, om.MM + ".Modem.CellBroadcast")["CellBroadcasts"]
    return [dict(properties(x, om.MM + ".Cbm"), path=x, **{"o" + k: v for k, v in properties(x, cbm.INTERFACE).items()}) for x in paths]


def set_channels(ranges):
    bus.call_sync(om.MM, om.MODEM, om.MM + ".Modem.CellBroadcast", "SetChannels", GLib.Variant("(a(uu))", (ranges,)), None, 0, 20000, None)


def refused(ranges):
    try:
        set_channels(ranges)
    except GLib.Error as e:
        return "InvalidArgs" in e.message
    return False


# 48 single channels: next to the complete tables they join up to 50 ranges, next to the German ones alone they are 63
BYPASS = [(c, c) for c in (4371, 4373, 4375, 4377, 4380, 4382, 4384, 4387, 4389, 4392, 4394, 4398)] + [(10000 + 2 * i,) * 2 for i in range(48)]


def check():
    signals = []
    for name in ("Added", "Deleted"):
        bus.signal_subscribe(None, om.MM + ".Modem.CellBroadcast", name, None, None, 0,
                             lambda c, s, p, i, n, a: signals.append((n, a.unpack()[0])))
    open(T + "/state", "w").write("ONLINE")
    # Channels: list first, then activation, exactly the German ones; nothing before the radio is on
    assert until(lambda: any("Warning messages: channels" in x for x in log)), log
    order = [m for m, _ in modem.got if m in (0x800, cbm.CONFIG, cbm.ACTIVATION, cbm.READ)]
    assert order == [0x800, cbm.CONFIG, cbm.ACTIVATION, cbm.READ], order
    assert cbm.parse_config(modem.channels) == DE and modem.active is True
    assert "THE MODEM SAYS" not in "".join(log), log
    t = mmcli("-m", "0", "--cell-broadcast-status")
    assert "4370" in t and "4396-4397" in t, t
    print("ok channels")

    # One page, 2G format; its repetitions change nothing
    modem.broadcast(cbm.build_gsm(0x5A31, 4370, SECRET + " \xe4\xf6\xfc"))
    assert until(lambda: len(messages()) == 1)
    m = messages()[0]
    assert (m["Text"], m["Channel"], m["MessageCode"], m["Update"], m["State"]) == (SECRET + " \xe4\xf6\xfc", 4370, 0x1A3, 1, 2), m
    assert (m["oLevel"], m["oCountry"], m["oLanguage"], m["oWarning"]) == ("presidential", "262", "de", -1), m
    assert abs(m["oTime"] - time.time()) < 20 and m["oId"].startswith("1112-5a31-")
    assert ("language" in open(T + "/xml/org.freedesktop.ModemManager1.Cbm.xml").read().lower()) == (m.get("Language") == "de")
    t = mmcli("--cbm=0")
    assert SECRET in t and "4370" in t, t
    for _ in range(3):
        modem.broadcast(cbm.build_gsm(0x5A31, 4370, SECRET + " \xe4\xf6\xfc"))
    # Pages in the wrong order, 4G format with several pages, second language
    for i, text in ((2, "zwei"), (1, "eins ")):
        modem.broadcast(cbm.build_gsm(0x4020, 4378, text, page=i, pages=2))
    modem.broadcast(cbm.build_umts(0x4030, 4385, ["Page one. ", "Page two."], 0x10, language="en",
                                   area=cbm.build_area(("wait", 10), ("circle", (52.5, 13.4), 5))))
    assert until(lambda: len(messages()) == 3), (messages(), log)
    assert [(m["Text"], m["oLevel"], m["oLanguage"]) for m in messages()[1:]] == [
        ("eins zwei", "severe", "de"), ("Page one. Page two.", "extreme", "en")], messages()
    assert [n for n, _ in signals] == ["Added"] * 3, signals
    assert "names an area, which is not checked" in "".join(log)
    print("ok messages")

    # Off by default: the test channel. Damaged messages are kept once and do not stop the service
    modem.broadcast(cbm.build_gsm(0x4040, 4398, "Test"))
    for _ in range(3):
        modem.broadcast(cbm.build_gsm(0x4050, 4370, "x")[:4])
        modem.ind(cbm.INDICATION, b"\xff")
    modem.broadcast(cbm.build_gsm(0x4060, 4370, "\r\r"))
    assert until(lambda: any("without a text" in x for x in log)), log
    assert len(messages()) == 3 and any("channel that is off (channel 4398" in x for x in log), log
    assert len([x for x in os.listdir(T + "/sms") if x.startswith("sms-0110-")]) == 2, os.listdir(T + "/sms")
    assert "channels are" not in "".join(log)
    print("ok ignored messages")

    # Deleting: the repetition does not bring it back, an update does
    p = messages()[0]["path"]
    assert "successfully deleted" in mmcli("-m", "0", "--cell-broadcast-delete-cbm=" + p), p
    assert until(lambda: ("Deleted", p) in signals) and len(messages()) == 2
    modem.broadcast(cbm.build_gsm(0x5A31, 4370, SECRET + " \xe4\xf6\xfc"))
    modem.broadcast(cbm.build_gsm(0x5A32, 4370, SECRET + " neu"))
    assert until(lambda: len(messages()) == 3) and messages()[-1]["Text"] == SECRET + " neu"
    time.sleep(0.3)
    assert len(messages()) == 3, messages()
    print("ok deleting")

    # A program (cellbroadcastd) asks for its own list: it adds, and takes nothing away
    set_channels([(919, 919), (4371, 4371), (4370, 4370)])
    want = [(919, 919), (4370, 4372)] + DE[2:]
    assert cbm.parse_config(modem.channels) == want, cbm.parse_config(modem.channels)
    assert [tuple(x) for x in properties(om.MODEM, om.MM + ".Modem.CellBroadcast")["Channels"]] == want
    modem.broadcast(cbm.build_gsm(0x4070, 919, "for the program"))
    assert until(lambda: len(messages()) == 4) and messages()[-1]["oLevel"] == "", messages()
    set_channels([])
    assert cbm.parse_config(modem.channels) == DE
    assert refused([(5, 4)]) and refused([(0, 70000)]) and refused([(i * 2, i * 2) for i in range(60)])
    assert refused(BYPASS), "more ranges than the modem takes"
    set_channels([(10000 + 2 * i,) * 2 for i in range(cbm.MAX_EXTRA)])       # as many as allowed: taken, with all warnings
    assert until(lambda: len(cbm.parse_config(modem.channels)) == cbm.MAX_EXTRA + len(DE))
    set_channels([])
    assert until(lambda: cbm.parse_config(modem.channels) == DE)
    assert cbm.parse_config(modem.channels) == DE
    print("ok channels of programs")

    # Radio off and on: the modem has forgotten them
    n = len(modem.got)
    assert "successfully disabled" in mmcli("-m", "0", "-d")
    time.sleep(0.6)
    assert cbm.CONFIG not in [m for m, _ in modem.got[n:]]
    modem.channels, modem.active = b"\0", None
    assert "successfully enabled" in mmcli("-m", "0", "-e")
    assert until(lambda: modem.active and cbm.parse_config(modem.channels) == DE)
    # The modem refuses: said clearly in the log, not asked every time, and tried again later
    modem.error = 1
    assert "successfully disabled" in mmcli("-m", "0", "-d") and "successfully enabled" in mmcli("-m", "0", "-e")
    assert until(lambda: any("ARE NOT RECEIVED: 0x0106 error 1" in x for x in log)), log
    n = len(modem.got)
    inside(om.D.schedule_net)
    assert until(lambda: 0x702 in [m for m, _ in modem.got[n:]]) and not time.sleep(0.3)
    assert cbm.CONFIG not in [m for m, _ in modem.got[n:]]
    modem.error = 0
    inside(lambda: setattr(om.D, "cb_pause", 0))
    inside(om.D.schedule_net)
    assert until(lambda: om.D.cb_channels == DE)
    # What the modem reads back is compared
    real, cbm.parse_config = cbm.parse_config, lambda d: [(1, 1)]
    inside(lambda: setattr(om.D, "cb_channels", None))
    inside(om.D.schedule_net)
    assert until(lambda: any("THE MODEM SAYS [(1, 1)]" in x for x in log)), log
    cbm.parse_config = real
    print("ok radio and errors")

    # Abroad: the channels of the country are added; ETWS, where the first message has no text
    modem.network = b"44010"
    modem.ind(0x70E, b"")
    abroad = [(4352, 4354), (4356, 4356), (4370, 4379), (4383, 4392), (4396, 4397)]
    assert until(lambda: cbm.parse_config(modem.channels) == abroad), cbm.parse_config(modem.channels)
    n = len(messages())
    modem.broadcast(struct.pack(">HHBB", 0x4080, 4352, 0 << 1 | 1, 0x80) + bytes(50))
    assert until(lambda: len(messages()) == n + 1)
    m = messages()[-1]
    assert (m["oWarning"], m["oLevel"], m["oCountry"], m["Text"]) == (0, "etws", "", "Earthquake warning"), m
    modem.broadcast(cbm.build_gsm(0x5A31, 4370, "same number, other network"))
    assert until(lambda: len(messages()) == n + 2)
    print("ok abroad")

    # The modem crashes and comes back: the messages of the last day are offered again, the repetitions are still known
    before = [(m["oId"], m["Text"]) for m in messages()]
    old = modem.theirs
    os.unlink(T + "/sim")
    modem.connect()
    old.shutdown(socket.SHUT_RDWR)
    assert until(lambda: any("Modem is gone" in x for x in log))
    assert until(lambda: "4392" in mmcli("-m", "0", "--cell-broadcast-status"), 20), log[-10:]
    assert [(m["oId"], m["Text"]) for m in messages()] == before, messages()
    modem.broadcast(cbm.build_gsm(0x5A31, 4370, "same number, other network"))
    time.sleep(0.3)
    assert len(messages()) == len(before)
    # Restart of the service: from the file, only for root; damaged files are not fatal
    assert os.stat(T + "/cbm.json").st_mode & 0o77 == 0
    again = inside(om.D.load_warnings)
    assert again == inside(lambda: om.D.warnings) and len(again) == len(before) + 1      # and the deleted one, without its text
    assert SECRET + " \xe4" not in json.dumps(again, ensure_ascii=False)
    good = open(T + "/cbm.json").read()
    for bad in ("", "[1]", "[{}]", "{", '[{"time": "x"}]'):
        open(T + "/cbm.json", "w").write(bad)
        assert inside(om.D.load_warnings) == [], bad
    open(T + "/cbm.json", "w").write(good)
    # After a day they go
    inside(lambda: [w.update(time=w["time"] - cbm.DAY) for w in om.D.warnings[:-1]])
    inside(om.D.expire_warnings)
    assert until(lambda: len(messages()) == 1) and json.load(open(T + "/cbm.json")) == inside(lambda: om.D.warnings)
    print("ok restart and expiry")
    assert not [x for x in log if SECRET in x or "eins" in x or "26201000" in x or " 77" in x], log      # neither text nor place


def run():
    try:
        check()
        print("all good", flush=True)
        os._exit(0)
    except BaseException:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print("FAILED\n" + "\n".join(log), flush=True)
        os._exit(1)


modem = Modem()
om.at = at
om.sit.manifest = lambda *x: (2, 3, "ab" * 20)
bus = Gio.DBusConnection.new_for_address_sync(
    os.environ["DBUS_SESSION_BUS_ADDRESS"], Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
    None, None)
threading.Thread(target=run, daemon=True).start()
om.main()
