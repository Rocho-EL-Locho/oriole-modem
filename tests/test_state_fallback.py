#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the fallbacks to the file names and keys used before the move to the separate repository (German names).

The new name is read first, the old one only if it is the only one that exists; old files are never changed or removed."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
SRC = os.path.dirname(os.path.abspath(__file__)) + "/../src"


def load(name, file):
    loader = importlib.machinery.SourceFileLoader(name, SRC + "/" + file)
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(m)
    return m


class Fallback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def write(self, name, data):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def test_service_file(self):
        om = load("om_fallback", "oriole-modem")
        om.SERVICE_FILE = self.dir + "/service.json"
        om.LEGACY_SERVICE_FILE = self.dir + "/dienst.json"
        self.assertEqual(om.load_service_state(), {})
        legacy = {"an": False, "arten": 2, "apn": {"26201": ["internet", "", ""]}, "ims": False}
        self.write("dienst.json", legacy)
        s = om.load_service_state()
        self.assertEqual(s, {"enabled": False, "modes": 2, "apn": {"26201": ["internet", "", ""]}, "ims": False})
        self.assertEqual(json.load(open(self.dir + "/dienst.json")), legacy)       # old file untouched
        self.write("service.json", {"enabled": True, "modes": 10})
        self.assertEqual(om.load_service_state(), {"enabled": True, "modes": 10})   # the new name wins
        self.write("service.json", "{broken")
        self.assertEqual(om.load_service_state(), {})                              # broken new file: defaults, like before

    def test_sim_file(self):
        om = load("om_fallback2", "oriole-modem")
        om.SIM_FILE = self.dir + "/sim.json"
        self.write("sim.json", {"iccid": "0", "imsi": "1", "netz": "26201", "name": "x", "eps": "internet"})
        self.assertEqual(om.load_sim_file()["network"], "26201")
        self.assertNotIn("netz", om.load_sim_file())

    def test_call_audio_levels(self):
        ca = load("ca_fallback", "call_audio.py")
        ca.voice = None
        ca.LEVELS_FILE = self.dir + "/levels.json"
        ca.LEGACY_LEVELS_FILE = self.dir + "/stufen.json"
        self.write("stufen.json", {"hoerer": 2, "lautsprecher": 6})
        self.assertEqual(ca.CallAudio().levels, {"earpiece": 2, "speaker": 6})
        self.write("levels.json", {"earpiece": 5, "speaker": 1})
        self.assertEqual(ca.CallAudio().levels, {"earpiece": 5, "speaker": 1})
        self.assertEqual(json.load(open(self.dir + "/stufen.json")), {"hoerer": 2, "lautsprecher": 6})

    def test_modem_env_template(self):
        """tpl(): new name, else old name (read only), else new name"""
        text = open(SRC + "/modem-env").read()
        func = text[text.index("tpl() {"):text.index("\n}\n", text.index("tpl() {")) + 3]
        script = "D=%s; T=$D/template\n%s\ntpl efs; mkdir -p $D/vorlage; : > $D/vorlage/efs.img\ntpl efs; echo x > $D/vorlage/efs.img\ntpl efs\n" \
                 "mkdir -p $T; echo y > $T/efs.img; tpl efs\n" % (self.dir, func)
        out = subprocess.run(["sh", "-ec", script], capture_output=True, text=True).stdout.split()
        d = self.dir
        self.assertEqual(out, [d + "/template/efs.img", d + "/template/efs.img", d + "/vorlage/efs.img", d + "/template/efs.img"])


if __name__ == "__main__":
    unittest.main()
