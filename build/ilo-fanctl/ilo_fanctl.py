#!/usr/bin/env python3
"""Keeps fan settings applied to a patched iLO 4 and returns it to stock behaviour when temperatures are not safe.

Temperatures are read in-band (/dev/ipmi0, /sys/class/hwmon); settings are applied over SSH. Resetting the iLO
discards every setting, so it is the fail-safe. It happens on a limit breach or repeated read failures (the
controller then stays latched until restarted) and on SIGTERM.
"""
import glob
import os
import pathlib
import re
import signal
import subprocess
import threading

# "25-HD Controller | 1Bh | ok  | 66.2 | 58 degrees C"
TEMPERATURE = re.compile(r"^(.+?)\s*\|\s*[0-9A-Fa-f]+h\s*\|\s*\w+\s*\|[^|]*\|\s*(-?\d+) degrees C")
SSH_OPTIONS = [
    "BatchMode=yes",
    "ConnectTimeout=10",
    "IdentitiesOnly=yes",
    "StrictHostKeyChecking=yes",
    # The only algorithms iLO 4 handles; a longer offer makes it disconnect during key exchange.
    "KexAlgorithms=diffie-hellman-group14-sha1",
    "HostKeyAlgorithms=ssh-rsa",
    "PubkeyAcceptedAlgorithms=+ssh-rsa",
    "Ciphers=aes256-ctr",
    "MACs=hmac-sha2-256",
]


def log(message):
    print(message, flush=True)


def lines(text):
    """Returns the non-empty lines of a config file without comments."""
    return [s for s in (line.split("#", 1)[0].strip() for line in text.splitlines()) if s]


def parse_commands(text):
    """Returns the iLO commands to apply. Only `fan` commands are accepted."""
    commands = lines(text)
    if not commands or not all(c.startswith("fan ") for c in commands):
        raise ValueError("expected one `fan ...` command per line")
    return commands


def parse_limits(text):
    """Returns {sensor: (max_celsius, required)} from `name = max [required]` lines."""
    limits = {}
    for line in lines(text):
        name, _, value = line.partition("=")
        fields = value.split()
        if fields[1:] not in ([], ["required"]):
            raise ValueError(f"bad limit: {line}")
        limits[name.strip()] = (int(fields[0]), bool(fields[1:]))
    return limits


def parse_temperatures(text):
    """Returns {sensor: celsius} from `ipmitool sdr type Temperature`; sensors without a reading are skipped."""
    return {m.group(1): int(m.group(2)) for m in map(TEMPERATURE.match, text.splitlines()) if m}


def nvme_temperature(hwmon="/sys/class/hwmon"):
    """Returns {"nvme": celsius} for the hottest NVMe drive, which the iLO cannot see, or {} without one."""
    values = []
    for directory in glob.glob(f"{hwmon}/hwmon*"):
        path = pathlib.Path(directory)
        if (path / "name").read_text().strip() == "nvme":
            values.append(int((path / "temp1_input").read_text()) // 1000)
    return {"nvme": max(values)} if values else {}


def breaches(temperatures, limits):
    """Returns a description of every sensor above its limit. Raises if a required sensor has no reading."""
    missing = [name for name, (_, required) in limits.items() if required and name not in temperatures]
    if missing:
        raise RuntimeError(f"no reading for {', '.join(missing)}")
    return [f"{name} is {temperatures[name]} C (limit {limit})"
            for name, (limit, _) in limits.items() if temperatures.get(name, limit) > limit]


def run(argv, timeout):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=True,
                          stdin=subprocess.DEVNULL).stdout


class Controller:
    def __init__(self, ssh, commands, limits, read, latch_file, apply_every=600, retry_after=60, max_failures=8):
        self.ssh, self.commands, self.limits, self.read = ssh, commands, limits, read
        self.latch_file = pathlib.Path(latch_file)
        self.apply_every, self.retry_after, self.max_failures = apply_every, retry_after, max_failures
        self.failures = 0
        self.next_apply = 0
        self.dirty = False  # the iLO may hold settings of ours
        self.latched = False

    def apply(self):
        for command in self.commands:
            self.dirty = True
            # The iLO prints nothing for `fan` after its first session and exits 0 on errors it does report.
            if "COMMAND PROCESSING FAILED" in run([*self.ssh, command], 60):
                raise RuntimeError(f"iLO rejected: {command}")
        log(f"applied {len(self.commands)} settings")

    def reset(self):
        """Resets the iLO, discarding every setting. Failures are logged and leave the controller dirty."""
        try:
            run(["ipmitool", "mc", "reset", "cold"], 60)
            self.dirty = False
            log("iLO reset: stock fan control restored")
        except (OSError, subprocess.SubprocessError) as e:
            log(f"iLO reset failed: {e}")

    def trip(self, reason):
        log(f"LATCHED, restart the pod to resume: {reason}")
        self.latched = True
        self.latch_file.touch()
        self.reset()

    def step(self, now):
        """Checks temperatures once, then applies the settings if they are due."""
        if self.latched:
            if self.dirty:
                self.reset()
            return
        try:
            bad = breaches(self.read(), self.limits)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
            self.failures += 1
            log(f"temperature read failed ({self.failures}/{self.max_failures}): {e}")
            if self.failures >= self.max_failures:
                self.trip("temperatures unreadable")
            return
        self.failures = 0
        if bad:
            self.trip("; ".join(bad))
        elif now >= self.next_apply:
            try:
                self.apply()
                self.next_apply = now + self.apply_every
            except (OSError, RuntimeError, subprocess.SubprocessError) as e:
                log(f"apply failed: {e}")
                self.next_apply = now + self.retry_after


def read_temperatures():
    return {**parse_temperatures(run(["ipmitool", "sdr", "type", "Temperature"], 45)), **nvme_temperature()}


def main():
    env = os.environ
    config = pathlib.Path(env.get("CONFIG_DIR", "/config"))
    ssh = ["ssh", "-i", env.get("ILO_KEY", "/key/id_rsa"), "-o", f"UserKnownHostsFile={config / 'known_hosts'}"]
    for option in SSH_OPTIONS:
        ssh += ["-o", option]
    ssh.append(f"{env['ILO_USER']}@{env['ILO_HOST']}")
    latch_file = pathlib.Path(env.get("LATCH_FILE", "/tmp/latched"))
    latch_file.unlink(missing_ok=True)
    controller = Controller(ssh, parse_commands((config / "fans.conf").read_text()),
                            parse_limits((config / "limits.conf").read_text()), read_temperatures, latch_file)

    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    clock = 0
    interval = float(env.get("POLL_INTERVAL", "30"))
    while not stop.is_set():
        controller.step(clock)
        stop.wait(interval)
        clock += interval
    if controller.dirty:
        controller.reset()


if __name__ == "__main__":
    main()
