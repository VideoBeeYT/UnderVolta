#!/usr/bin/env bash
# UnderVolta one-command installer.
#   sudo ./install.sh
# Auto-detects V100 GPUs (1-4) + vBIOS versions, installs the RAM-only undervolt
# boot service, the Linux boot guard + deadman, a runnable CLI, and a harder
# GPU stress/verify binary. Verifies deterministic hashes before/after, applies
# the undervolt now, stress-tests it, and rolls back on any failure. Reboot-safe.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GPU0_OFFSET=200
GPU1_OFFSET=300
GPU0_PAYLOAD=""
GPU1_PAYLOAD=""
STRESS_SECONDS=30
APPLY_NOW=1
FORCE=0
RESET_STOCK=0
ASSUME_YES=0
UNINSTALL=0

usage() {
  cat <<'EOF'
Usage: sudo ./install.sh [options]

Installs UnderVolta permanently: files + CLI + stress verifier (needs nvcc),
auto-detects V100 GPUs/vBIOS and writes /etc/v100/undervolt.conf, enables the
RAM-only undervolt boot service and the guard/deadman, records stock reference
hashes, applies the undervolt now, then verifies + hard-stress tests it.

Options:
  --gpu0-offset N      VFE curve offset for GPU0 (default 200)
  --gpu1-offset N      VFE curve offset for GPU1+ (default 300)
  --gpu0-payload FILE  use explicit payload for GPU0 (own vBIOS)
  --gpu1-payload FILE  use explicit payload for GPU1 (own vBIOS)
  --stress-seconds S   hard stress duration after apply (default 30; 0=skip)
  --no-apply           install + enable permanent boot service, do not inject now
  --reset-stock-hashes overwrite saved stock reference hashes before apply
  --force              allow applying while GPU compute processes are running,
                       and allow install/apply without nvcc verification (risky)
  -y, --yes            non-interactive (currently default; reserved)
  --uninstall          disable all UnderVolta services (reboot restores stock)
  -h, --help           show this help
EOF
}

die() {
  echo "install.sh: $*" >&2
  exit 1
}

rollback_services() {
  echo "ERROR: $*" >&2
  echo "Disabling UnderVolta boot services; reboot to restore stock firmware/RAM state." >&2
  systemctl disable --now v100-deadman.timer v100-deadman.service \
    v100-dual-health.service v100-dual-protection.service v100-vfe-undervolt.service \
    >/dev/null 2>&1 || true
  exit 2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --gpu0-offset)
      [ $# -ge 2 ] || die "option $1 requires a value"
      [[ "$2" =~ ^[0-9]+$ ]] && [ "$2" -gt 0 ] || die "--gpu0-offset must be a positive integer MHz-equivalent offset (got '$2')"
      GPU0_OFFSET="$2"; shift 2 ;;
    --gpu1-offset)
      [ $# -ge 2 ] || die "option $1 requires a value"
      [[ "$2" =~ ^[0-9]+$ ]] && [ "$2" -gt 0 ] || die "--gpu1-offset must be a positive integer MHz-equivalent offset (got '$2')"
      GPU1_OFFSET="$2"; shift 2 ;;
    --gpu0-payload)
      [ $# -ge 2 ] || die "option $1 requires a value"
      GPU0_PAYLOAD="$2"; shift 2 ;;
    --gpu1-payload)
      [ $# -ge 2 ] || die "option $1 requires a value"
      GPU1_PAYLOAD="$2"; shift 2 ;;
    --stress-seconds)
      [ $# -ge 2 ] || die "option $1 requires a value"
      [[ "$2" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "--stress-seconds must be a non-negative number (got '$2')"
      STRESS_SECONDS="$2"; shift 2 ;;
    --no-apply) APPLY_NOW=0; shift ;;
    --reset-stock-hashes) RESET_STOCK=1; shift ;;
    --force) FORCE=1; shift ;;
    -y|--yes) ASSUME_YES=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "install.sh: unknown option: $1" >&2; usage >&2; exit 1 ;;
  esac
done

if [ "$(id -u)" != 0 ]; then
  die "run as root (sudo ./install.sh)"
fi

