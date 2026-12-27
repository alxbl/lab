"""Unit tests for build/ilo-fanctl/ilo_fanctl.py; run through scripts/test/ilo-fanctl.sh."""
import importlib.util
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(sys.argv.pop(1))
SCRIPT = ROOT / "build/ilo-fanctl/ilo_fanctl.py"
CONFIG = ROOT / "infra/system/ilo-fanctl"
spec = importlib.util.spec_from_file_location("ilo_fanctl", SCRIPT)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

SDR = """01-Inlet Ambient | 03h | ok  | 64.1 | 20 degrees C
02-CPU 1         | 04h | ok  | 65.1 | 40 degrees C
03-CPU 2         | 05h | ok  | 65.2 | 40 degrees C
25-HD Controller | 1Bh | ok  | 66.2 | 68 degrees C
28-PCI 1         | 1Eh | ns  | 11.2 | Disabled
"""


class Parsing(unittest.TestCase):
    def test_temperatures(self):
        temps = m.parse_temperatures(SDR)
        self.assertEqual(temps["25-HD Controller"], 68)
        self.assertNotIn("28-PCI 1", temps)

    def test_shipped_config(self):
        self.assertIn("fan pid 24 sp 6800", m.parse_commands((CONFIG / "fans.conf").read_text()))
        limits = m.parse_limits((CONFIG / "limits.conf").read_text())
        self.assertEqual(limits["25-HD Controller"], (75, True))
        self.assertEqual(m.breaches({**m.parse_temperatures(SDR), "nvme": 40}, limits), [])

    def test_bad_config(self):
        for text in ("", "reset /map1"):
            with self.assertRaises(ValueError):
                m.parse_commands(text)
        with self.assertRaises(ValueError):
            m.parse_limits("a = 1 sometimes")

    def test_breaches(self):
        limits = {"a": (10, True), "b": (10, False)}
        self.assertEqual(m.breaches({"a": 10}, limits), [])
        self.assertEqual(len(m.breaches({"a": 11, "b": 12}, limits)), 2)
        with self.assertRaises(RuntimeError):
            m.breaches({"b": 1}, limits)

    def test_nvme(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(m.nvme_temperature(d), {})
            for i, (name, value) in enumerate((("nvme", 36850), ("coretemp", 90000))):
                p = pathlib.Path(d, f"hwmon{i}")
                p.mkdir()
                (p / "name").write_text(name + "\n")
                (p / "temp1_input").write_text(f"{value}\n")
            self.assertEqual(m.nvme_temperature(d), {"nvme": 36})


class Control(unittest.TestCase):
    def setUp(self):
        self.temps = {"a": 5}
        self.calls = []
        self.fail = set()
        self.output = ""
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.addCleanup(setattr, m, "run", m.run)
        self.addCleanup(setattr, m, "log", m.log)
        m.log = lambda _: None

        def run(argv, timeout):
            self.calls.append(argv)
            if argv[0] in self.fail:
                raise subprocess.CalledProcessError(1, argv)
            return self.output

        def read():
            if self.temps is None:
                raise RuntimeError("unreadable")
            return self.temps

        m.run = run
        self.latch = pathlib.Path(self.dir.name, "latched")
        self.c = m.Controller(["ssh"], ["fan 1", "fan 2"], {"a": (10, True)}, read, self.latch, max_failures=2)

    def resets(self):
        return sum(c[0] == "ipmitool" for c in self.calls)

    def test_applies_when_due(self):
        self.c.step(0)
        self.c.step(30)
        self.assertEqual(self.calls, [["ssh", "fan 1"], ["ssh", "fan 2"]])
        self.c.step(600)
        self.assertEqual(len(self.calls), 4)

    def test_breach_resets_and_latches(self):
        self.c.step(0)
        self.temps = {"a": 11}
        self.c.step(30)
        self.temps = {"a": 5}
        self.c.step(9000)
        self.assertEqual((self.resets(), len(self.calls), self.latch.exists()), (1, 3, True))

    def test_hot_at_start_never_applies(self):
        self.temps = {"a": 11}
        self.c.step(0)
        self.assertEqual([c[0] for c in self.calls], ["ipmitool"])

    def test_read_failures_latch_only_when_repeated(self):
        self.temps = None
        self.c.step(0)
        self.assertEqual(self.calls, [])
        self.c.step(30)
        self.assertTrue(self.c.latched)

    def test_failed_reset_is_retried(self):
        self.fail = {"ipmitool"}
        self.temps = {"a": 11}
        self.c.dirty = True
        self.c.step(0)
        self.fail = set()
        self.c.step(30)
        self.assertEqual((self.resets(), self.c.dirty), (2, False))

    def test_failed_apply_is_retried(self):
        self.output = "status_tag=COMMAND PROCESSING FAILED"
        self.c.step(0)
        self.output = ""
        self.c.step(30)
        self.assertEqual(len(self.calls), 1)
        self.c.step(60)
        self.assertEqual(len(self.calls), 3)


class Process(unittest.TestCase):
    def test_sigterm_restores_stock(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            record = d / "calls"
            (d / "config").mkdir()
            (d / "config/fans.conf").write_text("fan pid 24 sp 6800\n")
            (d / "config/limits.conf").write_text("25-HD Controller = 75 required\n")
            (d / "sdr").write_text(SDR)
            (d / "ssh").write_text(f'#!/bin/sh\necho "ssh $*" >>{record}\n')
            (d / "ipmitool").write_text(f'#!/bin/sh\necho "ipmitool $*" >>{record}\n[ "$1" = sdr ] && cat {d}/sdr\nexit 0\n')
            for name in ("ssh", "ipmitool"):
                (d / name).chmod(0o755)
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "CONFIG_DIR": str(d / "config"),
                   "LATCH_FILE": str(d / "latched"), "ILO_HOST": "ilo", "ILO_USER": "u", "POLL_INTERVAL": "0.1"}
            process = subprocess.Popen([sys.executable, "-I", "-B", SCRIPT], env=env, stdout=subprocess.DEVNULL)
            self.addCleanup(process.kill)
            for _ in range(100):
                if record.exists() and "u@ilo fan pid 24 sp 6800" in record.read_text():
                    break
                time.sleep(0.05)
            process.send_signal(signal.SIGTERM)
            self.assertEqual(process.wait(timeout=10), 0)
            self.assertEqual(record.read_text().splitlines()[-1], "ipmitool mc reset cold")


if __name__ == "__main__":
    unittest.main()
