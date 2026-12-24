# Changelog

## 1.3.0 (2026-12-24)

- Firewall: devices behind a connection shared by NetworkManager (WiFi hotspot, USB) reach the internet over mobile data. Until
  now `modem_guard` dropped all forwarded packets. Only sources in 10.42.0.0/16 on their own interface may go out, only replies
  come back, and the TCP segment size follows the mobile MTU like on Android. Devices in a WiFi the phone is connected to stay
  blocked. IPv6 of the devices stays blocked too: NetworkManager can only share a delegated prefix, and the network gives none.
  Tried with a second phone on the hotspot; new test with network namespaces (`tests/test_guard_rules.py`).

## 1.2.0 (2026-12-22)

- Warning messages (cell broadcast, DE-Alert). **No real warning was received yet**: on the phone the modem takes the channels and
  the display works with a made-up message, the decoder is only tested against a simulated modem. The service sets the channels like Android
  (SIT 0x0106 and 0x0107, read back with 0x0105) after the radio was switched on and when the country changes, decodes the
  messages (SIT 0x0110: 2G pages, 3G/4G format, GSM alphabet and UCS-2, ETWS, warning area), drops repetitions for 24 hours and
  offers them as `Modem.CellBroadcast` and `Cbm` of ModemManager. New setting `cell_broadcast` in `service.json`, new file `cbm.json`.
- `oriole-cell-alert` (user service, Plasma Mobile): notification, attention signal, vibration and screen on, by Android's rules for
  each level. New dependency `pulseaudio-utils`. `oriole-cell-alert demo` shows a test message on this phone.
- The service reports version 1.25.95 of the ModemManager interface instead of 1.24.0: `cellbroadcastd` calls 1.24 unsupported
  because that version cannot set channels; this service can.

## 1.1.0 (2026-12-20)

- After every data call the service sets the fast dormancy timers (SIT 0x0605), like Android's RIL does at the end of
  each data call setup (`PsSetupDataCallHandler::DoSetFastDormancy`). The four values depend on the carrier as in
  Android's table (Telekom 0, 6, 10, 6; every network without its own entry 10, 10, 10, 10); the carrier is
  recognised by MCC/MNC and, where Android needs more, by the SPN.

## 1.0.1 (2026-12-19)

- `modem-env prepare` replays the ext4 journal of the `persist` working copy (`e2fsck -E journal_only`) before it is
  mounted read only. If the template was taken while the real `persist` partition had not been unmounted cleanly, the
  copy carried `needs_recovery`, the read-only mount failed ("cannot mount /dev/loopN read-only") and the modem never
  started. Only the working copy is changed; the real partition stays untouched.

## 1.0.0 (2026-12-18)

First release as a separate repository. The telephony services moved out of the package `modem-google-oriole` (package release r12)
and were translated to English: code comments, log messages, file, service, function, D-Bus and command line names. Behaviour is
unchanged; the only logic additions are the fallbacks to the old state file names listed below. The ModemManager-compatible D-Bus
interface (`org.freedesktop.ModemManager1`) is unchanged.

Renamed:

