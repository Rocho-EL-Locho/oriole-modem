# SPDX-License-Identifier: GPL-3.0-or-later
"""IMS (VoLTE) on the Samsung Shannon 5123: messages and the registration flow.

The flow and the layout of the AIMS messages come from the "shannon" plugin for ModemManager by TheNoswad
(https://github.com/TheNoswad/pixel6-mainline-nura, temp/modemmanager/0003-plugin-shannon.patch, mm-shannon-ims.c,
GPL-3.0-or-later), which in turn read them from Android's ShannonIms app. Rewritten here in Python.

The modem speaks SIP and RTP itself. The AP only sets up the IMS data connection (APN "ims", cid 2), tells the modem
addresses and the P-CSCF, and receives registration and calls as indications.
"""
import struct

CID = 2
SETUP, DEACT, LIST = 0x600, 0x601, 0x602
VOICE_OP = 0x91A
DIAL, RING, ANSWER, HANGUP, STATUS, REGISTERED = 0xD00, 0xD01, 0xD02, 0xD03, 0xD04, 0xD05
HIDDEN_MENU, ADD_PDN, DTMF = 0xD07, 0xD08, 0xD0A
SMS_SEND, SMS_SEND_MORE, SMS_OK, SMS_NEW, SMS_REPORT = 0xD1B, 0xD1C, 0xD1D, 0xD1E, 0xD20
DEL_PDN, STACK_START, STACK_STOP = 0xD38, 0xD39, 0xD3A
AUDIO_CLOCK, AUDIO_PATH, MUTE = 0xA0A, 0xA05, 0xA00
VOICE_BANDWIDTH = 0xA0C       # indication: byte 8 = bandwidth (0 8 kHz, 1 16 kHz, 8 32 kHz, 9 48 kHz; libsitril, libgooglerilaudio)
# state of the modem -> MMCallState (1 dialing, 2 ringing there, 3 ringing here, 4 talking, 5 held, 6 call waiting, 7 ended)
STATE_MAP = {0: 4, 1: 5, 2: 1, 3: 2, 4: 3, 5: 6, 6: 7, 7: 5, 8: 5}


def data_call(cid, apn, pdp=3, kind=0, pcscf=0, user="", password="", auth=0):
    """0x0600 in the second version (0x27E bytes). The short one is rejected by carrier packages with URSP rules for any
    APN other than the attach one, with reason 2253 (MATCH_ALL_RULE_NOT_ALLOWED)."""
    d = bytearray(0x27E)  # offsets as in the whole message
    d[0x0C], d[0x0D], d[0x0E], d[0x0F] = cid, 14, 1 if kind else 0, kind
    a = apn.encode()[:100]
    d[0x10:0x10 + len(a)] = a
    for v, w in ((0x75, user), (0xA7, password)):
        w = w.encode()[:49]
        d[v:v + len(w)] = w
    d[0xD9], d[0xDA], d[0xDB] = auth, pdp, pcscf
    d[0xF5] = 1
    d[0xFC:0x100] = d[0x101:0x105] = b"\xff" * 4   # no network slice
    d[0x105], d[0x106] = 1, 2                       # matchAllRuleAllowed, traffic by DNN
    d[0x10A:0x10A + len(a)] = a
    return bytes(d[12:])


def entry(lst, cid):
    """Entry of a data connection from 0x0602"""
    if not lst or not lst[0]:
        return None
    n = (len(lst) - 1) // lst[0]
    for i in range(lst[0]):
        e = lst[1 + i * n:1 + (i + 1) * n]
        if len(e) >= 0x7F and e[2] == cid and e[3]:
            return e
    return None


