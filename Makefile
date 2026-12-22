# oriole-modem - telephony services for the Pixel 6 (google-oriole)
PREFIX     ?= /usr
SYSCONFDIR ?= /etc
LIBDIR     ?= $(PREFIX)/lib
PROGDIR     = $(LIBDIR)/oriole-modem
UNITDIR     = $(LIBDIR)/systemd/system
USERUNITDIR = $(LIBDIR)/systemd/user
DBUSDIR     = $(PREFIX)/share/dbus-1

I755 = install -Dm755
I644 = install -Dm644

.PHONY: all install check

all:
	@echo "nothing to build; use 'make install DESTDIR=...' or 'make check'"

install:
	# programs
	$(I755) src/oriole-modem     $(DESTDIR)$(PROGDIR)/oriole-modem
	$(I755) src/modem-env        $(DESTDIR)$(PROGDIR)/modem-env
	$(I755) src/oriole-callaudio $(DESTDIR)$(PROGDIR)/oriole-callaudio
	$(I755) src/oriole-ear       $(DESTDIR)$(PROGDIR)/oriole-ear
	$(I755) src/oriole-headset   $(DESTDIR)$(PROGDIR)/oriole-headset
	$(I755) src/oriole-cell-alert $(DESTDIR)$(PROGDIR)/oriole-cell-alert
	for f in call_audio.py cbm.py ims.py sit.py sms.py esim.py cpctl.py at.py logdw.py; do \
		$(I644) src/$$f $(DESTDIR)$(PROGDIR)/$$f || exit 1; done
	# system units, enabled through multi-user.target.wants
	mkdir -p $(DESTDIR)$(UNITDIR)/multi-user.target.wants $(DESTDIR)$(SYSCONFDIR)/systemd/system
	for u in oriole-modem-firmware.service oriole-modem.service oriole-call-audio.service oriole-headset.service; do \
		$(I644) systemd/$$u $(DESTDIR)$(UNITDIR)/$$u || exit 1; \
		ln -sf ../$$u $(DESTDIR)$(UNITDIR)/multi-user.target.wants/$$u || exit 1; done
	# user units (screen off at the ear, warning messages), enabled for graphical sessions
	mkdir -p $(DESTDIR)$(USERUNITDIR)/graphical-session.target.wants
	for u in oriole-ear.service oriole-cell-alert.service; do \
		$(I644) systemd/$$u $(DESTDIR)$(USERUNITDIR)/$$u || exit 1; \
		ln -sf ../$$u $(DESTDIR)$(USERUNITDIR)/graphical-session.target.wants/$$u || exit 1; done
	# D-Bus
	$(I644) systemd/org.oriole.Call.conf $(DESTDIR)$(DBUSDIR)/system.d/org.oriole.Call.conf
	$(I644) systemd/org.mobian_project.CallAudio.service $(DESTDIR)$(DBUSDIR)/services/org.mobian_project.CallAudio.service
	# ModemManager is replaced by oriole-modem: mask its service
	ln -sf /dev/null $(DESTDIR)$(SYSCONFDIR)/systemd/system/ModemManager.service
	# configuration
	$(I644) config/02_rmnet.nft        $(DESTDIR)$(SYSCONFDIR)/nftables.d/02_rmnet.nft
	$(I644) config/90-oriole-modem.conf $(DESTDIR)$(LIBDIR)/NetworkManager/conf.d/90-oriole-modem.conf
	$(I644) config/oriole-headset.pa   $(DESTDIR)$(SYSCONFDIR)/pulse/default.pa.d/oriole-headset.pa

check:
	for f in src/modem-env tools/build-env.sh tools/build-libprop.sh tools/assemble-android-root.sh; do sh -n $$f || exit 1; done
	for f in src/*.py src/oriole-modem src/oriole-callaudio src/oriole-ear src/oriole-headset src/oriole-cell-alert tools/probes/*.py tests/*.py; do \
		python3 -I -c 'import ast, sys; ast.parse(open(sys.argv[1]).read(), sys.argv[1])' $$f || exit 1; done
	python3 -B src/sms.py test
	python3 -B src/cbm.py test
	python3 -B tests/test_guard_rules.py
	python3 -B -W ignore::DeprecationWarning tests/test_state_fallback.py
	python3 -B tests/test_call_watch.py
	python3 -B -W ignore::DeprecationWarning tests/test_oriole_ear.py
	python3 -B -W ignore::DeprecationWarning tests/test_oriole_headset.py
	python3 -B -W ignore::DeprecationWarning tests/test_oriole_cell_alert.py
	dbus-run-session -- python3 -B -W ignore::DeprecationWarning tests/test_oriole_modem.py
	dbus-run-session -- python3 -B -W ignore::DeprecationWarning tests/test_cell_broadcast.py
