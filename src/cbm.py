# SPDX-License-Identifier: GPL-3.0-or-later
"""Cell broadcast: public warning messages (DE-Alert, EU-Alert, ETWS). Self test: cbm.py test

Messages of the modem (SIT, from libsitril): 0x0105 reads the channel list, 0x0106 sets it, 0x0107 switches the reception on
or off, 0x0110 delivers a message or a page of one. Format of the messages: 3GPP TS 23.041 and 23.038, read like Android's
CellBroadcastService does. The channel tables follow the configuration of Android's CellBroadcastReceiver; the German one
matches TR DE-Alert 1.1 of the Bundesnetzagentur, tables 3 and 5.

  config(ranges), activation(on), parse_config(data)           requests and the answer to 0x0105
  decode(pdu)                                                  one page or message -> dict
  Pages().add(pdu, location, now)                              collects pages -> finished message or None
  duplicate(message, earlier, now)                             received before (24 h, serial number, channel, place)
  wanted(countries, switches, extra)                           channels to receive
  find(channel, countries) -> (country, Range), style(country, channel)    what kind of alert it is and how it is shown

No dependencies besides sms.py; the network service and the alert program of the session both use this file."""
import itertools
import os
import struct
import sys
from typing import NamedTuple

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import sms  # noqa: E402

READ, CONFIG, ACTIVATION, INDICATION = 0x105, 0x106, 0x107, 0x110
MAX_RANGES = 50
MAX_EXTRA = 40          # ranges programs may add: our own lists have at most 10 in every combination of tables and switches
DAY = 86400
# D-Bus interface of our own on the message object, next to ModemManager's Cbm (which knows neither time nor language)
INTERFACE = "org.oriole.CellBroadcast.Message"
INTERFACE_XML = """<node><interface name="%s">
  <property name="Id" type="s" access="read"/>
  <property name="Time" type="x" access="read"/>
  <property name="Language" type="s" access="read"/>
  <property name="Country" type="s" access="read"/>
  <property name="Level" type="s" access="read"/>
  <property name="Warning" type="i" access="read"/>
</interface></node>""" % INTERFACE


# ---- Channels ----

class Range(NamedTuple):
    first: int
    last: int
    level: str
    other_language: bool = False        # copy in a second language: only shown if the phone is set to it


# "": Android's table for every country without one of its own, plus 4396-4399, which most of its tables for Europe and North
# America add. Android has 67 tables (Android 17); only the German one is taken over, so abroad this can differ from Android.
CHANNELS = {
    "": (
        Range(4352, 4354, "etws"), Range(4356, 4356, "etws"), Range(4355, 4355, "etws-test"),
        Range(4370, 4370, "presidential"), Range(4383, 4383, "presidential"),
        Range(4371, 4372, "extreme"), Range(4384, 4385, "extreme"),
        Range(4373, 4378, "severe"), Range(4386, 4391, "severe"),
        Range(4379, 4379, "amber"), Range(4392, 4392, "amber"),
        Range(4396, 4397, "public-safety"),
        Range(4380, 4380, "monthly-test"), Range(4393, 4393, "monthly-test"),
        Range(4381, 4381, "exercise"), Range(4394, 4394, "exercise"),
        Range(4382, 4382, "operator"), Range(4395, 4395, "operator"),
        Range(4398, 4399, "test")),
    "262": (
        Range(4370, 4370, "presidential"), Range(4383, 4383, "presidential", True),
        Range(4372, 4372, "extreme"), Range(4385, 4385, "extreme", True),
        Range(4378, 4378, "severe"), Range(4391, 4391, "severe", True),
        Range(4396, 4396, "public-safety"), Range(4397, 4397, "public-safety", True),
        Range(4380, 4380, "monthly-test"), Range(4393, 4393, "monthly-test", True),
        Range(4381, 4381, "exercise"), Range(4394, 4394, "exercise", True),
        Range(4382, 4382, "operator"), Range(4395, 4395, "operator", True),
        Range(4398, 4398, "test"), Range(4399, 4399, "test", True)),
}
# What the user can switch, with Android's defaults. "presidential" and "etws" are not here: they are always on.
SWITCHES = {"extreme": True, "severe": True, "public-safety": True, "amber": True, "test": False, "exercise": False,
            "operator": False, "monthly-test": False, "etws-test": False}


