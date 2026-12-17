#!/usr/bin/env python3
"""Prometheus exporter for the fan duty cycle of an HPE iLO, read in-band with `ipmitool sdr type Fan`.

freeipmi (ipmi_exporter) cannot decode the percent reading of the iLO fan sensors; ipmitool can.
Every scrape of /metrics reads the BMC once. Needs read/write access to /dev/ipmi0.
"""
import os
import re
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

# "Fan 1            | 35h | ok  |  7.1 | 6.27 percent, Transition to Running"
FAN = re.compile(r"^(Fan \d+)\s*\|\s*[0-9A-Fa-f]+h\s*\|\s*(\w+)\s*\|[^|]*\|\s*([0-9.]+) percent")
STATUS_OK = "ok"


def parse(text):
    """Returns [(name, status, ratio)] for every fan line in `ipmitool sdr type Fan` output; other lines are skipped."""
    fans = []
    for line in text.splitlines():
        m = FAN.match(line)
        if m:
            fans.append((m.group(1), m.group(2), float(m.group(3)) / 100))
    return fans


def read(timeout=20):
    """Runs ipmitool and returns its parsed fans. Raises on a non-zero exit, a timeout or when no fan is found."""
    out = subprocess.run(["ipmitool", "sdr", "type", "Fan"], capture_output=True, text=True, timeout=timeout, check=True).stdout
    fans = parse(out)
    if not fans:
        raise RuntimeError("no fan sensor in ipmitool output")
    return fans


def render(fans, up, duration):
    """Returns the Prometheus text exposition for the parsed fans (empty when the read failed)."""
    lines = [
        "# HELP ipmi_fans_up 1 if the fan sensors could be read from the BMC.",
        "# TYPE ipmi_fans_up gauge",
        f"ipmi_fans_up {int(up)}",
        "# HELP ipmi_fans_scrape_duration_seconds Time spent reading the BMC.",
        "# TYPE ipmi_fans_scrape_duration_seconds gauge",
        f"ipmi_fans_scrape_duration_seconds {duration:.3f}",
        "# HELP ipmi_fan_speed_ratio Fan duty cycle, 0 to 1.",
        "# TYPE ipmi_fan_speed_ratio gauge",
    ]
    lines += [f'ipmi_fan_speed_ratio{{name="{n}"}} {r:g}' for n, _, r in fans]
    lines += [
        "# HELP ipmi_fan_ok 1 if the BMC reports the fan sensor as ok.",
        "# TYPE ipmi_fan_ok gauge",
    ]
    lines += [f'ipmi_fan_ok{{name="{n}"}} {int(s == STATUS_OK)}' for n, s, _ in fans]
    return "\n".join(lines) + "\n"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        start = time.monotonic()
        try:
            fans, up = read(), True
        except Exception as e:  # report a failed read as up=0 rather than failing the scrape
            print(f"read failed: {e}", file=sys.stderr, flush=True)
            fans, up = [], False
        body = render(fans, up, time.monotonic() - start).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    host, _, port = os.environ.get("LISTEN", ":9291").rpartition(":")
    HTTPServer((host, int(port)), Handler).serve_forever()
