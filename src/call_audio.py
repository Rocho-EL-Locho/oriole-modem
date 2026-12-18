#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Call audio: switch the routes in the AoC and keep the voice channels open (Pixel 6, as root).

  call_audio.py service                                 follow calls from ModemManager (oriole-call-audio.service)
  call_audio.py probe [earpiece|speaker] SECONDS        switch on by hand

The audio does not run through Linux: modem <-> AoC <-> amplifiers and microphones. The route is open only while the channels
EP5 (playback, device 4) and EP4 (capture, device 11) are prepared and started; no data flows there. On Android the audio HAL does
that, here this file (model: aoc-voiced by TheNoswad, GPL-3.0-or-later). Switch positions from Android's
mixer_paths.xml: voice-callP/C, voice-handset(-mic), voice-speaker(-mic). The voice module in the AoC (processing, volume) is loaded by
"Audio DSP Mode = Telephony"; tuning and volume step are sent by voice_tuning.py from oriole-audio.

Volume keys: intercepted during a call, seven steps like on Android, remembered per output. The music volume stays as it is.

Bluetooth: If a headset is connected (oriole-headset), the audio moves there as soon as its voice connection is up, otherwise it stays
on the phone. Modem <-> AoC <-> Bluetooth chip, again without Linux. The headset then controls the volume, the voice module is set to the
highest step (AudioPolicyManager). Switching sequence from audio_bt_aoc.so (refine_setting, apply_setting, update_bt_mode), REA 2026-12-17.
"""
import ctypes
import json
import os
import signal
import subprocess
import sys
import time

sys.path.append("/usr/lib/oriole-audio")
try:
    import voice_tuning as voice
except ImportError:     # without oriole-audio: calls as before, unprocessed and without volume steps
    voice = None

CARD = "0"
PLAYBACK, CAPTURE = 4, 11
# during the call, independent of the output
CALL_SETTINGS = {"Audio DSP Mode": "Telephony", "AoC Modem Downlink ASRC Mode": "ASP_ON", "Voice Call Mic Source": "Builtin_MIC",
                 "MIC DC Blocker": "1", "BUILDIN MIC ID CAPTURE LIST": "0,1,2,-1", "MIC HW Gain At High Power Mode (cB)": "130",
                 "Incall Sink Mute": "0", "Incall Mic Mute": "0", "Voice Call Mic Mute": "0", "Voice Call Audio Enable": "1",
                 "TDM_0_RX Mixer EP5": "1", "EP4 TX Mixer INTERNAL_MIC_TX": "1"}
# Earpiece like voice-handset: up on ASP (bypassing the speaker DSP) with gain 6 instead of 17, down muted. The gain
# comes first so that it is never loud at the ear. Speaker like voice-speaker: down only; speech is mono in slot 0.
# The current limit of the boost converter (from kernel r316) is 3.5 A during a call on Android; unknown controls are skipped by mixer().
ROUTES = {"earpiece": {"L Analog PCM Volume": "6", "L PCM Source": "ASP", "L DSP RX1 Source": "ASPRX1", "L DSP RX2 Source": "ASPRX1",
                       "R DSP RX1 Source": "Zero", "R DSP RX2 Source": "Zero", "L Boost Peak Current Limit": "3.50A"},
          "speaker": {"L DSP RX1 Source": "Zero", "L DSP RX2 Source": "Zero", "L PCM Source": "DSP",
                      "R DSP RX1 Source": "ASPRX1", "R DSP RX2 Source": "ASPRX2", "R Boost Peak Current Limit": "3.50A"}}
# Connection of the voice channels: to the phone or to the Bluetooth chip (mixer_paths.xml: voice-callP bt, voice-callC bt-mic, bt-mic)
ON_PHONE = {"BT_RX Mixer EP5": "0", "EP4 TX Mixer BT_TX": "0", "BT Mode": "Unconfigured", "TDM_0_RX Mixer EP5": "1",
            "EP4 TX Mixer INTERNAL_MIC_TX": "1", "Voice Call Mic Source": "Builtin_MIC", "Audio Capture Mic Source": "Builtin_MIC"}
ON_HEADSET = {"TDM_0_RX Mixer EP5": "0", "EP4 TX Mixer INTERNAL_MIC_TX": "0", "BT_RX Format": "S16_LE", "BT_TX Format": "S16_LE",
              "BT_RX Chan": "One", "BT_TX Chan": "One", "Voice Call Mic Source": "BT_MIC", "Audio Capture Mic Source": "BT_MIC",
              "BT_RX Mixer EP5": "1", "EP4 TX Mixer BT_TX": "1"}
LINK_TYPE = {8000: ("SR_8K", "SCO"), 16000: ("SR_16K", "ESCO"), 32000: ("SR_32K", "ESCO_SWB")}
BEFORE_FILE = "/run/oriole-call-audio/before.json"     # mixer state before the call, in case the service ends in the middle
LEVELS_FILE = "/var/lib/oriole-call-audio/levels.json"
# Name up to the move to the separate repository (modem-google-oriole r12): read if it is the only one, never written or removed.
LEGACY_LEVELS_FILE = "/var/lib/oriole-gespraech/stufen.json"
LEGACY_ROUTES = {"hoerer": "earpiece", "lautsprecher": "speaker"}   # old keys count as aliases
DEFAULT_LEVEL = 4        # 0...6; Android: 5 of 7 (AudioService: three quarters of ro.config.vc_call_vol_steps)
VOLUME_DOWN, VOLUME_UP, POWER_KEY = 114, 115, 116
HOLD_DELAY, HOLD_REPEAT = 400, 150       # ms, a held key repeats
AFTER_SETUP = 160        # ms between voice connection and switching (adev_set_parameters, BT_SCO=on)
MM = "org.freedesktop.ModemManager1"
HEADSET, HEADSET_PATH = "org.oriole.Headset", "/org/oriole/Headset"
NAME, PATH = "org.oriole.Call", "/org/oriole/Call"
XML = """<node><interface name="org.oriole.Call">
  <method name="Speaker"><arg type="b" direction="in"/></method>
  <method name="Mute"><arg type="b" direction="in"/></method>
  <method name="State"><arg type="b" direction="out"/><arg type="b" direction="out"/><arg type="b" direction="out"/></method>
  <method name="Output"><arg type="s" direction="out"/></method>
  <signal name="Output"><arg type="s" name="route"/></signal>
  <signal name="Changed"><arg type="b" name="call"/><arg type="b" name="speaker"/><arg type="b" name="mute"/></signal>
  <signal name="Volume"><arg type="u" name="level"/><arg type="u" name="max"/></signal>
  <signal name="RingingSilenced"/>
