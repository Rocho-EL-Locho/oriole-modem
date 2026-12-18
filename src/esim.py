#!/usr/bin/env python3
"""eSIM management through the modem: esim.py <lpac command...>, e.g. "chip info", "profile list" (as root, modem ONLINE)

Bridge between lpac and the AT channel umts_router through a pseudo terminal: The modem rejects
lpac's preliminary queries (AT+CCHO=? ...) and answers AT+CCHO only with the channel number. lpac's
stdio interface does not work in 2.3.0 (json_request: return value inverted).
  esim.py fetch <provider>     look for the profile stored for this EID (SM-DS) and download it, but only if
                               <provider> appears in the name or provider of the profile and no
                               confirmation code is needed (needs ESIM_WRITE=yes, WLAN; radio off)

lpac reports "user declines" to the server on every error; that can let the profile expire for good.
The bridge therefore never passes CancelSession (BF41) on to the chip.
Identifiers (EID, ICCID) are made unrecognizable (except with ESIM_IDS=show). Commands that change
the chip (profile download/enable/disable/delete, chip purge ...) only with ESIM_WRITE=yes.
"""
import base64
import json
import os
import re
import select
import subprocess
import sys
import tempfile
import threading
import time
import tty

READ_ONLY = {("chip", "info"), ("profile", "list"), ("profile", "discovery"), ("notification", "list"), ("version",), ("driver", "list")}
arg = sys.argv[1:]
if not arg:
    sys.exit(__doc__)
if tuple(arg[:2]) not in READ_ONLY and tuple(arg[:1]) not in READ_ONLY and os.environ.get("ESIM_WRITE") != "yes":
    sys.exit("rejected: %s changes the eSIM chip (ESIM_WRITE=yes)" % " ".join(arg[:2]))
fd = os.open("/dev/umts_router", os.O_RDWR | os.O_NONBLOCK)
channel = None


def at(command, seconds=120):
    while select.select([fd], [], [], 0.02)[0]:
        os.read(fd, 4096)
    os.write(fd, command.encode() + b"\r")
    buf, end = b"", time.monotonic() + seconds
    while time.monotonic() < end:
        if select.select([fd], [], [], 0.5)[0]:
            buf += os.read(fd, 8192)
            if re.search(rb"\r\n(OK|ERROR|\+CM[ES] ERROR:[^\r]*)\r\n", buf):
                break
    ok = re.search(rb"\r\nOK\r\n", buf) is not None
    return ok, buf.decode("latin1")


def relay(command):
    """Command from lpac -> answer text, as lpac expects it"""
    global channel
    if command.endswith("=?"):
        return "OK"
    if command.startswith("AT+CGLA"):
        # Through AT+CSIM instead of AT+CGLA: CGLA truncates the answer to about 2000 characters (the
        # chip's identification is longer), CSIM does not. The channel is already in the first byte of the command.
        a = command.split('"')[1]
        if a[10:14].upper() == "BF41":
            print("CancelSession held back", file=sys.stderr)
            return "ERROR"
        ok, t = at('AT+CSIM=%d,"%s"' % (len(a), a))
        m = re.search(r'\+CSIM:\s*(\d+)\s*,\s*"?([0-9A-Fa-f]+)', t)
        if os.environ.get("ESIM_TRACE"):
            print("APDU", a[:10], len(a) // 2, "bytes ->", len(m[2]) // 2 if m else None, "bytes, status",
                  m[2][-4:] if m else t.split()[-1:], file=sys.stderr)
        if not ok or not m or len(m[2]) != int(m[1]):  # never pass on a truncated answer
            return "ERROR"
        return '+CGLA: %s,"%s"\r\nOK' % (m[1], m[2])
    ok, t = at(command)
    if os.environ.get("ESIM_TRACE"):
        print("AT", command.split("=")[0], "->", "OK" if ok else "ERROR", len(t), "characters", file=sys.stderr)
    if not ok:
        return "ERROR"
    if command.startswith("AT+CCHO"):  # the modem answers only with the number
        m = re.search(r"\r\n(?:\+CCHO:\s*)?(\d+)\r\n", t)
        if not m:
            return "ERROR"
        channel = int(m[1])
        return "+CCHO: %d\r\nOK" % channel
    if command.startswith("AT+CCHC"):
        channel = None
        return "OK"
    return "ERROR"