if [ "$UNINSTALL" = 1 ]; then
  rc=0
  if [ -x /usr/local/sbin/bee-undervolt ]; then
    /usr/local/sbin/bee-undervolt uninstall --yes || rc=1
  fi
  for u in v100-deadman.timer v100-deadman.service v100-dual-health.service \
           v100-dual-protection.service v100-vfe-undervolt.service; do
    if [ -e "/etc/systemd/system/$u" ] && command -v systemctl >/dev/null 2>&1; then
      if ! systemctl disable --now "$u" >/dev/null 2>&1; then
        echo "WARNING: failed to disable $u" >&2
        rc=1
      fi
    fi
  done
  if [ -e /etc/modprobe.d/zz-v100-vfe-undervolt.conf ]; then
    if ! rm -f /etc/modprobe.d/zz-v100-vfe-undervolt.conf; then
      echo "WARNING: failed to remove /etc/modprobe.d/zz-v100-vfe-undervolt.conf" >&2
      rc=1
    fi
  fi
  if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload >/dev/null 2>&1 || rc=1
  fi
  if [ "$rc" != 0 ]; then
    echo "WARNING: uninstall completed with errors (see above); inspect systemctl status/logs and retry." >&2
    exit 2
  fi
  echo "Disabled UnderVolta boot services (RAM undervolt + guard + deadman)."
  echo "The current boot may still use the RAM-only vBIOS override; reboot to restore stock."
  exit 0
fi

for f in scripts/v100-vfe-undervolt.sh scripts/v100-vfe-undervolt.service scripts/v100-guard.py \
         scripts/v100-deadman.py scripts/v100-fan-max.sh scripts/bee-undervolt \
         scripts/undervolt.conf.example scripts/systemd/v100-dual-protection.service \
         scripts/systemd/v100-dual-health.service scripts/systemd/v100-deadman.service \
         scripts/systemd/v100-deadman.timer scripts/stress/bee_gpu_stress.cu \
         payloads/manifest.tsv; do
  [ -e "$REPO_DIR/$f" ] || die "missing repo file: $f"
done

command -v systemctl >/dev/null || die "systemd (systemctl) not found; this installer needs systemd"
command -v python3 >/dev/null || die "python3 not found; install Python 3 first"
[ -x /usr/bin/python3 ] || die "/usr/bin/python3 not found (required by the systemd guard units)"
SMI="$(command -v nvidia-smi || true)"
[ -n "$SMI" ] || die "nvidia-smi not found; load the NVIDIA driver first"
if ! "$SMI" -L >/dev/null 2>&1; then
  die "no NVIDIA GPU visible; install/load the driver first"
fi
if [ "$APPLY_NOW" = 1 ] && [ "$FORCE" != 1 ]; then
  busy=$("$SMI" --query-compute-apps=pid,process_name --format=csv,noheader 2>/dev/null || true)
  if [ -n "$busy" ]; then
    echo "GPU compute processes are running:" >&2
    echo "$busy" >&2
    die "stop them first (or use --no-apply / --force)"
  fi
fi

echo "== UnderVolta installer =="
echo "repo: $REPO_DIR"

# 0) Read-only preflight BEFORE installing/copying anything: every GPU must
#    individually match a manifest payload for its exact vBIOS + requested
#    offset, or have an explicit payload. Unknown vBIOS fails closed here
#    without modifying config, payloads, services or any system state.
echo "-- preflight: checking each GPU vBIOS against payloads/manifest.tsv (read-only)"
if ! python3 - "$REPO_DIR" "$GPU0_OFFSET" "$GPU1_OFFSET" "$GPU0_PAYLOAD" "$GPU1_PAYLOAD" <<'PY'
import importlib.machinery
import importlib.util
import sys
from pathlib import Path

sys.dont_write_bytecode = True
repo = Path(sys.argv[1])
gpu0_off = int(sys.argv[2])
gpu1_off = int(sys.argv[3])
gpu0_pay = sys.argv[4]
gpu1_pay = sys.argv[5]
loader = importlib.machinery.SourceFileLoader("under_volta_bu", str(repo / "scripts" / "bee-undervolt"))
spec = importlib.util.spec_from_loader("under_volta_bu", loader)
mod = importlib.util.module_from_spec(spec)
loader.exec_module(mod)
try:
    gpus = mod.collect_gpus()
    if not gpus:
        raise mod.UndervoltError("no NVIDIA GPUs visible")
    manifest = mod.parse_manifest((repo / "payloads" / "manifest.tsv").read_text())
    if not manifest:
        raise mod.UndervoltError("payloads/manifest.tsv has no valid entries")
    plan = mod.plan_payloads(gpus, manifest, repo / "payloads",
                             gpu0_off, gpu1_off, gpu0_pay, gpu1_pay)
