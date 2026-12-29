#!/usr/bin/env bash
# BeeUndervolt-V100 one-command installer.
#   sudo ./install.sh
# Auto-detects V100 GPUs + vBIOS versions, installs the RAM-only undervolt
# boot service, the Linux boot guard + deadman, a runnable CLI, and a harder
# GPU stress/verify binary. Verifies deterministic hashes before/after and
# applies the undervolt now. Reboot-safe.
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

usage() {
  sed -n '2,9p' "$0"
  cat <<'EOF'
Options:
  --gpu0-offset N      VFE curve offset for GPU0 (default 200)
  --gpu1-offset N      VFE curve offset for GPU1+ (default 300)
  --gpu0-payload FILE  use explicit payload for GPU0 (own vBIOS)
  --gpu1-payload FILE  use explicit payload for GPU1 (own vBIOS)
  --stress-seconds S   hard stress duration after apply (default 30; 0=skip)
  --no-apply           install + enable permanent boot service, do not inject now
  --reset-stock-hashes overwrite saved stock reference hashes before apply
  --force              allow applying while GPU compute processes are running
  -y, --yes            non-interactive (currently default; reserved)
  --uninstall          disable the undervolt/guard services (reboot restores stock)
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --gpu0-offset) GPU0_OFFSET="$2"; shift 2 ;;
    --gpu1-offset) GPU1_OFFSET="$2"; shift 2 ;;
    --gpu0-payload) GPU0_PAYLOAD="$2"; shift 2 ;;
    --gpu1-payload) GPU1_PAYLOAD="$2"; shift 2 ;;
    --stress-seconds) STRESS_SECONDS="$2"; shift 2 ;;
    --no-apply) APPLY_NOW=0; shift ;;
    --reset-stock-hashes) RESET_STOCK=1; shift ;;
    --force) FORCE=1; shift ;;
    -y|--yes) ASSUME_YES=1; shift ;;
    --uninstall)
      if [ -x /usr/local/sbin/bee-undervolt ]; then
        exec /usr/local/sbin/bee-undervolt uninstall --yes
      fi
      for u in v100-deadman.timer v100-deadman.service v100-dual-health.service v100-dual-protection.service v100-vfe-undervolt.service; do
        systemctl disable --now "$u" 2>/dev/null || true
      done
      rm -f /etc/modprobe.d/zz-v100-vfe-undervolt.conf
      echo "Disabled BeeUndervolt services. Reboot to restore stock firmware/RAM state."
      exit 0 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 1 ;;
  esac
done

if [ "$(id -u)" != 0 ]; then
  echo "install.sh: run as root (sudo ./install.sh)" >&2
  exit 1
fi
for f in scripts/v100-vfe-undervolt.sh scripts/v100-vfe-undervolt.service scripts/v100-guard.py \
         scripts/v100-deadman.py scripts/v100-fan-max.sh scripts/bee-undervolt \
         scripts/undervolt.conf.example scripts/systemd/v100-dual-protection.service \
         scripts/systemd/v100-dual-health.service scripts/systemd/v100-deadman.service \
         scripts/systemd/v100-deadman.timer scripts/stress/bee_gpu_stress.cu \
         payloads/manifest.tsv; do
  [ -e "$REPO_DIR/$f" ] || { echo "missing repo file: $f" >&2; exit 1; }
done
command -v nvidia-smi >/dev/null || { echo "nvidia-smi not found; load NVIDIA driver first" >&2; exit 1; }
if ! /usr/bin/nvidia-smi -L >/dev/null 2>&1; then
  echo "no NVIDIA GPU visible; install driver first" >&2; exit 1
fi
if [ "$APPLY_NOW" = 1 ] && [ "$FORCE" != 1 ]; then
  busy=$(/usr/bin/nvidia-smi --query-compute-apps=pid,process_name --format=csv,noheader 2>/dev/null || true)
  if [ -n "$busy" ]; then
    echo "GPU compute processes are running:" >&2
    echo "$busy" >&2
    echo "Stop them first (or install with --no-apply / --force)." >&2
    exit 1
  fi
fi

