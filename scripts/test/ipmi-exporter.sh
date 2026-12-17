#!/usr/bin/env bash
# Renders infra/system/ipmi-exporter (ipmi_exporter and the ilo-fans fan exporter) and checks the settings that give them
# access to the BMC, pin them to tachyon and make Prometheus scrape them. No cluster access.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$ROOT"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
kubectl kustomize infra/system/ipmi-exporter >"$TMP/app.yaml"

python3 -I - "$TMP" "$ROOT" <<'PY'
import sys, yaml

tmp, root = sys.argv[1:3]
docs = [d for d in yaml.safe_load_all(open(f"{tmp}/app.yaml")) if d]
by = lambda kind: [d for d in docs if d["kind"] == kind]
one = lambda kind: (lambda l: l[0] if len(l) == 1 else sys.exit(f"FAIL: expected one {kind}, got {len(l)}"))([d for d in by(kind) if d["metadata"]["name"] != "ilo-fans"])

assert {d["metadata"]["namespace"] for d in docs} == {"monitoring"}

dep = one("Deployment")["spec"]
assert dep["strategy"]["type"] == "Recreate"  # one BMC reader at a time
pod = dep["template"]["spec"]
assert pod["nodeSelector"] == {"kubernetes.io/hostname": "tachyon.lan"}
(c,) = pod["containers"]
assert c["image"].startswith("quay.io/prometheuscommunity/ipmi-exporter@sha256:"), "image not pinned by digest"
assert c["securityContext"]["privileged"] is True and c["securityContext"]["runAsUser"] == 0  # /dev/ipmi0
assert "httpGet" not in c["readinessProbe"] | c["livenessProbe"], "an HTTP probe would read the BMC on every check"
assert "--config.file=/config/ipmi.yml" in c["args"]

# The mounted ConfigMap is the generated one and holds the module the exporter reads.
cm = one("ConfigMap")
vol = {v["name"]: v for v in pod["volumes"]}["config"]
assert vol["configMap"]["name"] == cm["metadata"]["name"]
mod = yaml.safe_load(cm["data"]["ipmi.yml"])["modules"]["default"]
assert set(mod["collectors"]) == {"ipmi", "dcmi", "chassis"}, "sel must stay off: the iLO event log is full"

# Service and ServiceMonitor agree on the selector and the port name; scrapes cannot overlap.
labels = dep["template"]["metadata"]["labels"]
svc = one("Service")["spec"]
assert svc["selector"] == labels and svc["ports"][0]["name"] == "http" and svc["ports"][0]["port"] == 9290
sm = one("ServiceMonitor")["spec"]
assert sm["selector"]["matchLabels"].items() <= one("Service")["metadata"]["labels"].items()
(ep,) = sm["endpoints"]
assert ep["port"] == "http"
secs = lambda s: int(s.rstrip("s"))
assert secs(ep["scrapeTimeout"]) < secs(ep["interval"]) and secs(ep["interval"]) >= 60

# ilo-fans is its own Deployment (a missing image must not take ipmi-exporter down), privileged for /dev/ipmi0, on the
# same node, and scraped on its own port.
by_name = lambda kind, name: [d for d in by(kind) if d["metadata"]["name"] == name][0]
fans = by_name("Deployment", "ilo-fans")["spec"]
fpod = fans["template"]["spec"]
assert fpod["nodeSelector"] == {"kubernetes.io/hostname": "tachyon.lan"} and fans["strategy"]["type"] == "Recreate"
(fc,) = fpod["containers"]
assert fc["image"].startswith("ghcr.io/alxbl/ilo-fans:") and fc["securityContext"]["privileged"] is True
assert "httpGet" not in fc["readinessProbe"] | fc["livenessProbe"]
fsvc = by_name("Service", "ilo-fans")["spec"]
assert fsvc["selector"] == fans["template"]["metadata"]["labels"]
assert fsvc["ports"][0]["name"] == "http" and fsvc["ports"][0]["port"] == fc["ports"][0]["containerPort"] == 9291
fsm = by_name("ServiceMonitor", "ilo-fans")["spec"]
assert fsm["selector"]["matchLabels"].items() <= by_name("Service", "ilo-fans")["metadata"]["labels"].items()
(fep,) = fsm["endpoints"]
assert fep["port"] == "http" and secs(fep["scrapeTimeout"]) < secs(fep["interval"]) and secs(fep["interval"]) >= 60

# The ArgoCD app points at this directory in the system project, in the namespace the manifests use.
app = yaml.safe_load(open(f"{root}/infra/system/catalog/templates/app-ipmi-exporter.yaml").read()
                     .replace("{{ .Values.spec.destination.server }}", "x").replace("{{ .Values.spec.source.repoURL }}", "x")
                     .replace("{{ .Values.spec.source.targetRevision }}", "x"))["spec"]
assert app["project"] == "system" and app["source"]["path"] == "infra/system/ipmi-exporter"
assert app["destination"]["namespace"] == "monitoring"
print("ipmi-exporter: ok")
PY
