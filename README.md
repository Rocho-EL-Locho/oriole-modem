# oriole-modem

Telephony services for the Google Pixel 6 (`google-oriole`) running Nura (formerly postmarketOS): modem start, mobile data,
SMS, warning messages (cell broadcast), calls, eSIM, calls over a Bluetooth headset and screen off at the ear.

Part of the unofficial [Pixel 6 port of Nura (formerly postmarketOS)](https://github.com/Rocho-EL-Locho/pixel6-nura-postmarketos-unofficial). Issues go to the main project.

> [!IMPORTANT]
> Code and text in this repository were written largely with AI (Claude). Nura and postmarketOS
> [do not accept AI-generated contributions](https://docs.nura.eco/policies-and-processes/development/ai-policy.html):
> do not submit anything from here to them, not even in parts or rewritten, and do not ask them for help with it.
> This is not an official project of Nura, postmarketOS or Google.

> [!WARNING]
> **Never write to the partitions `efs`, `efs_backup`, `modem_userdata` or `persist`.** They hold the IMEI and the radio
> calibration of the phone and cannot be restored from anywhere. Nothing in this repository writes to them: the modem
> programs run on copies (`modem-env`). Keep it that way when you change anything.
>
> **Emergency calls were never tested.** Do not rely on a phone running this software for them.

The code assumes the kernel and device tree of the port (the `cpif` modem driver, the PCIe channel of the modem, the AoC
character devices) and the audio services of [oriole-audio](https://github.com/Rocho-EL-Locho/oriole-audio). It is of no use on
other devices. The paths in the unit files assume `PREFIX=/usr`.

## What it does

- **Modem start** (`oriole-modem-firmware.service`, `src/modem-env`): starts Android's `cbd` and `rfsd` from the factory image in
  a chroot with a tmpfs `/dev` and without the capabilities to reach the real partitions. They see only copies of `efs`,
  `efs_backup`, `modem_userdata`, `modem_a` and `persist`, taken once from the real partitions (read only, checksummed) and
  restored from these templates before every start. `libprop.so` replaces Android's property service.
- **Network service** (`oriole-modem.service`, `src/oriole-modem`): an own service that speaks Android's SIT protocol with the
  modem (like `libsitril`, `src/sit.py`) and offers the D-Bus interface of ModemManager (`org.freedesktop.ModemManager1`).
  ModemManager itself is masked. NetworkManager, the status bar, Chatty and GNOME Calls work against this interface.
- **Mobile data**: LTE with IPv4 and IPv6 on `rmnet*`, an own routing table, and a firewall that closes `rmnet*` to the outside
  (the nft table `modem_guard` is created before the interface comes up, `config/02_rmnet.nft` blocks it at boot). Devices
  behind a connection shared by NetworkManager (hotspot, USB; IPv4 only) may go out, nothing comes in to them. The
  connection stays up during sleep (`config/90-oriole-modem.conf`, needs the NetworkManager patch of the port).
- **SMS** (`src/sms.py`): messages are saved to disk before they are acknowledged to the network, multipart messages are
  assembled, delivery reports and silent messages are handled, and the messages appear in the phone's messaging app. Deleted
  messages are kept in an archive for 30 days.
- **Warning messages** (cell broadcast, DE-Alert; `src/cbm.py`, `src/oriole-modem`, `src/oriole-cell-alert`), **no real warning
  received so far** (channels and display checked on the phone, the decoder against a simulated modem): the service sets the channels of Android's configuration for Germany (elsewhere Android's default
  table, abroad both), puts pages together, drops repetitions for 24 hours and offers the messages as
  `org.freedesktop.ModemManager1.Modem.CellBroadcast`. A program can add channels there, but not remove any.
  `oriole-cell-alert.service` (user service for Plasma Mobile; Phosh has its own display) shows them as a notification that stays,
  with the attention signal, vibration and the screen on. As on Android the highest level cannot be switched off and sounds even
  if the phone is muted or in do not disturb, for up to five minutes; OK, closing the notification or a volume key ends it.
  Not included: checking the warning area some messages name (they are always shown), reading the text aloud, reception without a
  SIM, Android's tables for other countries.
- **Calls** (`src/ims.py`): VoLTE over IMS. The modem speaks SIP and RTP itself, the service sets up the IMS data connection and
  addresses and follows the registration and the calls. `ims.py` builds on the work of
  [TheNoswad/pixel6-mainline-nura](https://github.com/TheNoswad/pixel6-mainline-nura) (GPL-3.0-or-later).
- **Call audio** (`oriole-call-audio.service`, `src/call_audio.py`): the audio does not run through Linux. This service switches
  the routes in the AoC (earpiece, speaker, Bluetooth), keeps the voice channels open, intercepts the volume keys during a call
  (seven steps like Android) and sends the tuning of the voice processing, which comes from `voice_tuning` in
  [oriole-audio](https://github.com/Rocho-EL-Locho/oriole-audio) (`/usr/lib/oriole-audio`). `src/oriole-callaudio` offers the interface of `callaudiod`
  (`org.mobian_project.CallAudio`) for the speaker and mute buttons.
- **Bluetooth headset** (`oriole-headset.service`, `src/oriole-headset`): hands-free profile in the Audio Gateway role. The
  voice connection (SCO) uses the data path PCM: the Bluetooth chip and the AoC exchange the speech directly. CVSD and mSBC.
  `config/oriole-headset.pa` keeps PulseAudio from registering the profile; music (A2DP) stays with PulseAudio.
- **Screen off at the ear** (`oriole-ear.service`, user service for Plasma Mobile): switches the screen off while the phone is at
  the ear during a call, using the proximity sensor of [oriole-sensors](https://github.com/Rocho-EL-Locho/oriole-sensors). Phosh does this itself.
- **eSIM** (`src/esim.py`): bridge between `lpac` and the AT channel of the modem. Read-only commands work by default;
  everything that changes the chip needs `ESIM_WRITE=yes`.
- **Tools**: `src/sit.py` (SIT commands by hand), `src/at.py` (AT commands, refuses commands that write identifiers),
  `src/cpctl.py` (modem state), `src/logdw.py` (Android's log socket as text, identifiers hidden).

Numbers, SMS contents, IMEI, ICCID and IMSI are kept out of the logs.

## Private files

The Android parts are proprietary and are **not** part of this repository. They come from the factory image of the phone
(Android 17, `CP3A.261005.002.A1`) and have to be packaged privately:

- `/usr/lib/oriole-modem/android`: the Android root for the modem programs (`/vendor/bin/cbd`, `rfsd`, `sh`, `toybox_vendor`
  with all its applet links, `/vendor/lib64/libjson.so` and `libprop.so`, `/vendor/firmware/carrierconfig`, the bionic base
  from the GNSS package). `tools/build-env.sh` collects the files from the image and builds `libprop.so`
  (`tools/libprop.c`); `tools/assemble-android-root.sh` assembles the tarball. Details in [tools/README.md](tools/README.md).
- `/usr/lib/oriole-modem/props.default`: Android's properties for these programs (the `build.prop` of the vendor image plus a few
  values), also written by `tools/build-env.sh`.

Without them `oriole-modem-firmware.service` fails at its start and no modem appears.

## State

Under `/var/lib/modem` (root only, `ReadWritePaths` of the service):

| Path | Contents |
|---|---|
| `service.json` | settings of the network service: `enabled` (radio), `modes` (allowed network types), `apn` (last working access point per network), `ims` (set to `false` to switch calls off), `cell_broadcast` (which warnings, see below) |
| `cbm.json` | warning messages of the last 24 hours, to recognize repetitions |
| `sms/` | SMS as received (`sms-*.bin`), until an app deletes them |
| `sms/archive/` | deleted SMS, removed after 30 days |
| `efs.img`, `efs_backup.img`, `modem_userdata.img`, `modem_a.img`, `persist.img` | working copies for the modem programs, recreated before every start |
| `template/` | the one-time copies of the real partitions (read only) |

Older versions used other names (`dienst.json` with the keys `an` and `arten`, `sms/archiv/`, `vorlage/`). They are still read if
the new name does not exist, but **never written, moved or removed** by this software (only the 30 day expiry of the old
`sms/archiv/` still applies). Remembered call volumes live in `/var/lib/oriole-call-audio/levels.json` (old:
`/var/lib/oriole-gespraech/stufen.json`, keys `hoerer` and `lautsprecher`).

## Turning parts off

- Radio and modem off: `systemctl disable --now oriole-modem oriole-modem-firmware`. Kernel command line
  `pcie_gs101.modem=0` switches the PCIe channel of the modem off completely.
- SMS back from the archive: copy the files from `/var/lib/modem/sms/archive` back into `/var/lib/modem/sms`.
- Calls off: `"ims": false` in `/var/lib/modem/service.json`.
- Warning messages: `"cell_broadcast": {"severe": false}` in `/var/lib/modem/service.json` and a restart of `oriole-modem`. Android's
  defaults are on for `extreme`, `severe`, `public-safety`, `amber` and off for `test`, `exercise`, `operator`, `monthly-test`,
  `etws-test`. The highest level stays on. Display and tone off altogether: `systemctl --user mask --now oriole-cell-alert`.
  Louder: `ORIOLE_ALERT_LOUD=extreme,severe` in the environment of `oriole-cell-alert` lets these levels sound like the highest one.
- Audio in calls off: `systemctl disable --now oriole-call-audio`.
- Calls over Bluetooth off: `systemctl disable --now oriole-headset`.
- Screen off at the ear: `systemctl --user mask --now oriole-ear`.
- Mobile data in sleep off: `/etc/NetworkManager/conf.d/99-modem.conf` with `[device-off]`, `match-device=type:gsm` and
  `keep-on-suspend=0`.
- For the screen at the ear on Plasma Mobile, keep `DoubleTapWakeup=false` in `/etc/xdg/kwinrc` (part of the device package of the
  main project): otherwise KWin keeps the proximity sensor running on every dark screen, also in sleep.

## Installing

```
make check
make install DESTDIR=/path/to/package-root
```

`make check` needs `python3` with PyGObject, `dbus-run-session`, `mmcli` and the XML files of ModemManager's D-Bus interfaces.

| Source | Installed as |
|---|---|
| `src/oriole-modem`, `src/modem-env`, `src/oriole-callaudio`, `src/oriole-ear`, `src/oriole-headset`, `src/oriole-cell-alert` | `/usr/lib/oriole-modem/` |
| `src/*.py` (`call_audio`, `cbm`, `ims`, `sit`, `sms`, `esim`, `cpctl`, `at`, `logdw`) | `/usr/lib/oriole-modem/` |
| `systemd/oriole-modem-firmware.service`, `oriole-modem.service`, `oriole-call-audio.service`, `oriole-headset.service` | `/usr/lib/systemd/system/` (enabled through `multi-user.target.wants`) |
| `systemd/oriole-ear.service`, `oriole-cell-alert.service` | `/usr/lib/systemd/user/` (enabled through `graphical-session.target.wants`) |
| `systemd/org.oriole.Call.conf` | `/usr/share/dbus-1/system.d/` |
| `systemd/org.mobian_project.CallAudio.service` | `/usr/share/dbus-1/services/` (replaces the one of `callaudiod`) |
| (symlink) | `/etc/systemd/system/ModemManager.service` -> `/dev/null` |
| `config/02_rmnet.nft` | `/etc/nftables.d/` |
| `config/90-oriole-modem.conf` | `/usr/lib/NetworkManager/conf.d/` |
| `config/oriole-headset.pa` | `/etc/pulse/default.pa.d/` |

Runtime dependencies: `python3`, `py3-gobject3`, `modemmanager` (its D-Bus rules, polkit actions and interface XML are used; the
service is masked), `mobile-broadband-provider-info`, `iproute2`, `nftables`, `setpriv`, `lpac`, `alsa-utils`, `callaudiod`,
`py3-evdev`, `pulseaudio-utils` (`pactl`, `pacat` for warning messages), `oriole-audio`.

## Testing without a warning

`python3 /usr/lib/oriole-modem/oriole-cell-alert demo 4370` (in the session of the user) shows a test message of the highest level with
tone and vibration on this phone only; 4372, 4378 and 4396 are the other levels. Real ones come on the nationwide warning day; for
the test channel of the networks set `"cell_broadcast": {"test": true}`.

## Pitfalls

- Run the modem programs (`cbd`, `rfsd`) only through `modem-env` and only with copies. `rfsd` deletes the EFS files if it cannot read
  the modem partition, if `persist.vendor.modem.efs.clear.action` is not `done` or if the radio version changes. If the modem crashes
  1.5 s after "ONLINE", the property `ro.boot.cdt_hwid` is missing. `cpif` cannot be unloaded (reboot).
- Never bring up `rmnet*` without the nft table `modem_guard`: the firewall of the distribution only closes `wwan*`, SSH would be
  reachable from the mobile network. `sit.py ask connect` and `oriole-modem` create the table themselves, `config/02_rmnet.nft`
  blocks `rmnet*` in addition.
- If requests on `/dev/oem_ipc1` stay unanswered, the modem wakes the phone every 10 s; `oriole-modem` answers the temperature
  request. Check the idle behaviour after every change to the network service.
- Test calls only with the consent of whoever is called.

## D-Bus names of its own

| Name | Used by |
|---|---|
| `org.oriole.Call` (`/org/oriole/Call`): methods `Speaker`, `Mute`, `State`, `Output`; signals `Output`, `Changed`, `Volume`, `RingingSilenced` | `oriole-callaudio`, `oriole-ear` |
| `org.oriole.Headset` (`/org/oriole/Headset`): methods `Audio`, `Volume`, `State`; signals `Connected`, `AudioLost`, `AudioRequested`, `Volume` | `oriole-call-audio` |

The modem service uses the unchanged names of ModemManager (`org.freedesktop.ModemManager1`). Its warning messages carry a second
interface, `org.oriole.CellBroadcast.Message`, with the properties `Id`, `Time`, `Language`, `Country`, `Level` and `Warning`
(ETWS type, otherwise -1); an empty `Level` means that only another program asked for the channel.

## Documentation

German, in the main project:

- [Telephony: feasibility](https://github.com/Rocho-EL-Locho/pixel6-nura-postmarketos-unofficial/blob/main/docs/telefonie/2026-12-16-machbarkeit.md)
- [Modem start (cbd, rfsd, isolation)](https://github.com/Rocho-EL-Locho/pixel6-nura-postmarketos-unofficial/blob/main/docs/telefonie/2026-12-16-modem-start.md)
- [SIT protocol](https://github.com/Rocho-EL-Locho/pixel6-nura-postmarketos-unofficial/blob/main/docs/telefonie/2026-12-16-sit-protokoll.md)
- [The network service with the ModemManager interface](https://github.com/Rocho-EL-Locho/pixel6-nura-postmarketos-unofficial/blob/main/docs/telefonie/2026-12-16-modem-dienst.md)
- [Comparison with pixel6-mainline-nura](https://github.com/Rocho-EL-Locho/pixel6-nura-postmarketos-unofficial/blob/main/docs/telefonie/2026-12-16-vergleich-pixel6-mainline-nura.md)
- [Call volume](https://github.com/Rocho-EL-Locho/pixel6-nura-postmarketos-unofficial/blob/main/docs/telefonie/2026-12-17-gespraechslautstaerke.md)
- [Push messages over mobile data in sleep](https://github.com/Rocho-EL-Locho/pixel6-nura-postmarketos-unofficial/blob/main/docs/telefonie/2026-12-17-push-mobilfunk.md)
- [Warning messages](https://github.com/Rocho-EL-Locho/pixel6-nura-postmarketos-unofficial/blob/main/docs/telefonie/2026-12-22-warnmeldungen.md)
- [Calls over Bluetooth](https://github.com/Rocho-EL-Locho/pixel6-nura-postmarketos-unofficial/blob/main/docs/bt/2026-12-17-telefonieren-bluetooth.md)

## License

GPL-3.0-or-later, see `LICENSE`. `tools/libprop.c` carries its own SPDX header (`GPL-2.0`).
