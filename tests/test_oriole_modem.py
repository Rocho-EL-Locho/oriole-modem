#!/usr/bin/env python3
"""Test of oriole-modem against a simulated modem: dbus-run-session -- python3 test_oriole_modem.py
Needs ModemManager's XML files (MODEM_XML) and mmcli. Runs only on the session bus, without network commands.

The XML files of an older ModemManager lack a few properties that the service publishes; the test adds them to a copy."""
import glob
import importlib.machinery
import importlib.util
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tty

H = os.path.dirname(os.path.realpath(__file__)) + "/../src"
T = tempfile.mkdtemp()
os.makedirs(T + "/sms")


def xml_copy():
    src = os.environ.get("MODEM_XML", "/usr/share/dbus-1/interfaces")
    os.makedirs(T + "/xml")
    for f in glob.glob(src + "/org.freedesktop.ModemManager1*.xml"):
        shutil.copy(f, T + "/xml")
    for kind, name, typ in (("Modem", "IgnoredPorts", "as"), ("Bearer", "DisconnectRequest", "b"), ("Call", "DtmfToneDuration", "u"),
                            ("Cbm", "Language", "s")):
        f = "%s/xml/org.freedesktop.ModemManager1.%s.xml" % (T, kind)
        s = open(f).read()
        if 'name="%s"' % name not in s:
            s = s.replace("<property ", '<property name="%s" type="%s" access="read" />\n    <property ' % (name, typ), 1)
            open(f, "w").write(s)
    return T + "/xml"