</interface></node>"""
A = None


def mixer(name, value=None):
    """set or read; -> value before (enumerations as a number)"""
    r = subprocess.run(["amixer", "-c", CARD, "cget", "name=" + name], capture_output=True, text=True)
    old = next((z.split("values=")[1] for z in r.stdout.splitlines() if ": values=" in z), None)
    if value is not None and old is not None:
        w = subprocess.run(["amixer", "-q", "-c", CARD, "cset", "name=" + name, str(value)], capture_output=True, text=True)
        if w.returncode:
            print("Mixer %s = %s: %s" % (name, value, w.stderr.strip()[:80]), flush=True)
    return old


def alsa():
    global A
    if not A:
        A = ctypes.CDLL("libasound.so.2")
        A.snd_strerror.restype = ctypes.c_char_p
        for f in ("boundary",):
            getattr(A, "snd_pcm_sw_params_get_" + f).argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        A.snd_pcm_sw_params_set_stop_threshold.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
    return A


class PcmChannel:
    """hostless PCM: open, prepare, start, nothing else"""

    def __init__(self, device, capture):
        a, self.p = alsa(), ctypes.c_void_p()
        self.ok(a.snd_pcm_open(ctypes.byref(self.p), b"hw:%s,%d" % (CARD.encode(), device), int(capture), 0), "open")
        try:
            # S16_LE, interleaved, 48 kHz, 80 ms
            self.ok(a.snd_pcm_set_params(self.p, 2, 3, 1 if capture else 2, 48000, 0, 80000), "set parameters")
            sw = ctypes.c_void_p()
            a.snd_pcm_sw_params_malloc(ctypes.byref(sw))
            a.snd_pcm_sw_params_current(self.p, sw)
            g = ctypes.c_ulong()
            a.snd_pcm_sw_params_get_boundary(sw, ctypes.byref(g))
            a.snd_pcm_sw_params_set_stop_threshold(self.p, sw, g)   # never stop because of missing data
            self.ok(a.snd_pcm_sw_params(self.p, sw), "threshold")
            a.snd_pcm_sw_params_free(sw)
            self.ok(a.snd_pcm_prepare(self.p), "prepare")
            self.ok(a.snd_pcm_start(self.p), "start")
        except OSError:
            self.close()
            raise

    def ok(self, e, what):
        if e < 0:
            raise OSError(-e, "%s: %s" % (what, A.snd_strerror(e).decode()))

    def close(self):
        if self.p:
            A.snd_pcm_drop(self.p)
            A.snd_pcm_close(self.p)
            self.p = None


class CallAudio:
    def __init__(self):
        self.before, self.channels, self.route = {}, [], "earpiece"
        self.link = None            # on the headset: (sample rate, noise suppression at the phone)
        self.rate, self.module = 16000, voice and voice.VoiceModule()
        self.levels = {"earpiece": DEFAULT_LEVEL, "speaker": DEFAULT_LEVEL}
        for path in (LEVELS_FILE, LEGACY_LEVELS_FILE):
            if os.path.exists(path):
                try:
                    with open(path) as f:
                        stored = {LEGACY_ROUTES.get(k, k): w for k, w in json.load(f).items()}
                    self.levels.update({k: int(w) for k, w in stored.items() if k in self.levels and 0 <= int(w) <= 6})
                except (OSError, ValueError, AttributeError):
                    pass
                break

    def apply(self, values):
        for n, w in values.items():
            old = mixer(n, w)
            self.before.setdefault(n, old)
        if os.path.isdir(os.path.dirname(BEFORE_FILE)):
            with open(BEFORE_FILE, "w") as f:
                json.dump(self.before, f)

    def start(self, route="earpiece"):
        if self.channels:
            self.switch(route)
            return
        self.apply(CALL_SETTINGS)
        self.route, self.link = route, None
        self.apply(ROUTES[route])
        try:
            self.open_channels()
        except OSError:
            self.stop()
            raise
        self.tune()

    def open_channels(self):
        for k in self.channels:
            k.close()
        self.channels = []
        self.channels.append(PcmChannel(PLAYBACK, False))
        self.channels.append(PcmChannel(CAPTURE, True))

    def switch(self, route, link=None):
        """route: earpiece, speaker or bluetooth, then with link = (sample rate, noise suppression at the phone)"""
        new = (route == "bluetooth" or self.route == "bluetooth") and (route, link) != (self.route, self.link) or not self.channels
        if new:             # other far end in the AoC: close the channels, replug, open again
            for k in self.channels:
                k.close()
            self.channels = []
            if route == "bluetooth":
                rate, kind = LINK_TYPE[link[0]]
                self.apply({"BT_RX Sample Rate": rate, "BT_TX Sample Rate": rate, "BT Mode": kind, **ON_HEADSET})
            else:
                self.apply(ON_PHONE)
        self.apply(ROUTES.get(route, {}))
        self.route, self.link = route, link
        if new:
            self.open_channels()
        self.tune()

    def device(self):
        if self.route == "bluetooth":
            return voice.BLUETOOTH_NREC if self.link[1] else voice.BLUETOOTH
        return voice.SPEAKER if self.route == "speaker" else voice.EARPIECE

    def tune(self):
        """Android's voice tuning for output and bandwidth; the audio stays off meanwhile"""
        if not self.module or not self.channels:
            return
        mixer("Incall Sink Mute", 1)
        try:
            for attempt in range(10):       # the voice module needs a moment after "Telephony"
                try:
                    level = self.levels.get(self.route, 6)        # Bluetooth: full, the headset controls
                    self.module.configure(self.device(), self.rate, level)
                    print("Voice tuning %s, %d Hz, step %d" % (self.route, self.rate, level + 1), flush=True)
                    break
                except OSError as e:
                    if attempt == 9:
                        print("Voice tuning:", e, flush=True)
                    time.sleep(0.05)
        finally:
            mixer("Incall Sink Mute", 0)

    def bandwidth(self, rate):
        if rate != self.rate and rate in (8000, 16000, 32000, 48000):
            self.rate = rate
            self.tune()

    def step(self, by):
        """one step louder or quieter; -> step 0...6"""
        n = min(max(self.levels[self.route] + by, 0), 6)
        if n != self.levels[self.route] and self.module:
            try:
                self.module.set_level(n)
            except OSError as e:
                print("Volume:", e, flush=True)
                return self.levels[self.route]
            self.levels[self.route] = n
        return n

    def save_levels(self):
        try:
            with open(LEVELS_FILE + ".new", "w") as f:
                json.dump(self.levels, f)
            os.replace(LEVELS_FILE + ".new", LEVELS_FILE)
        except OSError:
            pass

    def mute(self, yes):
        mixer("Voice Call Mic Mute", int(yes))

    def stop(self):
        for k in self.channels:
            k.close()
        self.channels = []
        for n, w in reversed(list(self.before.items())):
            if w is not None:
                mixer(n, w)
        self.before, self.route, self.link = {}, "earpiece", None
        if os.path.exists(BEFORE_FILE):
            os.unlink(BEFORE_FILE)