def country_table(mcc):
    """-> key in CHANNELS"""
    return mcc if mcc in CHANNELS else ""


def countries(network, home):
    """tables that apply, the one of the network first: Android adds the country it is visiting to the one of the SIM"""
    return list(dict.fromkeys(country_table(m) for m in (network, home) if m)) or [""]


def enabled(level, switches):
    if level not in SWITCHES:
        return True
    value = switches.get(level, SWITCHES[level])
    return value if isinstance(value, bool) else SWITCHES[level]


def find(channel, tables):
    """-> (table, Range) or None"""
    for t in tables:
        for r in CHANNELS[t]:
            if r.first <= channel <= r.last:
                return t, r
    return None


def merge(ranges):
    """sorted, without overlaps; neighbours become one range"""
    out = []
    for first, last in sorted(ranges):
        if out and first <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(last, out[-1][1]))
        else:
            out.append((first, last))
    return out


def wanted(tables, switches, extra=()):
    """extra: what programs asked for on D-Bus. It only adds: no program can switch a warning off by that. If the modem could
    not take the whole list, the extra ones are left out, never the warnings"""
    own = [(r.first, r.last) for t in tables for r in CHANNELS[t] if enabled(r.level, switches)]
    everything = merge(own + list(extra))
    return everything if len(everything) <= MAX_RANGES else merge(own)


# ---- How an alert is shown: values of Android's configuration ----

PATTERN_DE_HIGHEST = (0, 1000, 500, 1000, 500, 1000, 500, 2000, 500, 2000, 500, 2000, 500, 1000, 500, 1000, 500, 1000, 500)
PATTERN_DE = (0, 500, 500, 500, 500, 500, 500, 1000, 500, 1000, 500, 1000, 500, 500, 500, 500, 500, 500, 500)
PATTERN = (0, 2000, 500, 1000, 500, 1000, 500, 2000, 500, 1000, 500, 1000)
PATTERN_INFO = (0, 350, 250, 350)


class Style(NamedTuple):
    level: str
    title: dict             # language -> title
    override: bool          # sounds even if the phone is muted or in do not disturb
    seconds: int            # how long tone and vibration repeat, 0 = play them once
    vibration: tuple        # ms, pause and vibration in turn
    info: bool              # sound of an ordinary notification
    other_language: bool


TITLES = {
    "262": {"presidential": ("Emergency alarm", "Notfallalarm"), "extreme": ("Extreme threat", "Extreme Gefahr"),
            "severe": ("Severe threat", "Erhebliche Gefahr"), "public-safety": ("Threat information", "Gefahreninformation"),
            "test": ("Test alert", "Testwarnung"), "exercise": ("Test alarm", "\xdcbungsalarm"),
            "operator": ("EU-Reserved", "EU-Reserved"), "monthly-test": ("Cell Broadcast Test", "Cell Broadcast Test")},
    "": {"presidential": ("Emergency alert: highest level", "Warnung der h\xf6chsten Stufe"),
         "extreme": ("Emergency alert: extreme", "Warnmeldung: extrem"),
         "severe": ("Emergency alert: severe", "Warnmeldung: schwerwiegend"),
         "public-safety": ("Public safety message", "Nachricht zur \xf6ffentlichen Sicherheit"),
         "amber": ("Child abduction (Amber alert)", "Kindesentf\xfchrung (Amber Alert)"),
         "test": ("Test alert", "Testwarnung"), "exercise": ("Emergency alert (exercise)", "Warnmeldung (\xdcbung)"),
         "operator": ("Emergency alert (operator)", "Warnmeldung (Netzbetreiber)"),
         "monthly-test": ("Monthly test", "Monatlicher Test"), "etws": ("Emergency warning", "Notfallwarnung"),
         "etws-test": ("ETWS test message", "ETWS-Testnachricht")}}