oem, oem_service = os.openpty()      # side channel (/dev/oem_ipc1)
tty.setraw(oem_service)
os.environ["MODEM_OEM"] = os.ttyname(oem_service)
os.environ.update(MODEM_TEST_BUS="1", MODEM_SMS=T + "/sms", MODEM_SERVICE_FILE=T + "/service.json", MODEM_STATE=T + "/state",
                  MODEM_SIM_FILE=T + "/sim", MODEM_CBM_FILE=T + "/cbm.json", MODEM_APPS="mmcli", MODEM_XML=xml_copy(),
                  DBUS_SYSTEM_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"])
sys.dont_write_bytecode = True
sys.path.insert(0, H)
import sms  # noqa: E402

a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
log, sent, answers = [], [], {"radio": 0}
SMSC = "0791947100000000"           # made-up SMS center (made-up number)


def ind(mid, d):
    b.send(struct.pack("<BBHH", 2, 0, mid, 8 + len(d)) + b"\0\0" + d)


def deliver(number, text, **k):
    r = []
    for s in sms.write(number, text, 9):
        i = 2 + 2 + (s[2] + 1) // 2
        p = bytes([0, s[0] & 0x40]) + s[2:i] + bytes([k.get("pid", 0), s[i + 1]]) + bytes.fromhex("62211291730040") + s[i + 2:]
        r.append(bytes([7, len(p)]) + p)
    return r


def call(nr, state, remote):
    g = ("<sip:%s@ims.example;user=phone>" % remote).encode() if remote else b""
    f = struct.pack("<H", len(g)) + g
    return bytes([1, 0, nr, state, 0, 1, 0, 0, 0]) + bytes(2) + bytes(2) + f + bytes(3) + f


def modem():
    while True:
        m = b.recv(70000)
        if not m:
            return
        _, _, mid, n, sn, _, _ = struct.unpack_from("<BBHHIBB", m)
        assert n == len(m), (hex(mid), n, len(m))
        log.append(mid)
        d, r, after = m[12:], b"", None
        if mid == 0x800:
            answers["radio"] = d[0]
            after = lambda: (ind(0x802, struct.pack("<I", d[0])), ind(0x70E, b""))  # noqa: E731
        elif mid in (0x700, 0x701):
            on = answers["radio"] == 2
            r = bytes([1 if on else 0, 0, 14, 14]) + bytes(60)
        elif mid == 0x702:
            r = b"26201#" + b"Telekom.de".ljust(32, b"\0") + b"Telekom.de".ljust(64, b"\0") + bytes(5)
        elif mid == 0x900:
            w = [0x7FFFFFFF] * 49
            w[16], w[17] = 106, 5
            r = struct.pack("<H49i", 4, *w)
        elif mid == 0x108:
            r = bytes.fromhex("08" + SMSC + "00000000000000")[:13]
        elif mid == 0x100:
            n2 = d[26 - 12]
            sent.append(d[27 - 12:27 - 12 + n2])
            assert d[1] == 8 and d[2:10] == bytes.fromhex(SMSC), d[:12].hex()
            r = bytes([len(sent)]) + bytes(252)
        elif mid == 0x600:
            if d[0] == 2:
                assert d[3] == 1 and d[4:7] == b"ims"
                answers["ims"] = 1
            e = bytearray(0xF0)
            e[2], e[3], e[4] = d[0], 2, 3
            e[5:9], e[9:25] = bytes([192, 0, 2, 10]), bytes.fromhex("2a01059812345678") + bytes(7) + b"\1"
            e[0x19], e[0x1A:0x1E], e[0x1E:0x2E] = 3, bytes([10, 74, 210, 210]), bytes.fromhex("2a0105980000") + bytes(9) + b"\5"
            e[0x7F:0x83] = struct.pack("<I", 1500)
            r = bytes(e)
            answers["apn"] = d[4:104].split(b"\0")[0] if d[0] != 2 else answers.get("apn")
        elif mid == 0x602:
            e = bytearray(0x118)
            e[2], e[3] = (3, 2) if not answers.get("ims") else (2, 2)
            e[9:25], e[0x4F:0x5F] = b"\x20" * 16, b"\x21" * 16
            r = b"\1" + bytes(e)
        elif mid == 0xD1B:
            assert n == 12 + 260 and d[0] == 8 and d[1:9] == bytes.fromhex(SMSC), d[:12].hex()
            sent.append(d[14:14 + d[13]])
            r = struct.pack("<I", len(sent)) + bytes(249)
        elif mid == 0xD08:
            after = lambda: ind(0xD05, bytes([2, 3]) + bytes(10))  # noqa: E731
        elif mid == 0xD00:
            answers["dialed"] = d[5:5 + d[3]].decode()
            after = lambda: (ind(0xD04, call(0, 2, answers["dialed"])), ind(0xD04, call(0, 3, answers["dialed"])),  # noqa: E731
                             ind(0xD04, call(0, 0, answers["dialed"])))
        elif mid == 0xD02:
            after = lambda: ind(0xD04, call(1, 0, "+491710000009"))  # noqa: E731
        elif mid == 0xD03:
            answers["hung_up"] = bytes(d[:3])
            after = lambda: ind(0xD04, call(d[0], 6, ""))  # noqa: E731
        elif mid == 0x605:
            answers["fast_dormancy"] = bytes(d)
        elif mid == 0x601:
            answers["torn_down"] = answers.get("torn_down", b"") + d[:1]
            after = lambda: ind(0x604, b"\0")  # noqa: E731
        b.send(struct.pack("<BBHHIBB", 1, 0, mid, 12 + len(r), sn, 0, 0) + r)
        if after:
            after()


def load():
    ld = importlib.machinery.SourceFileLoader("om", H + "/oriole-modem")
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader("om", ld))
    ld.exec_module(m)
    m.open_channel = lambda: os.dup(a.fileno())

    def at(c, seconds=8):
        if c == "AT+CFUN=4" and not answers.get("sim"):
            answers["sim"] = 1
            i = bytearray(207)
            for o, t in ((0x0C, b"89000000000000000000"), (0x21, b"262010000000000"), (0x42, b"Telekom.de")):
                i[o:o + len(t)] = t
            i[0x41] = 2
            ind(0x4602, bytes(i[8:]))
            ind(0x4601, struct.pack("<II", 1, 0))
        return {"AT+CGSN": "\r\nIMEI 1: 000000000000000\r\n", "ATI": "g5123b-test"}.get(c)
    m.at = at
    m.sit.manifest = lambda *x: (2, 3, "ab" * 20)
    return m


def mmcli(*x):
    r = subprocess.run(("mmcli",) + x, capture_output=True, text=True, env=dict(os.environ, LC_ALL="C.UTF-8"), timeout=40)
    return r.stdout + r.stderr


def until(f, seconds=20):
    e = time.monotonic() + seconds
    while time.monotonic() < e:
        if f():
            return True
        time.sleep(0.2)
    return False