def pdn(e):
    """Addresses from an entry; None without an address or without a P-CSCF"""
    v4, v6 = e[5:9], e[9:25]
    p4 = [e[0x43 + 4 * i:0x47 + 4 * i] for i in range(3)]
    p6 = [e[0x4F + 16 * i:0x5F + 16 * i] for i in range(3)]
    r = {"v4": v4, "v6": v6, "p4": [x for x in p4 if any(x)], "p6": [x for x in p6 if any(x)],
         "dns": [(e[0x1A:0x1E], e[0x1E:0x2E]), (e[0x2E:0x32], e[0x32:0x42])]}
    return r if (any(v4) or any(v6)) and (r["p4"] or r["p6"]) else None


def menu(manufacturer, model, build, device, version, ident):
    """HIDDEN_MENU, two parts: times and device identification; video (none)"""
    def number(t, v):
        return struct.pack("<Hi", t, v)

    def text(t, v):
        return struct.pack("<H", t) + v.encode() + b"##"
    d = b"".join(number(t, 30) for t in (523, 527, 529, 531, 533))
    d += text(772, manufacturer) + text(773, model) + text(774, build) + text(775, device) + text(776, version) + text(519, ident)
    d += b"".join(number(t, v) for t, v in ((1044, 1), (1045, 1), (1080, 0), (1081, 0), (1082, 0), (1084, 0)))
    m = bytes([3, 3, 0]) + bytes(15)
    return struct.pack("<BH", 1, len(d)) + d, struct.pack("<BH", 0, len(m)) + m


def add_pdn(p):
    h4, h6 = any(p["v4"]), any(p["v6"])
    b = bytes([2, 3 if h4 and h6 else 2 if h6 else 1]) + p["v4"] + p["v6"]
    b += bytes([17, 0, 0, 1, 0, 0]) + struct.pack("<H", 0x23) + bytes([0, 0, 1]) + bytes(6)
    b += bytes([len(p["p4"])]) + b"".join(p["p4"]) + bytes([len(p["p6"])]) + b"".join(p["p6"])
    b += b"".join(a + c for a, c in p["dns"])
    b += bytes(23) + bytes(4) + bytes(10) + bytes(4) + bytes(2) + bytes(4) + bytes(33)
    s = bytes([1, 0, 8, 0]) + bytes(8)
    return b + struct.pack("<H", len(s)) + s


def number(b):
    """'<sip:+49...@host;user=phone>' -> '+49...'"""
    t = b.split(b"\0")[0].decode("latin1").strip().lstrip("<")
    if t[:4].lower() in ("sip:", "tel:"):
        t = t[4:]
    for c in "@;>":
        t = t.split(c)[0]
    return t


def dial(n):
    b = n.encode()[:513]
    return (struct.pack("<HBH", 1, 0, len(b)) + b).ljust(679, b"\0")


def answer():
    return struct.pack("<HHH", 1, 1, 0)


def hangup(nr, reject=False):
    return bytes([nr, 1, 2 if reject else 0])


def tone(nr, char):
    return bytes([nr, 0, ord(char)])


def ringing(d):
    """0x0d01 -> (number of the call, phone number)"""
    if len(d) < 5:
        return None
    n = struct.unpack_from("<H", d, 3)[0]
    return d[2], number(d[5:5 + n])


def status(d):
    """0x0d04 -> dict(nr, state like MMCallState, reason, remote)"""
    o = [0]

    def u8():
        o[0] += 1
        return d[o[0] - 1]

    def u16():
        o[0] += 2
        return d[o[0] - 2] | d[o[0] - 1] << 8

    def field():
        n = u16()
        o[0] += n
        if o[0] > len(d):
            raise IndexError
        return d[o[0] - n:o[0]]
    try:
        u16()
        r = {"nr": u8(), "state": STATE_MAP.get(u8(), 0), "reason": 0, "remote": ""}
        multiple, n = u8(), u8()
        if multiple:
            for _ in range(n):
                u8(), u8(), field()
        u8()
        r["reason"] = u8()
        u8()
        field()
        u16()
        a = field()
        u16()
        u8()
        b = field()
        r["remote"] = number(b) or number(a)
        r["connected"] = number(a)
    except IndexError:
        if o[0] < 4:
            return None
    return r
