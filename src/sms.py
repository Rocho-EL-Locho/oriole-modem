# SPDX-License-Identifier: GPL-3.0-or-later
"""Read and write SMS PDUs (3GPP TS 23.040, 23.038), without dependencies. Self test: sms.py test

  read(pdu, with_smsc=True) -> dict(kind, from, time, text, part, port, data, silent)   DELIVER and STATUS-REPORT
  write(number, text, ref, report=False) -> [SUBMIT PDU, ...]     without SMSC, several for long texts
"""
import datetime
import sys

# GSM 03.38 default alphabet (written with escapes: the table contains national characters)
GSM = ('@\xa3$\xa5\xe8\xe9\xf9\xec\xf2\xc7\n\xd8\xf8\r\xc5\xe5\u0394_\u03a6\u0393\u039b\u03a9\u03a0\u03a8\u03a3\u0398\u039e\x1b\xc6\xe6'
       '\xdf\xc9 !"#\xa4%&\'()*+,-./0123456789:;<=>?\xa1ABCDEFGHIJKLMNOPQRSTUVWXYZ\xc4\xd6\xd1\xdc\xa7\xbfabcdefghijklmnopqrstuvwxyz'
       '\xe4\xf6\xf1\xfc\xe0')
EXT = {0x0A: "\f", 0x14: "^", 0x28: "{", 0x29: "}", 0x2F: "\\", 0x3C: "[", 0x3D: "~", 0x3E: "]", 0x40: "|", 0x65: "\u20ac"}
EXT_R = {v: k for k, v in EXT.items()}


def unpack_septets(b, n, start=0):
    z = int.from_bytes(b, "little")
    return [(z >> (7 * i)) & 0x7F for i in range(start, n)]