echo "== BeeUndervolt-V100 installer =="
echo "repo: $REPO_DIR"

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
for u in v100-vfe-undervolt.service scripts/systemd/v100-dual-protection.service \
         scripts/systemd/v100-dual-health.service scripts/systemd/v100-deadman.service \
         scripts/systemd/v100-deadman.timer; do
  src="$REPO_DIR/$u"; [ -f "$src" ] || src="$REPO_DIR/scripts/systemd/$(basename "$u")"
  install -m 0644 "$src" "/etc/systemd/system/$(basename "$u")"
done

# 2) Build the hard stress/verify binary (needs nvcc; skip with warning if absent).
NVCC="$(command -v nvcc || true)"
[ -n "$NVCC" ] || { [ -x /usr/local/cuda/bin/nvcc ] && NVCC=/usr/local/cuda/bin/nvcc; }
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
  echo "WARNING: nvcc not found — verify/stress commands will be unavailable until CUDA toolkit is installed and install.sh re-run." >&2
fi

# 3) Auto-detect GPUs/vBIOS and write /etc/v100/undervolt.conf + payload copies.
echo "-- autoconfiguring payloads and /etc/v100/undervolt.conf"
AUTOCFG=(/usr/local/sbin/bee-undervolt autoconfig --payload-dir /etc/v100/bee-undervolt/payloads \
         --conf-template /etc/v100/undervolt.conf.example \
         --gpu0-offset "$GPU0_OFFSET" --gpu1-offset "$GPU1_OFFSET")
[ -n "$GPU0_PAYLOAD" ] && AUTOCFG+=(--gpu0-payload "$GPU0_PAYLOAD")
[ -n "$GPU1_PAYLOAD" ] && AUTOCFG+=(--gpu1-payload "$GPU1_PAYLOAD")
"${AUTOCFG[@]}"

# 4) Enable permanent boot services.
systemctl daemon-reload
systemctl enable v100-vfe-undervolt.service v100-dual-protection.service \
                 v100-dual-health.service v100-deadman.timer >/dev/null

if [ "$APPLY_NOW" != 1 ]; then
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

# 5) Record stock reference hashes BEFORE injecting (if available).
if [ "$STRESS_OK" = 1 ]; then
  if [ ! -f /etc/v100/bee-undervolt/stock_hashes.json ] || [ "$RESET_STOCK" = 1 ]; then
    echo "-- recording stock deterministic hashes"
    /usr/local/sbin/bee-undervolt verify --save-stock
  fi
fi

# 6) Apply RAM-only undervolt now and restart guard/deadman.
echo "-- applying RAM vBIOS undervolt now"
if [ "$FORCE" = 1 ]; then
  /usr/local/sbin/bee-undervolt apply --force
else
  /usr/local/sbin/bee-undervolt apply
fi

# 7) Verify after apply + run harder stress.
RC=0
if [ "$STRESS_OK" = 1 ]; then
  if ! /usr/local/sbin/bee-undervolt verify; then
    echo "ERROR: post-apply deterministic hash mismatch! Disabling boot undervolt; reboot to restore stock." >&2
    systemctl disable --now v100-vfe-undervolt.service v100-dual-health.service v100-deadman.timer v100-dual-protection.service 2>/dev/null || true
    exit 2
  fi
  if [ "${STRESS_SECONDS%.*}" -gt 0 ] 2>/dev/null || [ "$STRESS_SECONDS" != "0" ]; then
    echo "-- hard stress ${STRESS_SECONDS}s (mix + tensor-core + HBM phases)"
    if ! /usr/local/sbin/bee-undervolt stress --hard --seconds "$STRESS_SECONDS"; then
      echo "ERROR: stress test failed! Disabling boot undervolt; reboot to restore stock." >&2
      systemctl disable --now v100-vfe-undervolt.service v100-dual-health.service v100-deadman.timer v100-dual-protection.service 2>/dev/null || true
      exit 2
    fi
  fi
else
  echo "WARNING: hash verification/stress skipped (nvcc missing); install CUDA toolkit and re-run install.sh before trusting this setting." >&2
  RC=0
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
exit "$RC"