# ETWS warning types; -1 = not an ETWS message
WARNINGS = {0: ("Earthquake warning", "Erdbebenwarnung"), 1: ("Tsunami warning", "Tsunamiwarnung"),
            2: ("Earthquake and tsunami warning", "Erdbeben- und Tsunamiwarnung"), 3: ("ETWS test message", "ETWS-Testnachricht"),
            4: ("Emergency warning", "Notfallwarnung")}


def style(table, channel, warning=-1):
    """-> Style or None if the table does not know the channel"""
    hit = find(channel, [country_table(table)])
    if not hit:
        return None
    t, r = hit
    en, de = WARNINGS.get(warning) or TITLES[t][r.level]
    german, highest = t == "262", r.level == "presidential"
    info = german and r.level == "public-safety"
    if german:
        pattern = {"presidential": PATTERN_DE_HIGHEST, "extreme": PATTERN_DE, "severe": PATTERN_DE, "test": PATTERN_DE,
                   "public-safety": PATTERN_INFO}.get(r.level, PATTERN)
    else:
        pattern = PATTERN
    override = highest or (not german and r.level == "extreme")
    return Style(r.level, {"en": en, "de": de}, override, 300 if german and highest else 0, pattern, info, r.other_language)


# ---- Requests ----

def config(ranges):
    """data of 0x0106: count, then from, to, coding schemes 0-255, selected, like Android's framework asks for it"""
    if len(ranges) > MAX_RANGES:
        raise ValueError("more than %d channel ranges" % MAX_RANGES)
    return bytes([len(ranges)]) + b"".join(struct.pack("<HHBBB", first, last, 0, 255, 1) for first, last in ranges)


def activation(on):
    """data of 0x0107: 0 = on, 1 = off"""
    return struct.pack("<I", 0 if on else 1)


def parse_config(d):
    """answer to 0x0105 -> selected ranges"""
    n = d[0] if d else 0
    if len(d) < 1 + 7 * n:
        raise ValueError("%d ranges in %d bytes" % (n, len(d)))
    out = []
    for i in range(n):
        first, last, _, _, selected = struct.unpack_from("<HHBBB", d, 1 + 7 * i)
        if selected:
            out.append((first, last))
    return out


def unpack_indication(b):
    """0x0110 -> message: length as signed 16 bit at 8, then the message"""
    n = struct.unpack_from("<h", b, 8)[0]
    if n <= 0 or len(b) < 10 + n:
        raise ValueError("length %d in %d bytes" % (n, len(b)))
    return bytes(b[10:10 + n])


# ---- Messages ----

LANGUAGES_0 = ("de", "en", "it", "fr", "es", "nl", "sv", "da", "pt", "fi", "nb", "el", "tr", "hu", "pl", "")
LANGUAGES_2 = ("cs", "he", "ar", "ru", "is")
GSM_SIZE = 88           # longest message in the format of 2G: header of 6 bytes and one page of 82
PAGE = 82
ETWS_PRIMARY_SIZE = 56


def coding(dcs):
    """data coding scheme (TS 23.038, 5) -> (7, 8 or 16 bit, language, language is in the text)"""
    group, low = dcs >> 4, dcs & 15
    if group == 0:
        return 7, LANGUAGES_0[low], False
    if group == 1:
        return 16 if low == 1 else 7, "", True
    if group == 2:
        return 16 if low in (1, 2, 3) else 7, LANGUAGES_2[low] if low < len(LANGUAGES_2) else "", False
    if group in (4, 5):
        return {1: 8, 2: 16}.get(dcs >> 2 & 3, 7), "", False
    if group in (6, 7, 9, 14):
        raise ValueError("coding scheme 0x%02x is not supported" % dcs)
    if group == 15:
        return 8 if dcs & 4 else 7, "", False
    return 7, "", False


