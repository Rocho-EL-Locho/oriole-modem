#!/bin/sh
# assemble-android-root.sh <output folder> [folder from build-env.sh]: assemble the PRIVATE files of the modem package.
#
# The Android parts (cbd, rfsd, bionic ...) are proprietary: use them privately only, never publish them.
# Input: output folder of build-env.sh and the Android base of the GNSS package (android-gnss-root.tar.gz, GNSS_ROOT_TAR).
# Output in <output folder>:
#   android-modem-root.tar.gz   contains the folder "android/", to be extracted into /usr/lib/oriole-modem
#   props.default               goes to /usr/lib/oriole-modem/props.default
set -eu
H=$(cd "$(dirname "$0")" && pwd); P=${1:?output folder}; U=${2:-/tmp/modem-env}
G=${GNSS_ROOT_TAR:?path of android-gnss-root.tar.gz}
[ -s "$U/cbd" ] || { echo "run tools/build-env.sh <vendor.img> $U first" >&2; exit 1; }
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$P" "$T/g" "$T/android"; tar -xzf "$G" -C "$T/g"
W=$(dirname "$(find "$T/g" -maxdepth 3 -type d -name apex | head -1)")
cp -a "$W/apex" "$W/system" "$W/vendor" "$T/android/"
cd "$T/android"; rm -rf vendor/bin vendor/etc/gnss vendor/firmware system/bin/servicemanager
mkdir -p vendor/bin vendor/lib64 vendor/firmware system/bin dev proc sys data
for p in efs efs_backup modem_userdata modem_img persist; do mkdir -p mnt/vendor/$p; done
for f in cbd rfsd sh toybox_vendor; do install -m 755 "$U/$f" vendor/bin/$f; done
for f in libjson.so libprop.so; do install -m 644 "$U/$f" vendor/lib64/$f; done
cp -r "$U/carrierconfig" vendor/firmware/; chmod -R u+rwX,go+rX vendor/firmware
ln -sfn vendor/bin bin; ln -sf /vendor/bin/sh system/bin/sh; ln -sf /vendor/bin/tar system/bin/tar
# all names of toybox: if one is missing, cbd fails silently at the replay archive, and the modem does not find the SIM
while read -r l; do ln -sf toybox_vendor "vendor/bin/$l"; done < "$H/toybox-applets.txt"
tar --sort=name --mtime='2026-01-01 00:00Z' --owner=0 --group=0 --numeric-owner -cf - -C "$T" android | gzip -n9 > "$P/android-modem-root.tar.gz"
cp "$U/props.default" "$P/"
ls -la "$P"
