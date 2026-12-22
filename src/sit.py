#!/usr/bin/env python3
"""SIT protocol of the modem (channel umts_ipc0), like Android's libsitril (telephony M.3, as root)

  sit.py                     service: set the carrier package, log indications, accept commands
  sit.py ask COMMAND [ARG]   radio 0|1 | radio-state | voice | data | data-allow 0|1 |
                             apn NAME [PROTOCOL USER PASSWORD] | sim | smsc | network-modes [MASK] | ussd CODE | sms-send FILE |
                             connect | disconnect
                             connect: data connection with the APN set last, interface rmnet0 with
                             its own routing table 100 (only for programs bound to rmnet0)
  sit.py sms-list            list the saved SMS (as root, without the service)

Message (little endian): u8 kind (0 request, 1 response, 2 indication), u8 0, u16 number, u16 total
length, for request/response u32 sequence number, u8 error, u8 0; data from 12 (indications from 8).
Source: libsitril.so, vendor.radio.protocol.sit.stream.so (docs/telefonie/2026-12-16-sit-protokoll.md in the main project, German).

Carrier package: After reading the SIM the modem sends 0x4602 (ICCID, IMSI, SPN ...). Android
looks up the package in /vendor/firmware/carrierconfig/cfg.db and answers with 0x4600 (folder, SHA-1 of the
manifest). The modem then reads manifests/ and confseqs/ itself through rfsd.
ICCID, IMSI and SMS never appear in the log.

SMS: New messages and reports (0x010c/0x010d) are written to /var/lib/modem/sms/ (fsync) and only
then acknowledged (0x0102). Without the acknowledgement the network delivers them again. Other 0x01xx indications are
only saved. Reading: sit.py sms-list (as root, without the service); sending: sit.py ask sms-send FILE
(1st line number, rest text; not on the command line, so that nothing of it shows in the process list).
"""
import ipaddress
import os
import re
import select
import socket
import sqlite3
import struct
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sms  # noqa: E402

SOCKET_PATH = "/run/modem-sit.sock"
SMS_DIR = "/var/lib/modem/sms"
CARRIER_PATH = b"/vendor/firmware/carrierconfig"  # as the modem sees it (rfsd in the environment)
_ROOT = os.path.join(os.path.dirname(os.path.realpath(__file__)), "android")
CFG_DB = (_ROOT if os.path.isdir(_ROOT) else "/var/lib/modem/android") + CARRIER_PATH.decode() + "/cfg.db"
REG = {0: "not registered", 1: "registered (home network)", 2: "searching", 3: "denied", 4: "unknown", 5: "roaming"}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def text(b):
    return b.split(b"\0")[0].decode("latin1")


def save(kind, b):
    path = "%s/%s-%d.bin" % (SMS_DIR, kind, time.time_ns())
    with open(path + ".new", "wb") as f:
        f.write(b)
        f.flush()
        os.fsync(f.fileno())
    os.rename(path + ".new", path)
    d = os.open(SMS_DIR, os.O_RDONLY)
    os.fsync(d)
    os.close(d)
    return path


def sms_list():
    """saved SMS, multipart ones assembled"""
    parts, out = {}, []
    for n in sorted(x for x in os.listdir(SMS_DIR) if x.startswith("sms-") and x.endswith(".bin") and x[4:-4].isdigit()):
        with open(os.path.join(SMS_DIR, n), "rb") as f:
            b = f.read()
        try:
            m = sms.read(b[10:10 + b[9]])
        except (ValueError, IndexError) as e:
            out.append({"kind": "unreadable", "from": None, "time": None, "text": "%s: %s" % (n, e)})
            continue
        if m.get("part"):
            k = (m["from"],) + m["part"][:2]
            g = parts.setdefault(k, {})
            g[m["part"][2]] = m
            if len(g) == m["part"][1]:
                del parts[k]
                out.append(dict(g[1], text="".join(g[i]["text"] for i in sorted(g)), part=None))
        else:
            out.append(m)
    for g in parts.values():
        out.append(dict(next(iter(g.values())), text="(incomplete) " + " ... ".join(g[i]["text"] for i in sorted(g))))
    return out


