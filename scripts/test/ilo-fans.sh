#!/usr/bin/env bash
# Tests build/ilo-fans/ilo_fans.py: the parser against real `ipmitool sdr type Fan` output from tachyon, and the HTTP
# server against a stubbed ipmitool (success and failure). No BMC access.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
FIXTURE="$ROOT/scripts/test/fixtures/ipmitool-sdr-fan.txt"
TMP=$(mktemp -d)
trap 'kill "${PID:-}" 2>/dev/null || true; rm -rf "$TMP"' EXIT
mkdir "$TMP/bin"

python3 -I -B - "$ROOT/build/ilo-fans/ilo_fans.py" "$FIXTURE" <<'PY'
import importlib.util, sys

spec = importlib.util.spec_from_file_location("ilo_fans", sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

fans = m.parse(open(sys.argv[2]).read())
assert [f[0] for f in fans] == [f"Fan {i}" for i in range(1, 7)], fans  # the "Fans" summary line is not a fan
assert [round(f[2], 4) for f in fans] == [0.0627, 0.0627, 0.0627, 0.345, 0.4312, 0.4312]
assert all(f[1] == "ok" for f in fans)
assert m.parse("") == [] and m.parse("Fan 1 | 35h | ns | 7.1 | No Reading") == []

out = m.render(fans, True, 1.5)
assert 'ipmi_fan_speed_ratio{name="Fan 4"} 0.345' in out and "ipmi_fans_up 1" in out
assert 'ipmi_fan_ok{name="Fan 1"} 1' in out
down = m.render([], False, 0.2)
assert "ipmi_fans_up 0" in down and "ipmi_fan_speed_ratio{" not in down
bad = m.render([("Fan 1", "cr", 0.5)], True, 0)
assert 'ipmi_fan_ok{name="Fan 1"} 0' in bad
PY

# End to end: `ipmitool` is a stub on PATH.
PORT=$(python3 -I -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])')
cat >"$TMP/bin/ipmitool" <<STUB
#!/usr/bin/env bash
[[ "\$*" == "sdr type Fan" ]] || { echo "unexpected: \$*" >&2; exit 2; }
[[ -f "$TMP/fail" ]] && exit 1
cat "$FIXTURE"
STUB
chmod +x "$TMP/bin/ipmitool"
PATH="$TMP/bin:$PATH" LISTEN="127.0.0.1:$PORT" python3 -I -B "$ROOT/build/ilo-fans/ilo_fans.py" 2>"$TMP/err" &
PID=$!
for _ in $(seq 50); do curl -s "http://127.0.0.1:$PORT/metrics" >/dev/null 2>&1 && break; sleep 0.1; done

curl -sf "http://127.0.0.1:$PORT/metrics" >"$TMP/ok"
grep -qx 'ipmi_fans_up 1' "$TMP/ok" && grep -qx 'ipmi_fan_speed_ratio{name="Fan 5"} 0.4312' "$TMP/ok" || { cat "$TMP/ok"; echo "FAIL: success scrape"; exit 1; }
[[ $(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/other") == 404 ]] || { echo "FAIL: 404"; exit 1; }

touch "$TMP/fail"
[[ $(curl -s -o "$TMP/down" -w '%{http_code}' "http://127.0.0.1:$PORT/metrics") == 200 ]] || { echo "FAIL: failed read must still answer 200"; exit 1; }
grep -qx 'ipmi_fans_up 0' "$TMP/down" || { cat "$TMP/down"; echo "FAIL: up must be 0"; exit 1; }
grep -q 'read failed' "$TMP/err" || { echo "FAIL: failure not logged"; exit 1; }
echo "ilo-fans: ok"