class Keys:
    """Intercept the volume keys during a call. The power key sits on the same device; it is passed on unchanged through uinput."""

    def __init__(self, pressed, power=None):
        self.power = power      # additionally called when the power key is pressed
        from evdev import InputDevice, UInput, ecodes, list_devices
        self.pressed, self.devices, self.timer = pressed, [], None
        self.stand_in = UInput({ecodes.EV_KEY: [POWER_KEY]}, name="oriole-call-audio power key")
        for p in list_devices():
            d = InputDevice(p)
            keys = d.capabilities().get(ecodes.EV_KEY, [])
            # only built-in keys, no Bluetooth keyboard: that one would have more than these three
            if VOLUME_UP in keys and VOLUME_DOWN in keys and set(keys) <= {VOLUME_DOWN, VOLUME_UP, POWER_KEY} and not d.active_keys():
                d.grab()
                self.devices.append((d, GLibUnix.fd_add_full(0, d.fd, GLib.IOCondition.IN | GLib.IOCondition.HUP, self.read, d)))
            else:
                d.close()

    def read(self, _fd, condition, d):
        if condition & GLib.IOCondition.HUP:
            return GLib.SOURCE_REMOVE
        for e in d.read():
            if e.type != 1:
                continue
            if e.code == POWER_KEY:
                self.stand_in.write(1, e.code, e.value)
                self.stand_in.syn()
                if e.value == 1 and self.power:
                    self.power()
            elif e.value != 2:
                self.hold(None)
                if e.value:
                    by = 1 if e.code == VOLUME_UP else -1
                    self.pressed(by)
                    self.hold(by, HOLD_DELAY)
        return GLib.SOURCE_CONTINUE

    def hold(self, by, ms=HOLD_REPEAT):
        if self.timer:
            GLib.source_remove(self.timer)
        self.timer = GLib.timeout_add(ms, self.repeat, by) if by else None

    def repeat(self, by):
        self.timer = None
        self.pressed(by)
        self.hold(by)
        return GLib.SOURCE_REMOVE

    def close(self):
        self.hold(None)
        for d, source in self.devices:
            GLib.source_remove(source)
            d.close()           # also releases the grab
        self.devices = []
        self.stand_in.close()


