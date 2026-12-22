#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the evaluation of tools/probes/call-watch.py, without a phone"""
import importlib.util
import os
import unittest

P = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools", "probes", "call-watch.py")
spec = importlib.util.spec_from_file_location("call_watch", P)
cw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cw)


def run(*events):
    w = cw.Watch()
    w.note = lambda text: None
    for e in events:
        w.signal(*e) if isinstance(e, tuple) else w.message(e)
    return {what: ok for what, ok, _ in w.result()}


START = ["Call 0: 0 -> 3", "Call 0: 3 -> 4", ("Output", ("earpiece",)), "Voice tuning earpiece, 16000 Hz, step 5"]
ALL = [("Volume", (n, 7)) for n in (6, 7, 6, 5, 4, 3, 2, 1)]


class CallWatch(unittest.TestCase):
    def test_everything(self):
        r = run(*START, *ALL, "Screen off", "Screen on", ("Output", ("speaker",)), "Voice tuning speaker, 16000 Hz, step 5", *ALL,
                ("Output", ("earpiece",)), "Screen off", "Call 0: 4 -> 7", "Call ended, reason 16", "Screen on")
        self.assertEqual(set(r.values()), {True}, r)

    def test_hung_up_here(self):
        r = run(*START, "Screen off", "Screen on", "Call 0: hangup requested", "Call 0: 4 -> 7")
        self.assertIsNone(r["other side hung up at the ear, screen on again"])
        self.assertIsNone(r["7 steps on the earpiece"])         # keys not tried is not the same as failed
        self.assertTrue(r["screen on again"])

    def test_faults(self):
        r = run(*START, ("Volume", (6, 7)), "Volume: AoC rejects command 0xd1: -1", "Screen off", "Call 0: 4 -> 7")
        self.assertIs(r["7 steps on the earpiece"], False)
        self.assertIs(r["other side hung up at the ear, screen on again"], False)
        self.assertIs(r["no errors"], False)

    def test_two_calls(self):
        """2026-12-22: the first attempt was given up while dialing, the watch must not end with it"""
        w = cw.Watch()
        w.note = lambda text: None
        first = ["Call 0: 0 -> 1", "Voice bandwidth 8000 (id 0, kind 4)", "Call 0: hangup requested", "Call 0: 1 -> 7"]
        self.assertEqual([w.message(t) for t in first], ["start", None, None, None])
        self.assertEqual([w.message(t) for t in ("Call 1: 0 -> 1", "Call 1: 1 -> 4", "Screen off", "Call 1: 4 -> 7", "Screen on")],
                         ["start", None, None, "end", None])
        r = {what: ok for what, ok, _ in w.result()}
        self.assertTrue(r["call was connected"])
        self.assertTrue(r["other side hung up at the ear, screen on again"])        # not the hangup of the first call

    def test_never_connected(self):
        self.assertIs(run("Call 0: 0 -> 3", "Call 0: 3 -> 7")["call was connected"], False)


if __name__ == "__main__":
    unittest.main()