def pack_septets(values, offset=0):
    z = 0
    for i, w in enumerate(values):
        z |= w << (7 * i + offset)
    return z.to_bytes((7 * len(values) + offset + 7) // 8, "little")


def gsm_text(values):
    out, i = "", 0
    while i < len(values):
        if values[i] == 0x1B and i + 1 < len(values):
            i += 1
            out += EXT.get(values[i], GSM[values[i]])
        elif values[i] != 0x1B:
            out += GSM[values[i]]
        i += 1
    return out


def gsm_values(t):
    """-> septets or None if a character is not in the GSM alphabet"""
    r = []
    for c in t:
        if c in EXT_R:
            r += [0x1B, EXT_R[c]]
        elif c != "\x1b" and c in GSM:
            r.append(GSM.index(c))
        else:
            return None
    return r


def nibbles(b):
    return "".join("%x%x" % (x & 15, x >> 4) for x in b)


def address(b, i):
    n, kind = b[i], b[i + 1]
    raw = b[i + 2:i + 2 + (n + 1) // 2]
    if kind >> 4 & 7 == 5:
        a = gsm_text(unpack_septets(raw, n * 4 // 7))
    else:
        a = ("+" if kind >> 4 & 7 == 1 else "") + nibbles(raw)[:n].translate(str.maketrans("abcde", "*#abc"))
    return a, i + 2 + (n + 1) // 2


def timestamp(b):
    w = [(x & 15) * 10 + (x >> 4) for x in b[:6]]
    z = (b[6] & 7) * 10 + (b[6] >> 4)
    zone = datetime.timezone(datetime.timedelta(minutes=15 * z * (-1 if b[6] & 8 else 1)))
    try:
        return datetime.datetime(2000 + w[0], *w[1:6], tzinfo=zone).isoformat()
    except ValueError:
        return None


def encoding(dcs):
    """-> 7, 8 or 16 bit"""
    if dcs >> 6 in (0, 1):
        if dcs & 0x20:
            return 7
        return {0: 7, 1: 8, 2: 16, 3: 7}[dcs >> 2 & 3]
    if dcs >> 4 == 0xE:
        return 16
    if dcs >> 4 == 0xF:
        return 8 if dcs & 4 else 7
    return 7


def user_data(b, udl, dcs, udhi):
    """-> text, part (number, count, running), destination port, raw data for 8 bit"""
    part, port, kind = None, None, encoding(dcs)
    header = b[0] + 1 if udhi and b else 0
    if header:
        i = 1
        while i + 1 < header:
            t, n, d = b[i], b[i + 1], b[i + 2:i + 2 + b[i + 1]]
            if t == 0 and n == 3:
                part = (d[0], d[1], d[2])
            elif t == 8 and n == 4:
                part = (d[0] << 8 | d[1], d[2], d[3])
            elif t == 4 and n == 2:
                port = d[0]
            elif t == 5 and n == 4:
                port = d[0] << 8 | d[1]
            i += 2 + n
    if kind == 7:
        return gsm_text(unpack_septets(b, udl, (header * 8 + 6) // 7)), part, port, None
    if kind == 16:
        return bytes(b[header:udl]).decode("utf-16-be", "replace"), part, port, None
    return "", part, port, bytes(b[header:udl])


def read(b, with_smsc=True):
    b = bytes(b)
    i = b[0] + 1 if with_smsc else 0
    first, mti = b[i], b[i] & 3
    if mti == 0:
        sender, i = address(b, i + 1)
        pid, dcs = b[i], b[i + 1]
        z = timestamp(b[i + 2:i + 9])
        udl = b[i + 9]
        text, part, port, raw = user_data(b[i + 10:], udl, dcs, first & 0x40)
        # silent: type 0 (PID 0x40), only acknowledge, never display (TS 23.040 9.2.3.9)
        return {"kind": "sms", "from": sender, "time": z, "text": text, "part": part, "port": port, "data": raw, "silent": pid == 0x40}
    if mti == 2:
        ref = b[i + 1]
        to, i = address(b, i + 2)
        return {"kind": "report", "ref": ref, "from": to, "time": timestamp(b[i:i + 7]), "delivered": timestamp(b[i + 7:i + 14]),
                "status": b[i + 14], "text": "", "part": None}
    raise ValueError("unknown kind %d" % mti)


def write(number, text, ref=0, report=False):
    international = number.startswith("+")
    z = number.lstrip("+")
    if not z or not all(c in "0123456789*#" for c in z) or len(z) > 20:
        raise ValueError("Number")
    h = z.translate(str.maketrans("*#", "ab")) + ("f" if len(z) % 2 else "")
    dest = bytes([len(z), 0x91 if international else 0x81]) + bytes(int(h[i + 1] + h[i], 16) for i in range(0, len(h), 2))
    w = gsm_values(text)
    if w is not None:
        dcs, single, multi = 0, 160, 153
    else:
        w = [int.from_bytes(text.encode("utf-16-be")[i:i + 2], "big") for i in range(0, len(text.encode("utf-16-be")), 2)]
        dcs, single, multi = 8, 70, 67
    if len(w) <= single:
        pieces = [w]
    else:
        pieces, i = [], 0
        while i < len(w):
            n = min(multi, len(w) - i)
            # do not separate shift characters and surrogate pairs
            if i + n < len(w) and (w[i + n - 1] == 0x1B if dcs == 0 else 0xD800 <= w[i + n - 1] < 0xDC00):
                n -= 1
            pieces.append(w[i:i + n])
            i += n
        if len(pieces) > 255:
            raise ValueError("too long")
    out = []
    for k, t in enumerate(pieces):
        udh = bytes([5, 0, 3, ref & 255, len(pieces), k + 1]) if len(pieces) > 1 else b""
        if dcs == 0:
            d = udh + pack_septets(t, 1) if udh else pack_septets(t)  # 6 byte header = 48 bits, 1 fill bit up to septet 7
            udl = len(t) + (7 if udh else 0)
        else:
            d = udh + b"".join(x.to_bytes(2, "big") for x in t)
            udl = len(d)
        out.append(bytes([0x01 | (0x40 if udh else 0) | (0x20 if report else 0), 0]) + dest + bytes([0, dcs, udl]) + d)
    return out


def test():
    # Known example (PDU conforming to the specification, as in the literature, with a made-up number)
    p = read(bytes.fromhex("07911326040000F0040B911306000000F00000208062917314080CC8F71D14969741F977FD07"))
    assert p["from"] == "+31600000000" and p["text"] == "How are you?" and p["time"].startswith("2002-08-26T19:37:41"), p
    assert timestamp(bytes.fromhex("62211291730040")) == "2026-12-21T19:37:00+01:00"  # 0x40 = 4 quarter hours
    assert timestamp(bytes.fromhex("62211291730048"))[-6:] == "-01:00"
    assert write("+31600000000", "How are you?")[0].hex().upper() == "01000B911306000000F000000CC8F71D14969741F977FD07"

    # Round trip: rebuild the SUBMIT user data into a DELIVER
    def roundtrip(text):
        pieces = []
        for s in write("+491710000000", text, 77):
            i = 2 + 2 + (s[2] + 1) // 2
            d = bytes([0, s[0] & 0x40]) + s[2:i] + bytes([0, s[i + 1]]) + bytes.fromhex("62211291730040") + s[i + 2:]
            pieces.append(read(d))
        assert len(pieces) == 1 or [t["part"] for t in pieces] == [(77, len(pieces), k + 1) for k in range(len(pieces))]
        assert all(t["from"] == "+491710000000" for t in pieces)
        return "".join(t["text"] for t in pieces), len(pieces)
    for t in ("a", "abcdefg", "abcdefgh", "Gr\xfc\xdfe aus \xd6sterreich: 5 \u20ac [ok] {x}", "x" * 160, "x" * 161, "\u20ac" * 80,
              "\u20ac" * 81, "\xe4\xf6\xfc\xdf" * 100, "\u041f\u0440\u0438\u0432\u0435\u0442 \U0001f44b", "\U0001f44b" * 35,
              "\U0001f44b" * 36, "\u1e9e" * 70, "\u1e9e" * 200, "a" * 152 + "\u20ac" + "b" * 50, ""):
        r, n = roundtrip(t)
        assert r == t, (t, r)
    # Sender as text, delivery report
    p = read(bytes.fromhex("00" + "04" + "0DD0D4F29C0E6A96E7" + "0000" + "62211291730040" + "01" + "61"))
    assert p["from"] == "Test Me", p
    p = read(bytes.fromhex("00" + "06" + "2A" + "0C91947100000000" + "62211291730040" + "62211291830040" + "00"))
    assert (p["kind"], p["ref"], p["from"], p["status"]) == ("report", 42, "+491700000000", 0), p
    print("all good")


if __name__ == "__main__" and sys.argv[1:] == ["test"]:
    test()