class Service:
    """follows the calls; audio from dialing or accepting, awake from ringing"""

    def __init__(self, v):
        self.v, self.audio, self.calls = v, CallAudio(), {}
        self.speaker = self.muted = self.active = False
        self.lock = self.keys = self.grabbed = None
        # headset connected; taken to the phone by the user; pending request, wait time and standing audio (sample rate, NREC)
        self.headset = self.on_phone = False
        self.link = self.request = self.link_timer = None
        if os.path.exists(BEFORE_FILE):      # ended in the middle last time
            with open(BEFORE_FILE) as f:
                self.audio.before = json.load(f)
            self.audio.stop()
        self.v.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], self.handle_call, None, None)
        v.signal_subscribe(MM, MM + ".Call", "StateChanged", None, None, 0, lambda c, s, p, i, n, a: self.call_state(p, a.unpack()[1]))
        v.signal_subscribe(MM, "org.freedesktop.DBus.Properties", "PropertiesChanged", None, MM + ".Call", 0,
                           lambda c, s, p, i, n, a: self.audio_format(a.unpack()[1].get("AudioFormat")))
        v.signal_subscribe(MM, MM + ".Modem.Voice", "CallDeleted", None, None, 0, lambda c, s, p, i, n, a: self.call_state(a.unpack()[0], 7))
        Gio.bus_watch_name_on_connection(v, MM, 0, lambda *_: self.look_for_calls(), lambda *_: self.gone())
        v.signal_subscribe(HEADSET, HEADSET, None, HEADSET_PATH, None, 0, lambda c, s, p, i, n, a: self.headset_signal(n, *a.unpack()))
        Gio.bus_watch_name_on_connection(v, HEADSET, 0, lambda *_: self.call_headset("State", None, lambda w: w and self.headset_signal(
            "Connected", *w)), lambda *_: self.headset_signal("Connected", False, ""))

    def look_for_calls(self):
        def got(q, res):
            try:
                everything = q.call_finish(res).unpack()[0]
            except GLib.Error:
                return
            for o in everything.values():
                for p in o.get(MM + ".Modem.Voice", {}).get("Calls", []):
                    self.v.call(MM, p, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (MM + ".Call", "State")),
                                None, 0, -1, None, lambda q, e, p=p: self.got_state(q, e, p))
        self.v.call(MM, "/org/freedesktop/ModemManager1", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects", None, None,
                    0, -1, None, got)

    def got_state(self, q, res, p):
        try:
            self.call_state(p, q.call_finish(res).unpack()[0])
        except GLib.Error:
            pass

    def audio_format(self, f):
        """Bandwidth of the call, reported by the modem"""
        if f and f.get("rate"):
            self.audio.bandwidth(f["rate"])

    # --- Headset
    def call_headset(self, method, args=None, done=None):
        def got(q, res):
            try:
                w = q.call_finish(res).unpack()
            except GLib.Error as e:
                print("Headset, %s: %s" % (method, e.message), flush=True)
                w = None
            if done:
                done(w)
        self.v.call(HEADSET, HEADSET_PATH, HEADSET, method, args, None, Gio.DBusCallFlags.NO_AUTO_START, 20000, None, got)

    def headset_signal(self, what, *values):
        if what == "Connected":
            self.headset, self.on_phone = values[0], False
            self.headset_audio() if self.headset else self.link_lost()
        elif what == "AudioLost":               # set to "phone" on the headset
            self.on_phone = True
            self.link_lost()
        elif what == "AudioRequested":        # taken back on the headset
            self.on_phone = self.speaker = False
            self.headset_audio()
        elif what == "Volume" and self.link:
            self.v.emit_signal(None, PATH, NAME, "Volume", GLib.Variant("(uu)", values))

    def headset_audio(self):
        """Fetch the audio to the headset if there is one and the user has not chosen otherwise"""
        if not (self.active and self.headset) or self.speaker or self.on_phone or self.link or self.request or self.link_timer:
            return
        self.request = nr = object()

        def got(w):
            if self.request is not nr:      # cancelled in the meantime
                return
            self.request = None
            if w:
                self.link_timer = GLib.timeout_add(AFTER_SETUP, self.link_up, w)
        self.call_headset("Audio", GLib.Variant("(b)", (True,)), got)

    def link_up(self, w):
        self.link_timer, self.link = None, w
        self.update_route()
        return GLib.SOURCE_REMOVE

    def link_clear(self):
        if self.link_timer:
            GLib.source_remove(self.link_timer)
        self.link = self.request = self.link_timer = None

    def link_off(self):
        if self.link or self.request or self.link_timer:
            self.call_headset("Audio", GLib.Variant("(b)", (False,)))
        self.link_clear()

    def link_lost(self):
        """The connection is already gone"""
        state = self.link
        self.link_clear()
        if state and self.active:
            self.update_route()

    def update_route(self):
        """Set the output according to wish and situation"""
        try:
            self.audio.switch("speaker" if self.speaker else "bluetooth" if self.link else "earpiece", None if self.speaker else self.link)
        except OSError as e:
            print("Output:", e, flush=True)
            if self.link:                   # back to the phone
                self.on_phone = True
                self.link_off()
                return self.update_route()
        self.announce()

    def announce(self):
        self.v.emit_signal(None, PATH, NAME, "Output", GLib.Variant("(s)", (self.audio.route if self.active else "",)))
        self.v.emit_signal(None, PATH, NAME, "Changed", GLib.Variant("(bbb)", (self.active, self.speaker, self.muted)))

    def key(self, by):
        if self.audio.route == "bluetooth":
            self.call_headset("Volume", GLib.Variant("(i)", (by,)))
            return
        n = self.audio.step(by)
        self.v.emit_signal(None, PATH, NAME, "Volume", GLib.Variant("(uu)", (n + 1, 7)))

    def silence_ringing(self, *_):
        """like Android's PhoneWindowManager: any key silences the ringing, the power key also acts as usual"""
        self.v.emit_signal(None, PATH, NAME, "RingingSilenced", None)

    def grab(self, what):
        """None, "ringing" or "call" """
        if what == self.grabbed:
            return
        if self.keys:
            self.keys.close()
            self.keys = None
            if self.grabbed == "call":
                self.audio.save_levels()
        self.grabbed = what
        if what == "ringing" or (what and self.audio.module):
            try:
                self.keys = Keys(self.key) if what == "call" else Keys(self.silence_ringing, self.silence_ringing)
            except (ImportError, OSError) as e:
                print("Volume keys:", e, flush=True)

    def gone(self):
        self.calls.clear()
        self.update()

    def call_state(self, p, z):
        if z in (0, 7):
            self.calls.pop(p, None)
        else:
            self.calls[p] = z
        self.update()

    def keep_awake(self, on):
        """Prevent sleep while it rings or a call is in progress"""
        if not on and self.lock is not None:
            os.close(self.lock)
            self.lock = None
        elif on and self.lock is None:
            try:
                _, fds = self.v.call_with_unix_fd_list_sync(
                    "org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.login1.Manager", "Inhibit",
                    GLib.Variant("(ssss)", ("sleep", "Phone", "Call", "block")), None, 0, 2000, None, None)
                self.lock = fds.get(0)
            except GLib.Error as e:
                print("Sleep lock:", e.message, flush=True)

    def update(self):
        self.keep_awake(bool(self.calls))
        audio = any(z in (1, 2, 4, 5) for z in self.calls.values())
        if audio and not self.active:
            try:
                self.audio.start("speaker" if self.speaker else "earpiece")
                self.audio.mute(self.muted)
                self.active = True
                print("Audio on", flush=True)
                self.headset_audio()
            except OSError as e:
                print("Audio does not work:", e, flush=True)
        elif self.active and not audio:
            self.grab(None)
            self.audio.stop()
            self.link_off()
            self.audio.rate = 16000
            self.active = False
            print("Audio off", flush=True)
        self.grab("call" if self.active else "ringing" if 3 in self.calls.values() else None)
        if not self.calls:
            self.speaker = self.muted = self.on_phone = False      # the next call starts at the earpiece or headset with an open microphone
        self.announce()

    def handle_call(self, v, sender, path, iface, method, args, invocation):
        if method == "Speaker":
            self.speaker, self.on_phone = args.unpack()[0], False
            if self.active:
                self.update_route()
                self.link_off() if self.speaker else self.headset_audio()
        elif method == "Mute":
            self.muted = args.unpack()[0]
            if self.active:
                self.audio.mute(self.muted)
        if method == "State":
            invocation.return_value(GLib.Variant("(bbb)", (self.active, self.speaker, self.muted)))
        elif method == "Output":
            invocation.return_value(GLib.Variant("(s)", (self.audio.route if self.active else "",)))
        else:
            invocation.return_value(None)
            self.announce()


def service():
    global Gio, GLib, GLibUnix
    from gi.repository import Gio, GLib, GLibUnix
    v = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    loop = GLib.MainLoop()
    d = Service(v)
    Gio.bus_own_name_on_connection(v, NAME, 0, None, lambda *_: loop.quit())
    for s in (signal.SIGTERM, signal.SIGINT):
        GLibUnix.signal_add(GLib.PRIORITY_HIGH, s, loop.quit)
    loop.run()
    d.gone()


if __name__ == "__main__":
    if sys.argv[1:] == ["service"]:
        sys.exit(service())
    if len(sys.argv) < 3 or sys.argv[1] != "probe":
        sys.exit(__doc__)
    g = CallAudio()
    try:
        g.start(sys.argv[2] if len(sys.argv) > 3 else "earpiece")
        print("Voice channels open", flush=True)
        time.sleep(float(sys.argv[-1]))
    finally:
        g.stop()