def mask(z):
    if os.environ.get("ESIM_IDS") == "show":
        return z
    return re.sub(r"(?<![0-9A-Za-z])\d{14,}F?(?![0-9A-Za-z])", "<id>", z)


def lpac(arg, line_fn, answer=False, **env):
    """Run lpac on a pseudo terminal; line_fn(dict|str, stdin) for every output line"""
    master, slave = os.openpty()
    tty.setraw(slave)
    p = subprocess.Popen(["lpac"] + arg, stdout=subprocess.PIPE, stdin=subprocess.PIPE if answer else None, text=True,
                         env=dict(os.environ, LPAC_APDU="at", LPAC_APDU_AT_DEVICE=os.ttyname(slave),
                                  LPAC_HTTP="curl", **env), stderr=env and TRACE or None)

    def serve():
        rest = b""
        while True:
            try:
                rest += os.read(master, 4096)
            except OSError:
                return
            while b"\r\n" in rest:
                z, rest = rest.split(b"\r\n", 1)
                os.write(master, relay(z.decode("latin1")).encode() + b"\r\n")

    threading.Thread(target=serve, daemon=True).start()
    try:
        for line in p.stdout:
            try:
                line_fn(json.loads(line), p.stdin)
            except ValueError:
                line_fn(line.rstrip(), p.stdin)
    finally:
        p.wait()
        if channel is not None:
            at("AT+CCHC=%d" % channel)
    return p.returncode


def show(j, _=None):
    print(mask(j if isinstance(j, str) else json.dumps(j, ensure_ascii=False, indent=1)), flush=True)


def http_answers():
    """JSON answers from lpac's HTTP log (secret, only in memory)"""
    TRACE.flush()
    with open(TRACE.name) as f:
        for z in f:
            m = re.match(r"\[DEBUG\] \[HTTP\] \[RX\] rcode: \d+, data: (.*)", z)
            if m:
                try:
                    yield json.loads(m[1])
                except ValueError:
                    pass


def fetch(provider):
    if lpac(["profile", "discovery"], lambda j, _: None, LIBEUICC_DEBUG_HTTP="1"):
        sys.exit("Search failed")
    ev = [e for j in http_answers() for e in j.get("eventEntries", [])]
    if len(ev) != 1:
        sys.exit("%d profiles stored, exactly one expected" % len(ev))
    print("stored on", ev[0]["rspServerAddress"], flush=True)
    state = {"go": False}

    def line(j, stdin):
        if not isinstance(j, dict):
            return
        n = j["payload"]
        if n.get("message") == "es8p_meatadata_parse":
            d = n["data"]
            state["name"] = "%s / %s" % (d.get("serviceProviderName"), d.get("profileName"))
            print("Profile:", mask(state["name"]), "class", d.get("profileClass"), flush=True)
        elif n.get("message") == "preview":
            s2 = [x["smdpSigned2"] for x in http_answers() if "smdpSigned2" in x]
            # smdpSigned2 = SEQUENCE { [0] transactionId, ccRequiredFlag BOOLEAN, ... }
            b = base64.b64decode(s2[-1]) if s2 else b""
            t = b.find(b"\x80", 2)
            flag = b[t + 2 + b[t + 1]:][:3] if t > 0 else b""
            print("Confirmation code needed:", {b"\1\1\0": "no", b"\1\1\xff": "yes"}.get(flag, "unclear"), flush=True)
            state["go"] = flag == b"\1\1\0" and provider.lower() in state.get("name", "").lower()
            print("-> download" if state["go"] else "-> do not download, the profile stays ready at the provider", flush=True)
            stdin.write("y\n" if state["go"] else "n\n")
            stdin.flush()
        else:
            show({"step": n.get("message"), "code": n.get("code"), "data": n.get("data")} if j["type"] == "lpa"
                 else n.get("message"))

    return lpac(["profile", "download", "-p", "-s", ev[0]["rspServerAddress"], "-m", ev[0]["eventId"]], line,
                answer=True, LIBEUICC_DEBUG_HTTP="1")


if not at("AT", 5)[0]:
    sys.exit("Modem does not answer")
if arg[0] == "fetch":
    if len(arg) != 2:
        sys.exit(__doc__)
    with tempfile.NamedTemporaryFile("w+", dir="/run", prefix="esim-") as TRACE:  # 0600, contains secrets
        sys.exit(fetch(arg[1]))
sys.exit(lpac(arg, show))