except mod.UndervoltError as err:
    print("preflight: " + str(err), file=sys.stderr)
    sys.exit(1)
except OSError as err:
    print("preflight: cannot read GPU/manifest data: %s" % err, file=sys.stderr)
    sys.exit(1)
print("preflight: all %d GPU(s) matched individually:" % len(plan))
for p in plan:
    print("  GPU%d %s vbios=%s offset=+%d <- %s (%s)" % (
        p["idx"], p["bdf"], p["vbios"], p["offset"], p["src"],
        "explicit payload" if p["explicit"] else "manifest payload"))
PY
then
  die "GPU vBIOS/payload preflight failed; nothing was installed or changed (see above). For an unknown vBIOS supply your own payload (--gpu0-payload/--gpu1-payload) or generate one per payloads/README.md."
fi

# 1) Install payloads, config template, scripts and units.
install -d /etc/v100 /etc/v100/bee-undervolt/payloads /usr/local/sbin /usr/local/libexec /usr/local/libexec/bee-undervolt
cp -f "$REPO_DIR"/payloads/* /etc/v100/bee-undervolt/payloads/
install -m 0644 "$REPO_DIR/scripts/undervolt.conf.example" /etc/v100/undervolt.conf.example
install -m 0755 "$REPO_DIR/scripts/v100-vfe-undervolt.sh" /usr/local/sbin/v100-vfe-undervolt.sh
install -m 0755 "$REPO_DIR/scripts/bee-undervolt" /usr/local/sbin/bee-undervolt
ln -sf /usr/local/sbin/bee-undervolt /usr/local/bin/bee-undervolt
install -m 0755 "$REPO_DIR/scripts/v100-guard.py" /usr/local/libexec/v100-guard.py
install -m 0755 "$REPO_DIR/scripts/v100-deadman.py" /usr/local/libexec/v100-deadman.py
install -m 0755 "$REPO_DIR/scripts/v100-fan-max.sh" /usr/local/libexec/v100-fan-max.sh
for u in scripts/v100-vfe-undervolt.service scripts/systemd/v100-dual-protection.service \
         scripts/systemd/v100-dual-health.service scripts/systemd/v100-deadman.service \
         scripts/systemd/v100-deadman.timer; do
  src="$REPO_DIR/$u"
  install -m 0644 "$src" "/etc/systemd/system/$(basename "$u")"
done

# 2) Build the hard stress/verify binary (needs nvcc; skip with warning if absent).
NVCC="$(command -v nvcc 2>/dev/null || true)"
if [ -z "$NVCC" ] && [ -x /usr/local/cuda/bin/nvcc ]; then
  NVCC=/usr/local/cuda/bin/nvcc
fi
STRESS_OK=0
if [ -n "$NVCC" ]; then
  echo "-- building bee_gpu_stress with $NVCC"
  if "$NVCC" -O3 -arch=sm_70 -o /usr/local/libexec/bee-undervolt/bee_gpu_stress \
      "$REPO_DIR/scripts/stress/bee_gpu_stress.cu" > /var/log/bee-undervolt-build.log 2>&1; then
    chmod 0755 /usr/local/libexec/bee-undervolt/bee_gpu_stress
    STRESS_OK=1
  else
    echo "WARNING: bee_gpu_stress build failed; see /var/log/bee-undervolt-build.log" >&2
    tail -20 /var/log/bee-undervolt-build.log >&2 || true
  fi
else
  echo "WARNING: nvcc not found - deterministic verification and stress test are unavailable." >&2
fi

# 3) Auto-detect GPUs/vBIOS and write /etc/v100/undervolt.conf + payload copies.
echo "-- autoconfiguring payloads and /etc/v100/undervolt.conf"
AUTOCFG=(/usr/local/sbin/bee-undervolt autoconfig --payload-dir /etc/v100/bee-undervolt/payloads \
         --conf-template /etc/v100/undervolt.conf.example \
         --gpu0-offset "$GPU0_OFFSET" --gpu1-offset "$GPU1_OFFSET")
if [ -n "$GPU0_PAYLOAD" ]; then
  AUTOCFG+=(--gpu0-payload "$GPU0_PAYLOAD")
fi
if [ -n "$GPU1_PAYLOAD" ]; then
  AUTOCFG+=(--gpu1-payload "$GPU1_PAYLOAD")
fi
if ! "${AUTOCFG[@]}"; then
  die "autoconfiguration failed (message above); nothing was applied or enabled"
fi

# 4) Enable permanent boot services. Do not enable the undervolt boot service
#    unless verification is available (nvcc built the stress/verify binary) or
#    the user explicitly forced an unverified install.
systemctl daemon-reload
if ! systemctl enable v100-dual-protection.service v100-dual-health.service \
     v100-deadman.timer >/dev/null; then
  die "systemctl enable of guard/deadman services failed"
fi
UNDERVOLT_ENABLED=0
if [ "$STRESS_OK" = 1 ] || [ "$FORCE" = 1 ]; then
  if ! systemctl enable v100-vfe-undervolt.service >/dev/null; then
    die "systemctl enable of v100-vfe-undervolt.service failed"
  fi
  UNDERVOLT_ENABLED=1
else
  echo "WARNING: nvcc is missing, so the payload cannot be hash-verified/stress-tested yet."
  echo "         Guard + deadman are installed/enabled, but the boot undervolt service is NOT enabled."
  echo "         Install the CUDA toolkit (nvcc) and re-run install.sh, or re-run with --force"
  echo "         to enable/apply without verification (not recommended)."
fi

if [ "$APPLY_NOW" != 1 ]; then
  if [ "$UNDERVOLT_ENABLED" = 1 ]; then
    cat <<'EOF'

Installed and enabled for next boot.
To apply now without rebooting:
  sudo bee-undervolt apply
Then verify + stress:
  sudo bee-undervolt verify
  sudo bee-undervolt stress --hard --seconds 300
EOF
    exit 0
  fi
  echo "Guard installed and enabled; undervolt NOT enabled until nvcc is available or --force is used." >&2
  exit 1
fi

if [ "$UNDERVOLT_ENABLED" != 1 ]; then
  echo "Guard installed and enabled; undervolt was NOT applied because verification is unavailable." >&2
  echo "Install CUDA toolkit (nvcc) and re-run install.sh, or re-run with --force to skip verification." >&2
  exit 1
fi

# 5) Record stock reference hashes BEFORE injecting (if available).
if [ "$STRESS_OK" = 1 ]; then
  if [ ! -f /etc/v100/bee-undervolt/stock_hashes.json ] || [ "$RESET_STOCK" = 1 ]; then
    echo "-- recording stock deterministic hashes"
    if ! /usr/local/sbin/bee-undervolt verify --save-stock; then
      rollback_services "failed to record stock reference hashes"
    fi
  fi
else
  echo "WARNING: skipping stock hash recording (nvcc unavailable; --force given)."
fi

# 6) Apply RAM-only undervolt now and restart guard/deadman.
echo "-- applying RAM vBIOS undervolt now"
if [ "$FORCE" = 1 ]; then
  if ! /usr/local/sbin/bee-undervolt apply --force; then
    rollback_services "payload injection/apply failed (see /var/log/v100-vfe-undervolt.log)"
  fi
else
  if ! /usr/local/sbin/bee-undervolt apply; then
    rollback_services "payload injection/apply failed (see /var/log/v100-vfe-undervolt.log)"
  fi
fi

# 7) Verify after apply + run harder stress.
if [ "$STRESS_OK" = 1 ]; then
  echo "-- verifying deterministic hashes (stock vs undervolt)"
  if ! /usr/local/sbin/bee-undervolt verify; then
    rollback_services "post-apply deterministic hash mismatch (offset too aggressive for this silicon)"
  fi
  if awk -v s="$STRESS_SECONDS" 'BEGIN { exit !(s + 0 > 0) }'; then
    echo "-- hard stress ${STRESS_SECONDS}s (mix + tensor-core + HBM phases)"
    if ! /usr/local/sbin/bee-undervolt stress --hard --seconds "$STRESS_SECONDS"; then
      rollback_services "hard stress test failed"
    fi
  else
    echo "-- skipping hard stress (--stress-seconds 0); run 'sudo bee-undervolt stress --hard --seconds 300' soon"
  fi
else
  echo "WARNING: verification/stress skipped (nvcc missing, --force given); install CUDA toolkit and re-run install.sh before trusting this setting." >&2
fi

echo
echo "== Installed + applied permanently =="
/usr/local/sbin/bee-undervolt status
cat <<'EOF'

Useful commands:
  sudo bee-undervolt status
  sudo bee-undervolt verify
  sudo bee-undervolt stress --hard --seconds 300
  sudo bee-undervolt emergency-clear
  sudo bee-undervolt uninstall --yes
Reboot restores stock firmware unless the boot service is enabled.
EOF
exit 0