def manifest(mccmnc, spn, gid1, gid2, imsi):
    """Package like CarrierConfigProvider: the most precisely matching row of carrier_info"""
    db = sqlite3.connect("file:%s?mode=ro&immutable=1" % CFG_DB, uri=True)
    best = None
    for cid, pattern, row_spn, row_g1, row_g2 in db.execute(
            "select carrier_id, imsi_prefix_xpattern, spn, gid1, gid2 from carrier_info where mccmnc=?", (mccmnc,)):
        matches = points = 0
        for value, z, weight in ((imsi, pattern, 8), (gid1, row_g1, 4), (spn, row_spn, 2), (gid2, row_g2, 1)):
            z = z or "%"
            if z == "%":
                matches += 1
            elif value and db.execute("select ? like ?", (value[:len(z)] if weight in (1, 4) else value, z)).fetchone()[0]:
                matches += 1
                points += weight
        if matches == 4 and (best is None or points > best[0]):
            h = db.execute("select confman from confmap where carrier_id=?", (str(cid),)).fetchone()
            if h:
                best = (points, cid, h[0])
    return best


class Sit:
    def __init__(self):
        self.fd = os.open("/dev/umts_ipc0", os.O_RDWR | os.O_NONBLOCK)
        self.nr = 0
        self.apn = self.cid = None
        self.unacked = []

    def send(self, mid, data=b""):
        self.nr = (self.nr + 1) & 0x7FFFFFFF or 1
        os.write(self.fd, struct.pack("<BBHHIBB", 0, 0, mid, 12 + len(data), self.nr, 0, 0) + data)
        return self.nr

    def read(self, seconds):
        if not select.select([self.fd], [], [], seconds)[0]:
            return None
        b = os.read(self.fd, 0x10020)
        if len(b) < 8:
            return None
        kind, _, mid, length = struct.unpack_from("<BBHH", b)
        if kind == 2:
            self.indication(mid, b)
            return None
        return (struct.unpack_from("<I", b, 6)[0], mid, b[10], b[12:]) if len(b) >= 12 else None

    def ask(self, mid, data=b"", seconds=30):
        n, end = self.send(mid, data), time.monotonic() + seconds
        while time.monotonic() < end:
            r = self.read(0.5)
            if r and r[0] == n:
                return r[2], r[3]
            if r:
                log("Answer 0x%04x without a question, error %d" % (r[1], r[2]))
        return None, b""

    def indication(self, mid, b):
        if mid >> 8 == 1:
            path = save("sms" if mid in (0x10C, 0x10D) else "sms-%04x" % mid, b)
            log("SMS indication 0x%04x saved, %d bytes" % (mid, len(b)))
            if mid in (0x10C, 0x10D) and len(b) >= 10:
                self.unacked.append((b[8], path))
        elif mid == 0x4602 and len(b) >= 0xB6:
            self.package(b)
        elif mid >> 8 == 5 and len(b) >= 11 + b[10] > 11:  # USSD: state, encoding, length, text
            kind = sms.encoding(b[9])
            d = b[11:11 + b[10]]
            t = sms.gsm_text(sms.unpack_septets(d, len(d) * 8 // 7)) if kind == 7 else d.decode("utf-16-be" if kind == 16 else "latin1", "replace")
            log("USSD (0x%04x, state %d): %s" % (mid, b[8], re.sub(r"\+?\d{7,}", "<number>", t.rstrip("\r\0"))))
        elif mid >> 8 in (2, 3, 6, 0x46):  # SIM, phone book, connections (addresses), carrier package: never contents
            log("Indication 0x%04x, %d bytes%s" % (mid, len(b), ", value %d" % b[8] if mid >> 8 == 0x46 else ""))
        else:
            log("Indication 0x%04x, %d bytes: %s" % (mid, len(b), b[8:32].hex() if mid >> 8 != 4 else "(call)"))

    def acknowledge(self):
        """only after saving; outside of indication(), because this waits for the answer"""
        while self.unacked:
            tpid, path = self.unacked.pop(0)
            e = self.ask(0x102, struct.pack("<IBI", 1, tpid, 0), 10)[0]
            log("SMS acknowledged: error %s" % e)

    def package(self, b):
        iccid, imsi = text(b[0x0C:0x21]), text(b[0x21:0x31]) or text(b[0x31:0x41])
        network, spn = imsi[:3 + b[0x41]], text(b[0x42:0x53])
        rest = b[0x53:]
        log("SIM data: network %s, provider %r, length %d, ICCID %d digits, further used bytes %d" %
            (network, spn, len(b), len(iccid), sum(1 for x in rest if x)))
        m = manifest(network, spn, "", "", imsi) if network else None
        if not m or not iccid:
            log("no carrier package")
            return
        h = bytes.fromhex(m[2])
        n = self.send(0x4600, struct.pack("<I256sI256s", len(CARRIER_PATH), CARRIER_PATH, len(h), h))
        log("Carrier package %s (provider %s) set, question %d" % (m[2][:8], m[1], n))


def apn(a):
    name, protocol = a[0], a[1] if len(a) > 1 else "IPV4V6"
    user, password = (a + ["", "", "", ""])[2:4]
    pdp = {"IP": 1, "IPV6": 2, "IPV4V6": 3}[protocol]
    d = bytearray(0xFB)  # offsets as in the whole message
    d[12], d[13] = 1, 14  # cid, radio technology LTE
    d[14], d[15] = 0, 0   # data profile (0 = default), APN type (0 = default)
    for v, w, n in ((16, name, 100), (117, user, 49), (167, password, 49)):
        w = w.encode()
        if len(w) > n:
            raise ValueError("too long")
        d[v:v + len(w)] = w
    d[217] = 3 if user else 0  # PAP or CHAP
    d[218] = d[248] = pdp
    return bytes(d[12:])


# Nothing may come in from outside over mobile data: postmarketOS's firewall knows only wwan*,
# not rmnet*, and lets SSH through.
# Forwarding: only devices behind a connection shared by NetworkManager (hotspot, USB; always
# 10.42.x.0/24) may go out, and only their replies come back. Any other source stays blocked: while the
# phone shares, it forwards, and the firewall of postmarketOS accepts everything from wlan*, so a device
# in a foreign WiFi could otherwise use the mobile connection. The fib test ties the address to its
# interface. The segment size follows the MTU like in Android's tetherctrl_FORWARD chain. IPv6 stays
# closed: the network gives us one /64 without prefix delegation, NetworkManager cannot share that.
GUARD_RULES = """table inet modem_guard
delete table inet modem_guard
table inet modem_guard {
	chain input {
		type filter hook input priority filter - 10; policy accept;
		iifname != "rmnet*" accept
		ct state { established, related } accept
		icmpv6 type { packet-too-big, time-exceeded, destination-unreachable, nd-neighbor-solicit, nd-neighbor-advert, nd-router-advert } accept
		counter drop
	}
	chain forward {
		type filter hook forward priority filter - 10; policy accept;
		iifname "rmnet*" ct state { established, related } accept
		iifname "rmnet*" counter drop
		oifname "rmnet*" tcp flags & (syn | rst) == syn tcp option maxseg size set rt mtu
		oifname "rmnet*" iifname { "wlan*", "usb*" } ip saddr 10.42.0.0/16 fib saddr . iif oif exists accept
		oifname "rmnet*" counter drop
	}
}
"""


def run_cmd(*a, input=None):
    r = subprocess.run(a, input=input, capture_output=True, text=True)
    if r.returncode:
        raise OSError("%s: %s" % (" ".join(a[:4]), r.stderr.strip()[:120]))


def net_down(dev="rmnet0"):
    for f in ("-4", "-6"):
        while subprocess.run(["ip", f, "rule", "del", "table", "100"], capture_output=True).returncode == 0:
            pass
        subprocess.run(["ip", f, "route", "flush", "table", "100"], capture_output=True)
    subprocess.run(["ip", "addr", "flush", "dev", dev], capture_output=True)
    subprocess.run(["ip", "link", "set", dev, "down"], capture_output=True)


def connect(s):
    if not s.apn:
        return "set apn first"
    d = bytearray(0xF6)  # sit_pdp_setup_data_call_req, first version; up to 219 like the attach APN
    d[12:220] = s.apn[:208]
    e, r = s.ask(0x600, bytes(d[12:]), 60)
    if e or len(r) < 0x84:
        return "error %s, %d bytes" % (e, len(r))
    status, cid, active, kind = struct.unpack_from("<HBBB", r)
    mtu = struct.unpack_from("<I", r, 0x7F)[0]
    if status or not kind:
        return "rejected, reason %d" % status
    v4 = ipaddress.ip_address(r[5:9]) if kind & 1 else None
    v6 = ipaddress.ip_address(r[9:25]) if kind & 2 else None
    dns = []
    if r[0x19] & 1:
        dns += [ipaddress.ip_address(r[i:i + 4]) for i in (0x1A, 0x2E)]
    if r[0x19] & 2:
        dns += [ipaddress.ip_address(r[i:i + 16]) for i in (0x1E, 0x32)]
    dns = [str(x) for x in dns if not x.is_unspecified]
    dev = "rmnet%d" % (cid - 1)
    run_cmd("nft", "-f", "-", input=GUARD_RULES)
    net_down(dev)
    for k, w in (("forwarding", "0"), ("accept_ra", "0"), ("addr_gen_mode", "1")):
        try:
            with open("/proc/sys/net/ipv6/conf/%s/%s" % (dev, k), "w") as f:
                f.write(w)
        except OSError:
            pass
    run_cmd("ip", "link", "set", dev, "up", "mtu", str(mtu if 1280 <= mtu <= 1500 else 1500))
    for a, f, n in ((v4, "-4", 32), (v6, "-6", 64)):
        if a:
            run_cmd("ip", f, "addr", "add", "%s/%d" % (a, n), "dev", dev, "noprefixroute")
            run_cmd("ip", f, "route", "replace", "default", "dev", dev, "table", "100")
            run_cmd("ip", f, "rule", "add", "from", str(a), "table", "100", "priority", "100")
            run_cmd("ip", f, "rule", "add", "oif", dev, "table", "100", "priority", "101")
    s.cid = cid
    with open("/run/modem-dns", "w") as f:
        f.write("\n".join(dns) + "\n")
    return "connected: %s, cid %d, %s, MTU %d, %d DNS servers" % (
        dev, cid, " and ".join(x for x, a in (("IPv4", v4), ("IPv6", v6)) if a), mtu, len(dns))


def disconnect(s):
    e = s.ask(0x601, bytes([s.cid or 1, 0]))[0]
    net_down("rmnet%d" % ((s.cid or 1) - 1))
    s.cid = None
    return "error %s" % e


def sms_send(s, path):
    with open(path, encoding="utf-8") as f:
        number, _, body = f.read().partition("\n")
    out = []
    center = s.ask(0x108)[1]  # length, then address as in the PDU
    for p in sms.write(number.strip(), body.rstrip("\n"), time.time_ns() // 1000000 & 255, report=True):
        d = bytearray(0x10F)  # offsets as in the whole message
        d[12], d[13], d[14] = 0, 1, 0  # like Android without a value: empty SMS center
        if len(center) > 2 and center[0] <= 12:
            d[13:14 + center[0]] = center[:1 + center[0]]
        d[26] = len(p)
        d[27:27 + len(p)] = p
        e, r = s.ask(0x100, bytes(d[12:]), 60)
        reason = struct.unpack_from("<I", r, 0x105 - 12)[0] if len(r) >= 0x109 - 12 else None
        out.append("error %s, number %s, reason %s, %d bytes, receipt %s" % (
            e, r[0] if r else None, reason, len(r), r[5:5 + r[4]].hex() if len(r) > 5 else ""))
        if e:
            break
    return "; ".join(out)


def command(s, a):
    b, a = a[0], a[1:]
    if b == "radio":
        e, _ = s.ask(0x800, struct.pack("<IBB", 2 if a[0] == "1" else 1, 0, 0), 40)
    elif b == "radio-state":
        e, d = s.ask(0x801)
        return "error %s, state %s" % (e, d.hex())
    elif b in ("voice", "data"):
        e, d = s.ask(0x700 if b == "voice" else 0x701)
        if not d:
            return "error %s" % e
        return "%s: %s, rejection %d, radio technology %d (raw: state %d)" % (
            b, REG.get(d[0] % 10, "?"), d[1], d[2] if b == "voice" else d[3], d[0])
    elif b == "data-allow":
        e, _ = s.ask(0x710, bytes([a[0] == "1"]))
    elif b == "apn":
        s.apn = apn(a)
        e, _ = s.ask(0x603, s.apn)
    elif b == "sms-send":
        return sms_send(s, a[0])
    elif b == "ussd":  # the answer of the network arrives as an indication in the log
        w = sms.gsm_values(a[0])
        d = bytearray(0xC5 - 12)
        p = sms.pack_septets(w)
        d[0], d[1], d[2] = 1, 0x0F, len(p)
        d[3:3 + len(p)] = p
        e, _ = s.ask(0x505, bytes(d), 60)
    elif b == "network-modes":  # query without a value, otherwise set the bit mask of the modem (0x206 = 2G only)
        if a:
            e, _ = s.ask(0x74F, struct.pack("<I", int(a[0], 16)))
        else:
            e, d = s.ask(0x750)
            return "error %s, mask %s" % (e, "0x%x" % struct.unpack_from("<I", d)[0] if len(d) >= 4 else d.hex())
    elif b == "smsc":
        e, d = s.ask(0x108)
        return "error %s, SMS center %s" % (e, "set" if len(d) > 1 and d[0] > 1 else "missing")
    elif b == "connect":
        return connect(s)
    elif b == "disconnect":
        return disconnect(s)
    elif b == "sim":
        e, d = s.ask(0x200)
        return "error %s, %d bytes" % (e, len(d))
    elif b == "raw":  # only known reading queries without data
        if int(a[0], 16) not in (0x108, 0x200, 0x602, 0x700, 0x701, 0x702, 0x703, 0x70B, 0x750, 0x801, 0x900):
            return "not in the list of reading queries"
        e, d = s.ask(int(a[0], 16))
        return "error %s, %d bytes: %s" % (e, len(d), d[:64].hex())
    else:
        return "unknown"
    return "error %s" % e


def service():
    os.umask(0o077)
    os.makedirs(SMS_DIR, exist_ok=True)
    s = Sit()
    t = time.localtime()
    log("Setting the time: error", s.ask(0x949, bytes([t.tm_year - 1900, t.tm_mon - 1, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec]), 5)[0])
    if os.path.exists(SOCKET_PATH):
        os.unlink(SOCKET_PATH)
    u = socket.socket(socket.AF_UNIX)
    u.bind(SOCKET_PATH)
    u.listen(4)
    log("ready")
    while True:
        if s.unacked:
            s.acknowledge()
        r = select.select([s.fd, u], [], [])[0]
        if s.fd in r:
            a = s.read(0)
            if a:
                log("Answer 0x%04x to %d: error %d" % (a[1], a[0], a[2]))
        if u in r:
            c, _ = u.accept()
            try:
                c.settimeout(5)
                z = c.makefile("r").readline().rstrip("\n").split("\t")
                c.settimeout(60)
                c.sendall((command(s, z) + "\n").encode())
            except (OSError, ValueError, IndexError, KeyError) as e:
                log("Command:", repr(e))
            c.close()


def main():
    if sys.argv[1:2] == ["ask"]:
        c = socket.socket(socket.AF_UNIX)
        c.connect(SOCKET_PATH)
        c.sendall("\t".join(sys.argv[2:]).encode() + b"\n")
        print(c.makefile().read().strip())
    elif sys.argv[1:2] == ["sms-list"]:
        for m in sms_list():
            print("%s  %s  %s\n    %s" % (m["time"], m["kind"], m["from"], m["text"].replace("\n", "\n    ")))
    elif not sys.argv[1:]:
        service()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