| Old | New |
|---|---|
| `/usr/lib/oriole/modem/` | `/usr/lib/oriole-modem/` |
| `/usr/lib/oriole/modem/root` (private Android root) | `/usr/lib/oriole-modem/android` |
| `/usr/lib/oriole/modem/props.vorgabe` (private) | `/usr/lib/oriole-modem/props.default` |
| `modem-umgebung` (`kopieren`, `vorbereiten`, `start`, `innen`, `cdt`) | `modem-env` (`copy`, `prepare`, `start`, `inside`, `cdt`); environment variable `MIT` -> `ALONGSIDE` |
| `gespraech.py` (`dienst`, `probe hoerer\|lautsprecher`), `oriole-gespraech.service` | `call_audio.py` (`service`, `probe earpiece\|speaker`), `oriole-call-audio.service` |
| `oriole-ohr`, `oriole-ohr.service` (user service) | `oriole-ear`, `oriole-ear.service` |
| `org.oriole.Gespraech.conf` | `org.oriole.Call.conf` |
| D-Bus `org.oriole.Gespraech` (`/org/oriole/Gespraech`) | `org.oriole.Call` (`/org/oriole/Call`) |
| methods `Lautsprecher`, `Stumm`, `Stand`, `Ausgang` | `Speaker`, `Mute`, `State`, `Output` |
| signals `Ausgang`, `Geaendert` (args `gespraech`, `lautsprecher`, `stumm`), `Lautstaerke`, `KlingelnStumm` | `Output`, `Changed` (args `call`, `speaker`, `mute`), `Volume`, `RingingSilenced` |
| D-Bus `org.oriole.Headset`: methods `Ton`, `Lautstaerke`, `Stand`; signals `Verbunden`, `TonWeg`, `TonGewuenscht`, `Lautstaerke`; error `KeinTon`; object `/org/oriole/Headset/Profil` | methods `Audio`, `Volume`, `State`; signals `Connected`, `AudioLost`, `AudioRequested`, `Volume`; error `NoAudio`; object `/org/oriole/Headset/Profile` |
| routes `hoerer`, `lautsprecher` | `earpiece`, `speaker` |
| `sit.py frage ...` with `funk`, `funkstand`, `sprache`, `daten`, `daten-erlauben`, `sms-senden`, `netzarten`, `verbinden`, `trennen`, `roh`; `sit.py sms-liste` | `sit.py ask ...` with `radio`, `radio-state`, `voice`, `data`, `data-allow`, `sms-send`, `network-modes`, `connect`, `disconnect`, `raw`; `sit.py sms-list` |
| `cpctl.py stand`, `cpctl.py aus` | `cpctl.py state`, `cpctl.py off` |
| `esim.py abholen`; `ESIM_SCHREIBEN=ja`, `ESIM_KENNUNGEN=zeigen`, `ESIM_SPUR` | `esim.py fetch`; `ESIM_WRITE=yes`, `ESIM_IDS=show`, `ESIM_TRACE` |
| `oriole-modem` environment: `MODEM_KANAL`, `MODEM_STAND`, `MODEM_MERKER`, `MODEM_SIMMERKER`, `MODEM_TESTBUS`, `MODEM_SPUR` | `MODEM_CHANNEL`, `MODEM_STATE`, `MODEM_SERVICE_FILE`, `MODEM_SIM_FILE`, `MODEM_TEST_BUS`, `MODEM_TRACE` (`MODEM_AT`, `MODEM_OEM`, `MODEM_DISPLAY`, `MODEM_SMS`, `MODEM_XML`, `MODEM_APPS` unchanged) |
| nft table `inet modem_schutz` | `inet modem_guard` (an old table of that name stays loaded until the next boot and keeps dropping) |
| `/run/oriole-gespraech/vorher.json` (mixer state before the call) | `/run/oriole-call-audio/before.json` |
| PulseAudio sink `alsa_output.platform-sound-aoc.lautsprecher` (renamed in oriole-audio) | `alsa_output.platform-sound-aoc.speaker` (no reference remains here) |
| `tools/modem/umgebung-bauen.sh`, `bau.sh`, `paket-toybox.txt`, `export-modem.sh` | `tools/build-env.sh`, `tools/build-libprop.sh`, `tools/toybox-applets.txt`, `tools/assemble-android-root.sh` |

State files (user data) renamed; the new name is read first, the old one only if it is the only one that exists, the new name is
the only one written, and the old files are never moved or removed:

| Old | New | Old keys read as aliases |
|---|---|---|
| `/var/lib/modem/dienst.json` | `/var/lib/modem/service.json` | `an` -> `enabled`, `arten` -> `modes` (`apn`, `ims` unchanged) |
| `/var/lib/modem/sms/archiv/` | `/var/lib/modem/sms/archive/` | - (old archive is read by nobody; its 30 day expiry still applies) |
| `/var/lib/modem/vorlage/` (templates of the partitions) | `/var/lib/modem/template/` | image by image: `template/` first, then `vorlage/` (read only) |
| `/var/lib/oriole-gespraech/stufen.json` | `/var/lib/oriole-call-audio/levels.json` | `hoerer` -> `earpiece`, `lautsprecher` -> `speaker` |
| `/run/oriole-modem/sim.json` (recreated at every modem start) | same name | key `netz` -> `network` |

Messages that scripts might parse changed with the translation (for example `Modem ist da` -> `Modem is up`, `verbunden:` ->
`connected:`, `Ton an` -> `Audio on`); the Bluetooth service name of the hands-free profile is now `Phone`.

Tests (`make check`) were ported from the main project; the headset tests were adapted to the current `voice_tuning` interface of
`oriole-audio`, and the modem test supplements the interface XML of older ModemManager versions.

Fixed:

- `call_audio.py`: the volume keys during a call failed with a `NameError` (`GLibUnix` was only imported
  locally in `service()`), so the key handler never started. Found while translating; the keys were not tested in a
  real call before.
