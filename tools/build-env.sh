#!/bin/sh
# build-env.sh <vendor.img> [target folder]: collect everything for the private Android environment of the modem (on a PC).
#
# Fetches Android's modem programs from the stock image (they must not go into any repository), builds libprop.so and writes
# props.default (vendor/build.prop plus the few values that init sets otherwise). vendor.img comes from the
# image-oriole-*.zip of the stock firmware (simg2img, lpunpack; needs debugfs).
#
# Afterwards either assemble the private package (assemble-android-root.sh) or, for a trial on the phone as root, in the
# folder with the files:
#   ./setup-env
set -e
V=$1; Z=${2:-/tmp/modem-env}; H=$(cd "$(dirname "$0")" && pwd)
[ -f "$V" ] || { echo "vendor.img missing" >&2; exit 1; }
mkdir -p "$Z"
fetch() { debugfs -R "dump /$1 $Z/$2" "$V" 2>/dev/null; [ -s "$Z/$2" ] || { echo "$1 not in the image" >&2; exit 1; }; }
fetch bin/cbd cbd; fetch bin/rfsd rfsd; fetch bin/sh sh; fetch bin/toybox_vendor toybox_vendor; fetch lib64/libjson.so libjson.so
# settings per carrier, the modem reads them through rfsd (src/sit.py)
debugfs -R "rdump /firmware/carrierconfig $Z" "$V" 2>/dev/null; [ -s "$Z/carrierconfig/cfg.db" ] || { echo "carrierconfig missing" >&2; exit 1; }
debugfs -R 'cat /build.prop' "$V" 2>/dev/null | grep -E '^[a-zA-Z][^ ]*=' > "$Z/props.default"
# persist.vendor.modem.efs.clear.action: without "done" rfsd deletes the EFS files ("FDR case")
printf '%s\n' ro.boot.slot_suffix=_a ro.bootmode=unknown ro.debuggable=0 vendor.cbd.partition=modem_a \
	persist.vendor.modem.efs.clear.action=done >> "$Z/props.default"
"$H/build-libprop.sh" "$Z"
cp "$H/../src/modem-env" "$H/../src/logdw.py" "$Z/"
cat > "$Z/setup-env" <<'E'
#!/bin/sh
# On the phone as root: create the root of the modem environment (base: the Android environment of the GNSS package)
set -e
Q=$(cd "$(dirname "$0")" && pwd); D=/var/lib/modem; R=$D/android
GNSS_ROOT=${GNSS_ROOT:-/usr/lib/gnss-oriole/root}
mkdir -p $D; chmod 700 $D
[ -d $R ] || { mkdir $R; cp -a $GNSS_ROOT/apex $GNSS_ROOT/system $GNSS_ROOT/vendor $R/
	rm -rf $R/vendor/bin $R/vendor/etc/gnss $R/vendor/firmware; }	# nobody needs the GPS programs here
mkdir -p $R/dev $R/proc $R/sys $R/vendor/bin $R/vendor/lib64 $R/system/bin $R/data/props
for p in efs efs_backup modem_userdata modem_img persist; do mkdir -p $R/mnt/vendor/$p; done
for p in ssrdump/coredump radio/image log/cbd/err log/rfsd slog gps; do mkdir -p $R/data/vendor/$p; done
for f in cbd rfsd sh toybox_vendor; do install -m 755 $Q/$f $R/vendor/bin/$f; done
for f in libjson.so libprop.so; do install -m 644 $Q/$f $R/vendor/lib64/$f; done
ln -sfn vendor/bin $R/bin; ln -sf /vendor/bin/sh $R/system/bin/sh; ln -sf /vendor/bin/tar $R/system/bin/tar
mkdir -p $R/vendor/firmware; cp -r $Q/carrierconfig $R/vendor/firmware/; chown -R root:root $R/vendor/firmware; chmod -R a+rX $R/vendor/firmware
for l in $(chroot $R /vendor/bin/toybox_vendor); do [ -e $R/vendor/bin/$l ] || ln -s toybox_vendor $R/vendor/bin/$l; done
install -m 755 $Q/modem-env $D/; install -m 644 $Q/logdw.py $Q/props.default $D/
$D/modem-env copy
[ -d $D/template ] || { mkdir $D/template; for p in efs efs_backup modem_userdata modem_a persist; do cp $D/$p.img $D/template/; done; chmod 400 $D/template/*; }
E
chmod 755 "$Z/setup-env"; ls -la "$Z"