def page_text(b, dcs):
    """-> (language, text)"""
    bits, language, inside = coding(dcs)
    if bits == 7:
        text = sms.gsm_text(sms.unpack_septets(b, len(b) * 8 // 7))
        if inside and len(text) > 2:
            language, text = text[:2], text[3:]         # two letters and a carriage return
    elif bits == 8:
        text = sms.gsm_text([x & 0x7F for x in b])
    else:
        if inside and len(b) >= 2:
            language, b = sms.gsm_text(sms.unpack_septets(b, 2)), b[2:]
        text = bytes(b[:len(b) & ~1]).decode("utf-16-be", "replace")
    language = language.lower() if language.isascii() and language.isalpha() else ""
    return language, text.rstrip("\r")


def is_etws(channel):
    return channel & 0xFFF8 == 0x1100


def decode(b):
    """-> dict(serial, channel, page, pages, language, text, warning, primary, area)"""
    if len(b) < 6:
        raise ValueError("%d bytes" % len(b))
    m = {"page": 1, "pages": 1, "language": "", "text": "", "warning": -1, "primary": False, "area": None}
    if len(b) <= GSM_SIZE:
        m["serial"], m["channel"], dcs, page = struct.unpack_from(">HHBB", b)
        if is_etws(m["channel"]) and len(b) <= ETWS_PRIMARY_SIZE:
            m.update(primary=True, warning=dcs >> 1)    # there is no coding scheme in this one: u16 warning type and flags
            return m
        if page >> 4 and page & 15 and page >> 4 <= page & 15:
            m["page"], m["pages"] = page >> 4, page & 15
        m["language"], m["text"] = page_text(b[6:], dcs)
    else:
        kind, m["channel"], m["serial"], dcs, pages = struct.unpack_from(">BHHBB", b)
        if kind != 1:
            raise ValueError("message type %d" % kind)
        end = 7 + (PAGE + 1) * pages
        if len(b) < end:
            raise ValueError("%d pages in %d bytes" % (pages, len(b)))
        for i in range(7, end, PAGE + 1):
            n = b[i + PAGE]
            if n > PAGE:
                raise ValueError("page of %d bytes" % n)
            m["language"], text = page_text(b[i:i + n], dcs)
            m["text"] += text
        if len(b) > end:
            try:
                m["area"] = warning_area(b[end:])
            except (ValueError, IndexError, struct.error):
                pass            # like Android: then the message counts as one without an area
    if is_etws(m["channel"]):
        m["warning"] = m["channel"] - 0x1100
    return m


def warning_area(b):
    """warning area coordinates (ATIS-0700041) -> dict(wait, shapes); shape = list of (lat, lon) or (lat, lon, km)"""
    size = struct.unpack_from("<H", b)[0]
    if len(b) < 2 + size:
        raise ValueError("area of %d bytes" % size)
    bits, at = int.from_bytes(b[2:2 + size], "big"), 0

    def read(n):
        nonlocal at
        at += n
        if at > size * 8:
            raise ValueError("area ends early")
        return bits >> (size * 8 - at) & ((1 << n) - 1)

    def point():
        lat, lon = read(22), read(22)
        return lat * 180 / (1 << 22) - 90, lon * 360 / (1 << 22) - 180
    out = {"wait": None, "shapes": []}
    while at < size * 8:
        start = at
        kind, n = read(4), read(10)
        read(2)
        if n < 2:
            raise ValueError("area element of %d bytes" % n)
        if kind == 1:
            out["wait"] = read(8)
        elif kind == 2:
            out["shapes"].append([point() for _ in range((n - 2) * 8 // 44)])
        elif kind == 3:
            out["shapes"].append(point() + (read(20) / 64,))
        else:
            raise ValueError("area element %d" % kind)
        at = start + n * 8
    return out


def place(serial, location):
    """what must be equal for the same message: cell, area or network, as the serial number says (geographical scope)"""
    network, area, cell = location
    return {1: (network,), 2: (network, area)}.get(serial >> 14, (network, area, cell))


class Pages:
    """pages of 2G messages; those of a cell or area that was left are dropped like on Android"""

    def __init__(self):
        self.open = {}

    def add(self, b, location, now):
        m = decode(b)
        m["place"] = place(m["serial"], location)
        for k in [k for k, x in self.open.items() if k[3] != place(k[0], location) or not 0 <= now - x["since"] < DAY]:
            del self.open[k]
        if m["pages"] == 1:
            return m
        k = (m["serial"], m["channel"], m["pages"], m["place"])
        x = self.open.setdefault(k, {"since": now, "pages": {}})
        x["pages"][m["page"]] = m
        if len(x["pages"]) < m["pages"]:
            return None
        del self.open[k]
        parts = [x["pages"][i] for i in sorted(x["pages"])]
        return dict(parts[-1], page=1, text="".join(p["text"] for p in parts))


def duplicate(m, earlier, now):
    """the network repeats a message for hours; a new content has another serial number (its lower 4 bits count the updates)"""
    return any(x["serial"] == m["serial"] and x["channel"] == m["channel"] and x["primary"] == m["primary"] and
               list(x["place"]) == list(m["place"]) and abs(now - x["time"]) < DAY for x in earlier)


# ---- Self test ----

def build_page(text, dcs, size=PAGE, language=""):
    """one page (tests only) -> (content, useful length)"""
    bits, _, inside = coding(dcs)
    if bits == 7:
        v = sms.gsm_values((language + "\r" if inside else "") + text)
        b = sms.pack_septets(v + [0x0D] * ((len(v) + 1) * 7 // 8 * 8 // 7 - len(v)))
    else:
        b = (sms.pack_septets(sms.gsm_values(language)) if inside else b"") + text.encode("utf-16-be")
    if len(b) > size:
        raise ValueError("too long for a page")
    return b.ljust(size, b"\0"), len(b)


def build_gsm(serial, channel, text, dcs=0, page=1, pages=1, language=""):
    b, n = build_page(text, dcs, language=language)
    return struct.pack(">HHBB", serial, channel, dcs, page << 4 | pages) + b[:n]


def build_umts(serial, channel, texts, dcs=0, language="", area=b""):
    p = [build_page(t, dcs, language=language) for t in texts]
    return struct.pack(">BHHBB", 1, channel, serial, dcs, len(p)) + b"".join(b + bytes([n]) for b, n in p) + area


def build_area(*elements):
    """elements: ("wait", s), ("polygon", points), ("circle", point, km)"""
    out = b""
    for kind, *v in elements:
        def bits(point):
            return round((point[0] + 90) * (1 << 22) / 180) << 22 | round((point[1] + 180) * (1 << 22) / 360)
        if kind == "wait":
            number, w, n = 1, v[0], 8
        elif kind == "polygon":
            number, w, n = 2, 0, 44 * len(v[0])
            for p in v[0]:
                w = w << 44 | bits(p)
        else:
            number, w, n = 3, bits(v[0]) << 20 | round(v[1] * 64), 64
        fill = -n % 8
        size = 2 + (n + fill) // 8
        out += (number << 12 | size << 2).to_bytes(2, "big") + (w << fill).to_bytes(size - 2, "big")
    return struct.pack("<H", len(out)) + out


def test():
    here = ("26201", 5, 77)
    # Requests, byte by byte as in libsitril
    assert config([(4370, 4370), (4396, 4397)]).hex() == "02" + "12111211" + "00ff01" + "2c112d11" + "00ff01"
    assert activation(True) == bytes(4) and activation(False) == b"\1\0\0\0"
    assert parse_config(config([(1, 2), (4370, 4399)])) == [(1, 2), (4370, 4399)] and parse_config(b"\0") == []
    assert parse_config(b"\1" + struct.pack("<HHBBB", 1, 2, 0, 255, 0)) == []
    for bad in (b"\2" + bytes(7), config([(1, 1)])[:-1]):
        try:
            parse_config(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    try:
        config([(i * 2, i * 2) for i in range(51)])
        raise AssertionError("51 ranges")
    except ValueError:
        pass
    # Channels: Germany exactly as in the guideline, nothing of the tests by default
    de = wanted(["262"], {})
    assert de == [(4370, 4370), (4372, 4372), (4378, 4378), (4383, 4383), (4385, 4385), (4391, 4391), (4396, 4397)], de
    assert (4396, 4399) in wanted(["262"], {"test": True})
    off = wanted(["262"], {k: False for k in list(SWITCHES) + ["presidential", "etws"]})
    assert off == [(4370, 4370), (4383, 4383)], off     # the highest level cannot be switched off
    assert wanted(["262"], {"extreme": "no"}) == de     # nonsense in the settings file switches nothing off
    assert countries("208", "262") == ["", "262"] and countries("262", "262") == ["262"] and countries("", "") == [""]
    abroad = wanted(countries("208", "262"), {})
    assert abroad == [(4352, 4354), (4356, 4356), (4370, 4379), (4383, 4392), (4396, 4397)], abroad
    assert wanted(["262"], {}, [(919, 919), (4371, 4371)])[:2] == [(919, 919), (4370, 4372)]
    assert find(4371, ["262"]) is None and find(4371, ["", "262"])[1].level == "extreme"
    for t, table in CHANNELS.items():
        numbers = [c for r in table for c in range(r.first, r.last + 1)]
        assert len(numbers) == len(set(numbers)) and all(style(t, c) for c in numbers), t
    for tables in [[t] for t in CHANNELS] + [list(CHANNELS)]:
        for w in itertools.product((False, True), repeat=len(SWITCHES)):
            assert len(wanted(tables, dict(zip(SWITCHES, w)))) + MAX_EXTRA <= MAX_RANGES, (tables, w)
    assert wanted(["262"], {}, [(2 * i, 2 * i) for i in range(60)]) == wanted(["262"], {})     # too many: only our own
    s = style("262", 4370)
    assert s.override and s.seconds == 300 and s.title == {"en": "Emergency alarm", "de": "Notfallalarm"} and not s.other_language
    assert style("262", 4383).other_language and not style("262", 4372).override and style("262", 4396).info
    assert style("208", 4372).override and style("262", 919) is None and style("", 4352, 1).title["de"] == "Tsunamiwarnung"
    assert not style("", 4352, 0).override
    assert all(len(p) % 2 == n for p, n in ((PATTERN_DE_HIGHEST, 1), (PATTERN_DE, 1), (PATTERN, 0), (PATTERN_INFO, 0)))
    # 2G, one page: header by hand
    m = decode(bytes.fromhex("5a31" "1112" "00" "11") + sms.pack_septets(sms.gsm_values("Probe") + [13, 13, 13, 13]))
    assert (m["serial"], m["channel"], m["language"], m["text"], m["pages"], m["warning"]) == (0x5A31, 4370, "de", "Probe", 1, -1), m
    # Language in the text, 7 bit and UCS-2
    assert [decode(build_gsm(1, 4383, "Leave", 0x10, language="en"))[k] for k in ("language", "text")] == ["en", "Leave"]
    t = "\u0412\u043d\u0438\u043c\u0430\u043d\u0438\u0435"
    assert [decode(build_gsm(1, 4383, t, 0x11, language="ru"))[k] for k in ("language", "text")] == ["ru", t]
    assert decode(build_gsm(1, 4383, "\u05d0", 0x21))["language"] == "he"
    for dcs, bits in ((0x0F, 7), (0x44, 8), (0x48, 16), (0x30, 7), (0xF4, 8), (0xF0, 7), (0x80, 7)):
        assert coding(dcs)[0] == bits, hex(dcs)
    # 4G: pages with their lengths, German special characters
    long = "Gro\xdfbrand in M\xfcnster. Fenster und T\xfcren schlie\xdfen! " * 5
    pieces = [long[i:i + 93] for i in range(0, len(long), 93)]
    b = build_umts(0x4010, 4372, pieces, 0)
    assert len(b) > GSM_SIZE and decode(b)["text"] == long.rstrip("\r") and decode(b)["channel"] == 4372
    b = build_umts(0x4010, 4391, ["\U0001f525" * 10, "Ende"], 0x11, language="en")
    assert decode(b)["text"] == "\U0001f525" * 10 + "Ende" and decode(b)["language"] == "en"
    for bad in (b[:-1], b"\2" + b[1:], b[:7 + PAGE] + b"\x53" + b[8 + PAGE:], b"", b"\1" * 5, build_gsm(1, 1, "a")[:4] + b"\x60\x11"):
        try:
            decode(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    # Warning area: decoded, and a damaged one does not cost the message
    ring = [(52.5, 13.25), (52.75, 13.5), (52.25, 13.75), (52.5, 13.25)]
    area = build_area(("wait", 30), ("polygon", ring), ("circle", (48.0, 11.5), 12.5))
    m = decode(build_umts(1, 4372, ["Text", "mit Gebiet"], area=area))
    assert m["text"] == "Textmit Gebiet" and m["area"]["wait"] == 30 and len(m["area"]["shapes"]) == 2, m
    assert all(abs(x - y) < 1e-4 for p, q in zip(m["area"]["shapes"][0], ring) for x, y in zip(p, q))
    assert m["area"]["shapes"][1][2] == 12.5
    for bad in (area[:-3], b"\xff", b"\2\0\x40\0", b"\2\0\x10\0"):
        m = decode(build_umts(1, 4372, ["Text", "ohne"], area=bad))
        assert m["text"] == "Textohne" and m["area"] is None, bad
    # ETWS: the first message has no text, only the kind of the danger; the second one is ordinary
    m = decode(struct.pack(">HHBB", 1, 4352, 1 << 1 | 1, 0x80) + bytes(50))
    assert m["primary"] and m["warning"] == 1 and m["text"] == "", m
    m = decode(build_umts(1, 4354, ["Text", "mehr"]))
    assert not m["primary"] and m["warning"] == 2
    # Pages in any order; those of another cell do not count
    p, now = Pages(), 1000.0
    a, b, c = (build_gsm(0xC010, 4370, t, 0, i, 3) for i, t in ((1, "eins "), (2, "zwei "), (3, "drei")))
    assert p.add(c, here, now) is None and p.add(a, here, now) is None and p.add(a, here, now) is None
    m = p.add(b, here, now)
    assert m["text"] == "eins zwei drei" and m["place"] == here and not p.open, m
    assert p.add(a, here, now) is None and p.add(b, ("26201", 5, 78), now) is None and len(p.open) == 1
    p = Pages()
    assert p.add(a, here, now) is None and p.add(b, here, now + DAY + 1) is None and p.add(c, here, now + DAY + 2) is None
    # Duplicates: by serial number, channel and the place the serial number names
    p, old = Pages(), []

    def new(serial, channel, location=here, later=0):
        m = dict(p.add(build_gsm(serial, channel, "Text"), location, now), time=now + later)
        if duplicate(m, old, now + later):
            return False
        old.append(m)
        return True
    assert new(0x4010, 4370) and not new(0x4010, 4370) and not new(0x4010, 4370, ("26201", 6, 99))     # whole network
    assert new(0x4011, 4370) and new(0x4010, 4372) and new(0x4010, 4370, ("20801", 5, 77))
    assert new(0x8010, 4370) and not new(0x8010, 4370, ("26201", 5, 99)) and new(0x8010, 4370, ("26201", 6, 99))    # area
    assert new(0xC010, 4370) and new(0xC010, 4370, ("26201", 5, 78)) and not new(0xC010, 4370)         # cell
    assert not new(0x4010, 4370, later=DAY - 1) and new(0x4010, 4370, later=DAY + 1)
    # Indication
    b = build_gsm(1, 4370, "Text")
    head = struct.pack("<BBHHH", 2, 0, INDICATION, 10 + len(b), 0)
    assert unpack_indication(head + struct.pack("<h", len(b)) + b) == b
    for bad in (head + struct.pack("<h", len(b) + 1) + b, head + struct.pack("<h", -1) + b, head + struct.pack("<h", 0)):
        try:
            unpack_indication(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    print("all good")


if __name__ == "__main__" and sys.argv[1:] == ["test"]:
    test()