def check():
    try:
        open(T + "/state", "w").write("ONLINE")
        for n, x in enumerate(deliver("+491710000000", "old SMS")):
            open(T + "/sms/sms-%d.bin" % n, "wb").write(struct.pack("<BBHH", 2, 0, 0x10C, 0) + b"\0\0" + x)
        assert until(lambda: "registered" in mmcli("-m", "0")), mmcli("-m", "0")
        t = mmcli("-m", "0")
        for w in ("Telekom.de", "26201", "lte", "64%", "g5123b-test", "000000000000000", "home", "rmnet0 (net)"):
            assert w in t, (w, t)
        assert answers["torn_down"] == b"\3", answers
        assert "262010000000000" in mmcli("-i", "0"), mmcli("-i", "0")
        assert "old SMS" in mmcli("-s", "0"), mmcli("-s", "0")
        # Reception, multipart in the wrong order; first saved, then acknowledged
        for x in deliver("+491710000001", "Hello " * 40)[::-1]:
            ind(0x10C, x)
        assert until(lambda: log.count(0x102) == 2 and "SMS/1" in mmcli("-m", "0", "--messaging-list-sms")), log
        assert "Hello " * 10 in mmcli("-s", "1").replace("\n", ""), mmcli("-s", "1")
        # silent SMS: acknowledged but not shown
        ind(0x10C, deliver("+491710000002", "silent", pid=0x40)[0])
        assert until(lambda: log.count(0x102) == 3)
        assert "SMS/2" not in mmcli("-m", "0", "--messaging-list-sms")
        # Sending and delivery report
        o = mmcli("-m", "0", "--messaging-create-sms=text='Hello \u00e4',number='+491710000003',delivery-report-request=yes")
        assert "SMS/2" in o, o
        assert "successfully sent" in mmcli("-s", "2", "--send"), mmcli("-s", "2")
        assert sent[0] == sms.write("+491710000003", "Hello \u00e4", 0, True)[0], sent
        assert "sent" in mmcli("-s", "2")
        p = bytes.fromhex("0006") + bytes([1]) + bytes.fromhex("0C91947100000030") + bytes.fromhex("6221129173004062211291830040") + b"\0"
        ind(0x10D, bytes([7, len(p)]) + p)
        assert until(lambda: "2026-12-21T19:38" in mmcli("-s", "2")), mmcli("-s", "2")
        # Deleting: into the archive
        assert "successfully deleted" in mmcli("-m", "0", "--messaging-delete-sms=1")
        assert len(os.listdir(T + "/sms/archive")) >= 2, os.listdir(T + "/sms/archive")
        assert not os.path.exists(T + "/sms/archiv")
        # App fetches the SMS and is terminated right away (here mmcli): the SMS comes back
        assert until(lambda: "SMS/3" in mmcli("-m", "0", "--messaging-list-sms")), mmcli("-m", "0", "--messaging-list-sms")
        assert "Hello " * 10 in mmcli("-s", "3").replace("\n", ""), mmcli("-s", "3")
        # Data
        o = mmcli("-m", "0", "--simple-connect=apn=internet.telekom,ip-type=ipv4v6")
        assert "successfully connected" in o, o
        assert answers["apn"] == b"internet.telekom"
        assert answers["fast_dormancy"] == bytes([0, 6, 10, 6]), answers    # Telekom, like Android's RIL
        t = mmcli("-b", "0")
        for w in ("rmnet0", "192.0.2.10", "10.74.210.210", "2a01:598:1234:5678::1", "connected: yes", "1500"):
            assert w in t, (w, t)
        assert "connected" in mmcli("-m", "0")
        # Interruption by the network
        ind(0x604, b"\0")
        assert until(lambda: "connected: no" in mmcli("-b", "0")), mmcli("-b", "0")
        assert "successfully connected" in mmcli("-m", "0", "--simple-connect=apn=internet.telekom")
        assert "successfully disconnected" in mmcli("-m", "0", "--simple-disconnect")
        # The settings were written under the new name, with the new keys
        import json
        saved = json.load(open(T + "/service.json"))
        assert saved["enabled"] is True and saved["modes"] == 10 and "an" not in saved and "arten" not in saved, saved
        assert saved["apn"]["26201"][0] == "internet.telekom", saved
        assert not os.path.exists(T + "/dienst.json")
        # Radio off and on
        assert "successfully disabled" in mmcli("-m", "0", "-d") and until(lambda: "disabled" in mmcli("-m", "0"))
        assert answers["radio"] == 1
        assert "successfully enabled" in mmcli("-m", "0", "-e") and until(lambda: "registered" in mmcli("-m", "0"))
        # Calls: dialed, talked, hung up; accepted; rejected
        assert until(lambda: 0xD08 in log and om.D.ims_state == "on")
        watcher = subprocess.Popen(["gdbus", "monitor", "--session", "--dest", "org.freedesktop.ModemManager1"], stdout=subprocess.PIPE, text=True)
        time.sleep(1)
        o = mmcli("-m", "0", "--voice-create-call=number=+491710000008")
        assert "Call/0" in o, o
        time.sleep(0.5)
        watcher.terminate()     # GNOME Calls dials only when CallAdded comes
        assert "Voice.CallAdded (objectpath '/org/freedesktop/ModemManager1/Call/0'" in watcher.stdout.read()
        assert "successfully started" in mmcli("-o", "0", "--start") and until(lambda: "active" in mmcli("-o", "0")), mmcli("-o", "0")
        assert answers["dialed"] == "+491710000008"
        assert until(lambda: 0xA0A in log and 0xA05 in log)
        assert "successfully hung up" in mmcli("-o", "0", "--hangup") and until(lambda: "terminated" in mmcli("-o", "0"))
        assert answers["hung_up"] == b"\0\1\0"
        ind(0xD01, bytes([1, 0, 1]) + struct.pack("<H", 17) + b"tel:+491710000009")
        assert until(lambda: "ringing-in" in mmcli("-o", "1")), mmcli("-m", "0", "--voice-list-calls")
        t = mmcli("-o", "1")
        assert "+491710000009" in t and "incoming" in t, t
        assert "successfully accepted" in mmcli("-o", "1", "--accept") and until(lambda: "active" in mmcli("-o", "1")), mmcli("-o", "1")
        assert "successfully" in mmcli("-o", "1", "--hangup") and until(lambda: "terminated" in mmcli("-o", "1"))
        ind(0xD01, bytes([1, 0, 2]) + struct.pack("<H", 17) + b"tel:+491710000009")
        assert until(lambda: "ringing-in" in mmcli("-o", "2"))
        assert "successfully" in mmcli("-o", "2", "--hangup") and until(lambda: "terminated" in mmcli("-o", "2"))
        assert answers["hung_up"] == b"\2\1\2", answers
        assert "successfully" in mmcli("-m", "0", "--voice-delete-call=2")
        # Signal indication: taken over without asking
        w = [0x7FFFFFFF] * 49
        w[16], w[17] = 120, 9
        n = len(log)
        ind(0x906, struct.pack("<H49i", 4, *w))
        assert until(lambda: om.D.bus.get(om.MODEM, "Modem.Signal", "Lte")["rsrp"].unpack() == -120)
        time.sleep(0.6)
        assert log[n:] == [], log[n:]
        # Temperature of the modem: answer the request, otherwise it repeats it
        os.write(oem, bytes.fromhex("0801150a0000001dab000000520c0a0a0a080800108094021801"))
        assert os.read(oem, 100) == bytes.fromhex("0802150a0000001dab00000052021200")
        # Waking up with a dark display: have it filter only when it turns on
        dark = [True]
        om.display_off, om.D.inhibit = lambda: dark[0], lambda: None
        n = len(log)
        om.GLib.idle_add(lambda: (om.D.sleep(True), False)[1])
        assert until(lambda: 0x928 in log[n:])
        n = len(log)
        om.GLib.idle_add(lambda: (om.D.sleep(False), False)[1])
        time.sleep(1.5)
        assert 0x928 not in log[n:], log[n:]
        dark[0] = False
        assert until(lambda: 0x928 in log[n:])
        # Modem disappears
        b.shutdown(socket.SHUT_RDWR)
        assert until(lambda: "No modems" in mmcli("-L")), mmcli("-L")
        print("all good", flush=True)
        os._exit(0)
    except BaseException as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print("FAILED", repr(e)[:1500], flush=True)
        os._exit(1)


threading.Thread(target=modem, daemon=True).start()
om = load()
threading.Thread(target=check, daemon=True).start()
om.main()
