#!/usr/bin/env bash
# Tests build/ilo-fanctl/ilo_fanctl.py with stubbed `ssh` and `ipmitool`, and the invariants of its manifests.
# No BMC or cluster access.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

python3 -I -B "$ROOT/scripts/test/ilo_fanctl_test.py" "$ROOT"

kubectl kustomize "$ROOT/infra/system/ilo-fanctl" >"$TMP/out.yaml"
grep -qE 'image: ghcr.io/alxbl/ilo-fanctl(:[a-z]+)?@sha256:[0-9a-f]{64}$' "$TMP/out.yaml" || { echo "FAIL: digest pin"; exit 1; }
grep -q 'secretName: ilo-fanctl' "$TMP/out.yaml" || { echo "FAIL: key secret"; exit 1; }
grep -q 'kubernetes.io/hostname: tachyon.lan' "$TMP/out.yaml" || { echo "FAIL: node pin"; exit 1; }
grep -q 'type: Recreate' "$TMP/out.yaml" || { echo "FAIL: two controllers must never overlap"; exit 1; }
grep -qx 'system/ilo-fanctl' "$ROOT/scripts/secrets.list" || { echo "FAIL: secrets.list"; exit 1; }
# The secrets script prints the public key and nothing else on stdout, also when it creates the Secret.
mkdir "$TMP/bin"
cat >"$TMP/bin/kubectl" <<STUB
#!/usr/bin/env bash
case "\$*" in
  *"create secret"*) echo "secret/ilo-fanctl created" ;;
  *jsonpath*) printf 'ssh-rsa AAAA fanctl\n' | base64 ;;
  *) exit 1 ;;
esac
STUB
chmod +x "$TMP/bin/kubectl"
out=$(PATH="$TMP/bin:$PATH" bash "$ROOT/scripts/ilo-fanctl-secrets")
[[ $out == 'ssh-rsa AAAA fanctl' ]] || { echo "FAIL: ilo-fanctl-secrets stdout: $out"; exit 1; }
echo "ilo-fanctl: ok"
