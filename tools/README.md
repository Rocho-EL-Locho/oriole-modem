# Build notes for the private Android environment

The modem programs of Android (`cbd`, `rfsd`) and their libraries are proprietary. They are taken from the factory image of the
phone and packaged privately; nothing built or extracted here belongs into this repository.

## Steps

1. Unpack `vendor.img` from the `image-oriole-*.zip` of the stock firmware (`simg2img`, `lpunpack`).
2. Collect the files and build `libprop.so`:

   ```
   tools/build-env.sh <vendor.img> /tmp/modem-env
   ```

   This needs `debugfs`, `clang` and `lld`. `libprop.so` (`tools/libprop.c`, built by `tools/build-libprop.sh` without the NDK, target
   `aarch64-linux-android37`) replaces Android's property service for the modem programs: one file per property under
   `/data/props`. Without it `rfsd` deletes the EFS files.
3. Assemble the private package contents:

   ```
   GNSS_ROOT_TAR=<android-gnss-root.tar.gz> tools/assemble-android-root.sh <output folder> /tmp/modem-env
   ```

   `<output folder>` then contains `android-modem-root.tar.gz` (extracted into `/usr/lib/oriole-modem`, giving the folder
   `android/`) and `props.default` (installed as `/usr/lib/oriole-modem/props.default`). The base of the Android root (`apex`,
   `system`, `vendor` with the bionic libraries and the linker) comes from the Android root of the GNSS package. All names of
   `toybox_vendor` (`tools/toybox-applets.txt`) have to exist as links: if one is missing, `cbd` fails silently at the replay
   archive and the modem does not find the SIM.

For a trial on the phone as root, `tools/build-env.sh` also writes a `setup-env` script into its output folder; it creates the
environment under `/var/lib/modem/android` and the one-time templates of the partitions under `/var/lib/modem/template`.

## Probes

`tools/probes/` holds small helpers for the phone (as root, with the packaged services installed): `bt-call-probe.py` (switching
between headset, speaker and earpiece), `headset-probe.py` (audio to the headset without a call), `ear-probe.py` (the proximity
logic of `oriole-ear` without a call), `volume-probe.py` (voice module and volume keys). Each stops `oriole-call-audio`, pretends a
call and starts the service again. Do not use them during a call.

`call-watch.py` is the exception: it only listens, as the logged-in user, while a real call is made, and then says which of the 7
volume steps were seen on earpiece and speaker and whether the screen went off at the ear and came back. It never dials and notes
no phone numbers.
