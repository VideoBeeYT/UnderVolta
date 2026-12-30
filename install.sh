#!/usr/bin/env bash
# UnderVolta one-command installer (try-before-boot by default).
#   sudo ./install.sh
# Auto-detects 1-4 Tesla V100 / Tesla V100S GPUs + exact vBIOS versions, verifies a per-GPU
# payload source (generated locally from YOUR vBIOS dump, or an explicit
# payload; no firmware binaries are shipped), installs files, builds the
# stress/verify binary (needs nvcc), starts the guard/deadman transiently,
# records stock hashes, applies the RAM-only undervolt for THIS BOOT ONLY,
# then verifies + hard-stress tests it. Boot persistence stays DISABLED until
# you explicitly run with --persist (or `sudo bee-undervolt persist`) after a
# successful test. A reboot restores stock firmware.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Single uniform +100 floor for EVERY GPU: GPU numbering says nothing about silicon.
GPU0_OFFSET=100
GPU1_OFFSET=100
GPU0_OFFSET_SET=0
GPU1_OFFSET_SET=0
UNIFORM_OFFSET_SET=0
CALIBRATE=0
SOAK_SECONDS=""
MAX_OFFSET=""
GPU0_PAYLOAD=""
GPU1_PAYLOAD=""
GPU2_PAYLOAD=""
GPU3_PAYLOAD=""
GPU0_DUMP=""
GPU1_DUMP=""
GPU2_DUMP=""
GPU3_DUMP=""
STRESS_SECONDS=30
APPLY_NOW=1
FORCE=0
RESET_STOCK=0
ASSUME_YES=0
UNINSTALL=0
PERSIST=0
FAN_DISCOVER=0
FAN_MODE_FLAG=""
FAN_PWM_FLAG=""
BOOT_UNITS=(v100-vfe-undervolt.service v100-dual-protection.service v100-dual-health.service v100-deadman.timer)

usage() {
  cat <<'EOF'
Usage: sudo ./install.sh [options]

Default TRY-BEFORE-BOOT flow (current boot only):
  1. read-only preflight: every GPU needs a payload for its exact detected vBIOS:
     - generate locally from YOUR OWN vBIOS dump: --gpu0-dump FILE / --gpu1-dump FILE
       (also --gpu2-dump/--gpu3-dump; or place /etc/v100/gpuN_vbios_backup.rom), or
     - pass an explicit payload: --gpu0-payload FILE / --gpu1-payload FILE (up to GPU3).
     No modified NVIDIA firmware binaries are shipped in this repo. Unknown
     vBIOS / missing payload fails closed before any file or service changes.
     Dump your own vBIOS first (NVFlash save or Linux sysfs ROM read with the
     driver unloaded); check a dump with:
       python3 tools/build_vfe_payload.py --check-dump YOUR_DUMP.rom
     (the installer never unloads the driver to dump it for you).
  2. install files/units, build stress+verify binary (needs nvcc)
  3. autoconfig payloads + /etc/v100/undervolt.conf
  4. record stock hashes, apply RAM-only undervolt now (or run smart
     calibration with --calibrate), start guard/deadman transiently (NOT
     enabled at boot), verify + hard-stress test
  5. reboot restores stock; boot persistence stays OFF until you persist.

Supported GPUs: NVIDIA Tesla V100 (all form factors, GV100 sm_70) and Tesla
V100S (PCIe 32GB, GV100 sm_70). V100S is UNTESTED on the UnderVolta reference
rig: it has different vBIOS versions (no manifest hashes), so you must dump
your own V100S vBIOS and generate payloads from it. V100S defaults: 250 W stock
cap, SM clock lock skipped (never forced to 1380 MHz; stock boost ~1597 MHz),
HBM clocks never changed (V100 877 MHz / V100S 1107 MHz stay stock). V100
keeps 200 W cap + 1380,1380 SM lock. Mixed V100 + V100S rigs are supported
per card.

The default floor is ONE UNIFORM +100 for every GPU (GPU0=GPU1=GPU2=GPU3=100):
GPU numbering says nothing about silicon. Runtime offsets are per-GPU after
calibration or explicit overrides (e.g. reference rig: GPU0 +200 / GPU1 +100).
Matching a vBIOS does NOT mean an offset is safe for your card; start at the
+100 floor, verify + stress + soak, or let --calibrate search safely per GPU
(quick probes, power-plateau/fault stop, backoff margin, final soak). Explicit
overrides are allowed (--offset N for all GPUs, or --gpu0-offset/--gpu1-offset;
the reference rig's high values must be requested explicitly after
understanding the risk).

Options:
  --offset N           explicit uniform VFE offset for ALL GPUs (overrides default 100)
  --gpu0-offset N      explicit VFE offset for GPU0 (overrides default 100)
  --gpu1-offset N      explicit VFE offset for GPU1+ (overrides default 100)
  --calibrate          smart per-GPU offset search starting at the uniform +100
                       floor (runs `bee-undervolt calibrate` on this boot, then
                       final verify + hard stress). Updates chosen per-GPU
                       payloads in /etc/v100/undervolt.conf. Incompatible with
                       --offset/--gpu*-offset and --no-apply. Boot units stay
                       disabled unless --persist is also given.
  --soak-seconds S     (with --calibrate) final soak duration S seconds
  --max-offset N       (with --calibrate) maximum offset to try (default 250;
                       bee-undervolt calibrate also supports up to 500)
  --gpu0-dump FILE     generate GPU0 payload from your own full vBIOS dump
  --gpu1-dump FILE     generate GPU1 payload from your own full vBIOS dump
  --gpu2-dump FILE     generate GPU2 payload (3-4 GPU rigs; optional)
  --gpu3-dump FILE     generate GPU3 payload (4 GPU rigs; optional)
  --gpu0-payload FILE  use an explicit prebuilt payload for GPU0
  --gpu1-payload FILE  use an explicit prebuilt payload for GPU1
  --gpu2-payload FILE  use an explicit prebuilt payload for GPU2 (optional)
  --gpu3-payload FILE  use an explicit prebuilt payload for GPU3 (optional)
  --persist            after verify + stress SUCCEED, enable the 4 boot units
                       (otherwise try-only: reboot restores stock)
  --fan-mode MODE      normal fan speed: quiet (85% = PWM 217, default),
                       max (100% = PWM 255), or custom (uses FAN_PWM 0..255)
  --fan-pwm N          custom raw PWM 0..255 (217=85%, 255=100%); implies
                       --fan-mode custom if --fan-mode is omitted. Custom 0
                       is allowed but not recommended. Emergency/critical
                       guard paths ALWAYS force 255 (100%) regardless of mode.
  --fan-discover       run fan discovery (v100-fan-max.sh --discover) after
                       autoconfig and persist the detected fan mapping
  --stress-seconds S   hard stress duration after apply (default 30; 0=skip)
  --no-apply           install files/config + start guard transiently on stock;
                       do not apply undervolt now, do not enable boot units
  --reset-stock-hashes overwrite saved stock reference hashes before apply
  --force              allow applying while GPU compute processes are running,
                       and allow apply without nvcc verification (risky)
  -y, --yes            non-interactive (currently default; reserved)
  --uninstall          disable all UnderVolta services (reboot restores stock)
  -h, --help           show this help

After a successful try, persist later without reinstalling:
  sudo bee-undervolt persist
EOF
}

die() {
  echo "install.sh: $*" >&2
  exit 1
}

rollback_services() {
  echo "ERROR: $*" >&2
  echo "Disabling/stopping UnderVolta services; reboot to restore stock firmware/RAM state." >&2
  systemctl disable --now "${BOOT_UNITS[@]}" >/dev/null 2>&1 || true
  exit 2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --offset)
      [ $# -ge 2 ] || die "option $1 requires a value"
      [[ "$2" =~ ^[0-9]+$ ]] && [ "$2" -gt 0 ] || die "--offset must be a positive integer MHz-equivalent offset (got '$2')"
      GPU0_OFFSET="$2"; GPU1_OFFSET="$2"; UNIFORM_OFFSET_SET=1; shift 2 ;;
    --gpu0-offset)
      [ $# -ge 2 ] || die "option $1 requires a value"
      [[ "$2" =~ ^[0-9]+$ ]] && [ "$2" -gt 0 ] || die "--gpu0-offset must be a positive integer MHz-equivalent offset (got '$2')"
      GPU0_OFFSET="$2"; GPU0_OFFSET_SET=1; shift 2 ;;
    --gpu1-offset)
      [ $# -ge 2 ] || die "option $1 requires a value"
      [[ "$2" =~ ^[0-9]+$ ]] && [ "$2" -gt 0 ] || die "--gpu1-offset must be a positive integer MHz-equivalent offset (got '$2')"
      GPU1_OFFSET="$2"; GPU1_OFFSET_SET=1; shift 2 ;;
    --calibrate) CALIBRATE=1; shift ;;
    --soak-seconds)
      [ $# -ge 2 ] || die "option $1 requires a value"
      [[ "$2" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "--soak-seconds must be a non-negative number (got '$2')"
      SOAK_SECONDS="$2"; shift 2 ;;
    --max-offset)
      [ $# -ge 2 ] || die "option $1 requires a value"
      [[ "$2" =~ ^[0-9]+$ ]] && [ "$2" -gt 0 ] || die "--max-offset must be a positive integer MHz-equivalent offset (got '$2')"
      MAX_OFFSET="$2"; shift 2 ;;
    --gpu0-payload)
      [ $# -ge 2 ] || die "option $1 requires a value"
      GPU0_PAYLOAD="$2"; shift 2 ;;
    --gpu1-payload)
      [ $# -ge 2 ] || die "option $1 requires a value"
      GPU1_PAYLOAD="$2"; shift 2 ;;
    --gpu2-payload)
      [ $# -ge 2 ] || die "option $1 requires a value"
      GPU2_PAYLOAD="$2"; shift 2 ;;
    --gpu3-payload)
      [ $# -ge 2 ] || die "option $1 requires a value"
      GPU3_PAYLOAD="$2"; shift 2 ;;
    --gpu0-dump)
      [ $# -ge 2 ] || die "option $1 requires a value"
      GPU0_DUMP="$2"; shift 2 ;;
    --gpu1-dump)
      [ $# -ge 2 ] || die "option $1 requires a value"
      GPU1_DUMP="$2"; shift 2 ;;
    --gpu2-dump)
      [ $# -ge 2 ] || die "option $1 requires a value"
      GPU2_DUMP="$2"; shift 2 ;;
    --gpu3-dump)
      [ $# -ge 2 ] || die "option $1 requires a value"
      GPU3_DUMP="$2"; shift 2 ;;
    --persist) PERSIST=1; shift ;;
    --fan-mode)
      [ $# -ge 2 ] || die "option $1 requires a value"
      FAN_MODE_FLAG="${2,,}"
      case "$FAN_MODE_FLAG" in
        quiet|max|custom) ;;
        *) die "--fan-mode must be quiet, max, or custom (got '$2')" ;;
      esac
      shift 2 ;;
    --fan-pwm)
      [ $# -ge 2 ] || die "option $1 requires a value"
      [[ "$2" =~ ^[0-9]+$ ]] && [ "${#2}" -le 3 ] || die "--fan-pwm must be an integer 0..255 (got '$2')"
      FAN_PWM_FLAG="$((10#$2))"
      if [ "$FAN_PWM_FLAG" -lt 0 ] || [ "$FAN_PWM_FLAG" -gt 255 ]; then
        die "--fan-pwm must be an integer 0..255 (got '$2')"
      fi
      shift 2 ;;
    --fan-discover) FAN_DISCOVER=1; shift ;;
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

for i in 0 1 2 3; do
  pv="GPU${i}_PAYLOAD"; dv="GPU${i}_DUMP"
  if [ -n "${!pv}" ] && [ -n "${!dv}" ]; then
    die "use either --gpu${i}-payload or --gpu${i}-dump for GPU${i}, not both"
  fi
done
if [ -n "$FAN_PWM_FLAG" ] && [ -z "$FAN_MODE_FLAG" ]; then
  FAN_MODE_FLAG="custom"
  echo "NOTE: --fan-pwm given without --fan-mode; selecting FAN_MODE=custom (PWM ${FAN_PWM_FLAG}/255)."
fi
if [ -n "$FAN_PWM_FLAG" ] && [ -n "$FAN_MODE_FLAG" ] && [ "$FAN_MODE_FLAG" != "custom" ]; then
  echo "WARNING: FAN_PWM is only used with FAN_MODE=custom; FAN_MODE=${FAN_MODE_FLAG} overrides FAN_PWM=${FAN_PWM_FLAG}." >&2
fi
if [ "$FAN_MODE_FLAG" = "custom" ] && [ -n "$FAN_PWM_FLAG" ] && [ "$FAN_PWM_FLAG" = "0" ]; then
  echo "WARNING: --fan-pwm 0 with FAN_MODE=custom leaves fans off during normal operation (not recommended); emergency/critical guard paths still force 255/255." >&2
fi
if [ "$APPLY_NOW" != 1 ] && [ "$PERSIST" = 1 ]; then
  die "--persist requires applying and verifying now (cannot combine with --no-apply); use 'sudo bee-undervolt persist' after a successful try"
fi
if [ "$CALIBRATE" != 1 ]; then
  if [ -n "$SOAK_SECONDS" ]; then
    die "--soak-seconds requires --calibrate"
  fi
  if [ -n "$MAX_OFFSET" ]; then
    die "--max-offset requires --calibrate"
  fi
else
  if [ "$UNIFORM_OFFSET_SET" = 1 ] || [ "$GPU0_OFFSET_SET" = 1 ] || [ "$GPU1_OFFSET_SET" = 1 ]; then
    die "--calibrate chooses offsets automatically; do not combine it with --offset/--gpu0-offset/--gpu1-offset"
  fi
  if [ "$APPLY_NOW" != 1 ]; then
    die "--calibrate applies and tests on the current boot; cannot combine with --no-apply"
  fi
  if [ -n "$MAX_OFFSET" ] && [ "$MAX_OFFSET" -lt 100 ]; then
    die "--max-offset must be >= 100 (the uniform calibration floor)"
  fi
  if [ -n "$MAX_OFFSET" ] && [ "$MAX_OFFSET" -gt 500 ]; then
    die "--max-offset must be <= 500 (bee-undervolt calibrate hard maximum)"
  fi
  for i in 0 1 2 3; do
    pv="GPU${i}_PAYLOAD"
    if [ -n "${!pv}" ]; then
      die "--calibrate generates payloads for each offset from your OWN vBIOS dump; use --gpu${i}-dump (or /etc/v100/gpu${i}_vbios_backup.rom), not --gpu${i}-payload"
    fi
  done
fi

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
        # Static oneshot units (v100-deadman.service) have no [Install] section;
        # disable may report an error even though stop succeeded. Only fail if
        # the unit is still active or enabled.
        systemctl stop "$u" >/dev/null 2>&1 || true
        if systemctl is-active --quiet "$u" 2>/dev/null || \
           systemctl is-enabled --quiet "$u" 2>/dev/null; then
          echo "WARNING: failed to disable/stop $u" >&2
          rc=1
        fi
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
echo "mode: $([ "$PERSIST" = 1 ] && echo 'TRY + PERSIST on success' || echo 'TRY ONLY (current boot; reboot restores stock)')"

TMPGEN="$(mktemp -d "${TMPDIR:-/tmp}/undervolta.XXXXXX")" || die "mktemp failed"
cleanup_tmp() { rm -rf "$TMPGEN"; }
trap cleanup_tmp EXIT

# 0) Read-only preflight BEFORE installing/copying anything: every GPU must
#    individually have a payload for its exact detected vBIOS + requested
#    offset. Payloads come from the user's own vBIOS dump (generated locally)
#    or explicit payload files; no firmware binaries are shipped. Unknown
#    vBIOS / missing payload fails closed without modifying system state.
echo "-- preflight: checking each GPU vBIOS + payload source (read-only; dumps generated into temp dir)"
if ! python3 - "$REPO_DIR" "$GPU0_OFFSET" "$GPU1_OFFSET" \
      "$GPU0_PAYLOAD" "$GPU1_PAYLOAD" "$GPU2_PAYLOAD" "$GPU3_PAYLOAD" \
      "$GPU0_DUMP" "$GPU1_DUMP" "$GPU2_DUMP" "$GPU3_DUMP" \
      "$TMPGEN" "$TMPGEN/payloads.env" "$CALIBRATE" <<'PY'
import hashlib
import importlib.machinery
import importlib.util
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True


def gpu_model(name):
    """Return 'V100S', 'V100', or None (unsupported). V100S is checked first."""
    n = str(name or "").upper()
    if re.search(r"(?<![0-9A-Z])V100S(?![0-9A-Z])", n):
        return "V100S"
    if re.search(r"(?<![0-9A-Z])V100(?![0-9A-Z])", n):
        return "V100"
    return None

repo = Path(sys.argv[1])
gpu0_off = int(sys.argv[2])
gpu1_off = int(sys.argv[3])
pays = {i: sys.argv[4 + i] for i in range(4)}
dumps_arg = {i: sys.argv[8 + i] for i in range(4)}
tmpdir = Path(sys.argv[12])
env_file = Path(sys.argv[13])
require_dumps = (sys.argv[14] == "1")
loader = importlib.machinery.SourceFileLoader("under_volta_bu", str(repo / "scripts" / "bee-undervolt"))
spec = importlib.util.spec_from_loader("under_volta_bu", loader)
mod = importlib.util.module_from_spec(spec)
loader.exec_module(mod)

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

resolved = dict(pays)
has_v100s = False
model_by_idx = {}
try:
    gpus = mod.collect_gpus()
    if not gpus:
        raise mod.UndervoltError("no NVIDIA GPUs visible")
    manifest = mod.parse_manifest((repo / "payloads" / "manifest.tsv").read_text())
    if not manifest:
        raise mod.UndervoltError("payloads/manifest.tsv has no valid entries")
    ordered = sorted(gpus, key=lambda x: int(x["index"]))
    if len(ordered) > 4:
        raise mod.UndervoltError("found %d GPUs; only 1-4 GPUs are supported" % len(ordered))
    idxs = [int(g["index"]) for g in ordered]
    if idxs != list(range(len(ordered))):
        raise mod.UndervoltError("GPU indices are not contiguous from 0: %s" % ", ".join(str(i) for i in idxs))
    for g in ordered:
        model = gpu_model(g.get("name"))
        if model is None:
            raise mod.UndervoltError(
                "GPU%s is %r, not a supported GPU; supported: NVIDIA Tesla V100 / Tesla V100S (sm_70)"
                % (g.get("index"), g.get("name")))
        model_by_idx[int(g["index"])] = model
        if model == "V100S":
            has_v100s = True
    by_idx = {int(g["index"]): g for g in ordered}
    gen = repo / "tools" / "build_vfe_payload.py"
    given_dump = dict(dumps_arg)
    for idx in range(4):
        if idx not in by_idx:
            if given_dump[idx]:
                raise mod.UndervoltError("--gpu%d-dump given but no GPU%d was detected" % (idx, idx))
            continue
        if resolved[idx]:
            if not Path(resolved[idx]).expanduser().is_file():
                raise mod.UndervoltError(
                    "explicit payload for GPU%d not found: %s. Generate one from your OWN vBIOS dump with "
                    "tools/build_vfe_payload.py --dump YOUR_DUMP.rom --vbios %s --offset %d --output FILE, "
                    "or pass --gpu%d-dump YOUR_DUMP.rom" % (idx, resolved[idx], by_idx[idx].get("vbios_version", ""),
                                                           (gpu0_off if idx == 0 else gpu1_off), idx))
            resolved[idx] = str(Path(resolved[idx]).expanduser().resolve())
            continue
        dump = given_dump[idx]
        if not dump:
            auto = Path("/etc/v100/gpu%d_vbios_backup.rom" % idx)
            if auto.is_file():
                dump = str(auto)
                print("preflight: using auto-detected vBIOS dump for GPU%d: %s" % (idx, auto))
        if not dump:
            if require_dumps:
                raise mod.UndervoltError(
                    "--calibrate requires your OWN full vBIOS dump for GPU%d: pass --gpu%d-dump FILE or "
                    "place /etc/v100/gpu%d_vbios_backup.rom.\n"
                    "Back up your own vBIOS first (NVFlash --save FILE or /sys/bus/pci/devices/<BDF>/rom "
                    "with the NVIDIA driver unloaded), then validate it with:\n"
                    "  python3 tools/build_vfe_payload.py --check-dump YOUR_DUMP.rom\n"
                    "Calibration generates candidate payloads per offset from your dump; it cannot use "
                    "another card's dump or a prebuilt payload." % (idx, idx, idx))
            continue
        dp = Path(dump).expanduser()
        if not dp.is_file():
            raise mod.UndervoltError(
                "vBIOS dump for GPU%d not found or not a regular file: %s.\n"
                "Back up YOUR OWN vBIOS first: NVFlash save (e.g. nvflash --save FILE), or read "
                "/sys/bus/pci/devices/<BDF>/rom with the NVIDIA driver unloaded (never done automatically "
                "by this installer; see docs/TROUBLESHOOTING.md). Then check it with:\n"
                "  python3 tools/build_vfe_payload.py --check-dump %s\n"
                "and pass --gpu%d-dump FILE (or copy it to /etc/v100/gpu%d_vbios_backup.rom). Never reuse "
                "another card's dump or payload." % (idx, dp, dp, idx, idx))
        if dp.stat().st_size <= 0:
            raise mod.UndervoltError(
                "vBIOS dump for GPU%d is empty: %s. Dump your own vBIOS again (NVFlash --save FILE, or "
                "/sys/bus/pci/devices/<BDF>/rom with driver unloaded) and check it with "
                "python3 tools/build_vfe_payload.py --check-dump FILE." % (idx, dp))
        if not gen.is_file():
            raise mod.UndervoltError(
                "payload generator missing: %s (needed for --gpu%d-dump). Restore tools/build_vfe_payload.py "
                "in the UnderVolta repo." % (gen, idx))
        g = by_idx[idx]
        vbios = str(g.get("vbios_version", "")).strip()
        offset = gpu0_off if idx == 0 else gpu1_off
        out = tmpdir / ("gpu%d_vfe_plus%d.bin" % (idx, offset))
        try:
            if out.exists():
                out.unlink()
        except OSError:
            pass
        cmd = [sys.executable, str(gen), "--dump", str(dp), "--vbios", vbios,
               "--offset", str(offset), "--output", str(out)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0 or not out.is_file() or out.stat().st_size <= 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise mod.UndervoltError(
                "payload generation failed for GPU%d (detected vBIOS %s, offset +%d, dump %s):\n%s\n"
                "Check the dump first: python3 tools/build_vfe_payload.py --check-dump %s\n"
                "Dump must be YOUR OWN full VBIOS for this exact card/vBIOS; never reuse another card's dump or payload."
                % (idx, vbios, offset, dp, detail[-800:] or "generator returned %d" % proc.returncode, dp))
        resolved[idx] = str(out.resolve())
        got_sha = sha256_file(out)
        choice = mod.match_payload(manifest, vbios, offset, idx)
        if choice is not None:
            fname, exp_sha, exp_size = choice
            if exp_size and out.stat().st_size != int(exp_size):
                raise mod.UndervoltError(
                    "generated payload size mismatch for GPU%d vBIOS %s +%d: got %d, manifest %s expects %s; refusing"
                    % (idx, vbios, offset, out.stat().st_size, fname, exp_size))
            if exp_sha and got_sha.lower() != str(exp_sha).lower():
                raise mod.UndervoltError(
                    "generated payload SHA256 mismatch for GPU%d vBIOS %s +%d: got %s, manifest %s expects %s; refusing"
                    % (idx, vbios, offset, got_sha, fname, exp_sha))
            print("preflight: generated GPU%d payload matches manifest reference %s" % (idx, fname))
        else:
            print("preflight: generated GPU%d payload from your dump (no manifest reference for this offset)" % idx)
        print("  GPU%d [%s] vBIOS=%s offset=+%d dump=%s bytes=%d sha256=%s"
              % (idx, model_by_idx.get(idx, "?"), vbios, offset, dp, out.stat().st_size, got_sha))
    plan = mod.plan_payloads(gpus, manifest, repo / "payloads",
                             gpu0_off, gpu1_off,
                             resolved.get(0, ""), resolved.get(1, ""),
                             resolved.get(2, ""), resolved.get(3, ""))
except mod.UndervoltError as err:
    print("preflight: " + str(err), file=sys.stderr)
    if "no payload" in str(err) or "manifest payload missing" in str(err):
        print("preflight: no payload is available for every detected GPU. UnderVolta does not "
              "ship firmware binaries. Provide your own full vBIOS dump with "
              "--gpu0-dump/--gpu1-dump (also gpu2/3; or place /etc/v100/gpuN_vbios_backup.rom), "
              "or pass --gpuN-payload FILE.\n"
              "To get your own dump: NVFlash --save FILE, or read /sys/bus/pci/devices/<BDF>/rom "
              "with the NVIDIA driver unloaded; then validate with\n"
              "  python3 tools/build_vfe_payload.py --check-dump YOUR_DUMP.rom\n"
              "Never reuse another card's firmware dump or payload.", file=sys.stderr)
    sys.exit(1)
except OSError as err:
    print("preflight: cannot read GPU/manifest data: %s" % err, file=sys.stderr)
    sys.exit(1)
print("preflight: all %d GPU(s) matched individually:" % len(plan))
for p in plan:
    print("  GPU%d %s [%s] vbios=%s offset=+%d <- %s (%s)" % (
        p["idx"], p["bdf"], model_by_idx.get(p["idx"], "?"), p["vbios"], p["offset"], p["src"],
        "explicit payload" if p["explicit"] else "manifest payload"))
with open(env_file, "w") as fh:
    for i in range(4):
        fh.write("PF_GPU%d_PAYLOAD=%s\n" % (i, shlex.quote(resolved.get(i) or "")))
    fh.write("PF_HAS_V100S=%d\n" % (1 if has_v100s else 0))
PY
then
  die "GPU vBIOS/payload preflight failed; nothing was installed or changed (see above)"
fi
# shellcheck disable=SC1090
. "$TMPGEN/payloads.env"
PF_GPU0_PAYLOAD=${PF_GPU0_PAYLOAD:-}
PF_GPU1_PAYLOAD=${PF_GPU1_PAYLOAD:-}
PF_GPU2_PAYLOAD=${PF_GPU2_PAYLOAD:-}
PF_GPU3_PAYLOAD=${PF_GPU3_PAYLOAD:-}
PF_HAS_V100S=${PF_HAS_V100S:-0}

if [ "$PF_HAS_V100S" = 1 ]; then
  echo "NOTE: Tesla V100S detected. V100S support is UNTESTED on the UnderVolta reference rig; V100S has different vBIOS versions and no manifest rows, so you must use your own V100S vBIOS dump/payload. V100S per-model defaults: POWER_CAP_W=250 (stock TDP), SM_CLOCK_LOCK=skip (never forced to 1380 MHz; stock boost ~1597 MHz), HBM clocks never changed (1107 MHz stock). Start at the uniform +100 floor (or --calibrate), then verify + stress + soak; treat +100 as a floor, not a guarantee."
fi

if [ "$CALIBRATE" = 1 ]; then
  echo "NOTE: smart calibration will search per-GPU offsets starting at the uniform +100 floor; a matching vBIOS does NOT guarantee any offset is safe (silicon variation)."
else
  echo "NOTE: requested offsets GPU0=+${GPU0_OFFSET}, GPU1+=+${GPU1_OFFSET} (default floor is ONE UNIFORM +100 for every GPU; GPU numbering says nothing about silicon; runtime offsets are per-GPU after calibration/overrides, e.g. reference rig GPU0 +200 / GPU1 +100). A matching vBIOS does NOT mean an offset is safe: verify + stress + soak, or use --calibrate for a smart per-GPU search. High reference values must be explicit and are not guaranteed."
fi

# 1) Install payload manifest (metadata/hashes only), config template, scripts and units.
install -d /etc/v100 /etc/v100/bee-undervolt/payloads /usr/local/sbin /usr/local/libexec /usr/local/libexec/bee-undervolt
install -m 0644 "$REPO_DIR/payloads/manifest.tsv" /etc/v100/bee-undervolt/payloads/manifest.tsv
install -m 0644 "$REPO_DIR/scripts/undervolt.conf.example" /etc/v100/undervolt.conf.example
install -m 0755 "$REPO_DIR/scripts/v100-vfe-undervolt.sh" /usr/local/sbin/v100-vfe-undervolt.sh
install -m 0755 "$REPO_DIR/scripts/bee-undervolt" /usr/local/sbin/bee-undervolt
ln -sf /usr/local/sbin/bee-undervolt /usr/local/bin/bee-undervolt
install -m 0755 "$REPO_DIR/scripts/v100-guard.py" /usr/local/libexec/v100-guard.py
install -m 0755 "$REPO_DIR/scripts/v100-deadman.py" /usr/local/libexec/v100-deadman.py
install -m 0755 "$REPO_DIR/scripts/v100-fan-max.sh" /usr/local/libexec/v100-fan-max.sh
if [ -f "$REPO_DIR/tools/build_vfe_payload.py" ]; then
  install -m 0755 "$REPO_DIR/tools/build_vfe_payload.py" /usr/local/libexec/bee-undervolt/build_vfe_payload.py
fi
# Keep the user's own dumps under /etc/v100 (root-only) so later re-runs and
# autoconfig can auto-detect them without re-supplying paths. Preflight already
# validated them; nothing is copied on preflight failure.
for i in 0 1 2 3; do
  dv="GPU${i}_DUMP"; d="${!dv:-}"
  dest="/etc/v100/gpu${i}_vbios_backup.rom"
  if [ -n "$d" ] && [ -f "$d" ]; then
    src_real=$(readlink -f "$d" 2>/dev/null || echo "$d")
    if [ "$src_real" != "$dest" ]; then
      install -m 0600 "$d" "$dest"
    fi
  fi
done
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
if [ "$CALIBRATE" = 1 ] && [ "$STRESS_OK" != 1 ]; then
  die "--calibrate requires the nvcc-built stress/verify binary; install the CUDA toolkit and retry (calibration cannot be combined with unverified --force apply). Nothing was applied and no boot unit was enabled."
fi

# 3) Auto-detect GPUs/vBIOS and write /etc/v100/undervolt.conf + payload copies.
echo "-- autoconfiguring payloads and /etc/v100/undervolt.conf"
AUTOCFG=(/usr/local/sbin/bee-undervolt autoconfig --payload-dir /etc/v100/bee-undervolt/payloads \
         --conf-template /etc/v100/undervolt.conf.example \
         --gpu0-offset "$GPU0_OFFSET" --gpu1-offset "$GPU1_OFFSET")
for i in 0 1 2 3; do
  pv="PF_GPU${i}_PAYLOAD"; p="${!pv:-}"
  if [ -n "$p" ]; then AUTOCFG+=("--gpu${i}-payload" "$p"); fi
done
if ! "${AUTOCFG[@]}"; then
  die "autoconfiguration failed (message above); nothing was applied or enabled"
fi

# Apply --fan-mode / --fan-pwm choices to /etc/v100/undervolt.conf (defaults
# quiet/217 already come from the template). Emergency/critical guard paths
# always force 255 regardless of this normal-operation mode.
if [ -n "$FAN_MODE_FLAG" ] || [ -n "$FAN_PWM_FLAG" ]; then
  FAN_CONF_UPDATES=()
  if [ -n "$FAN_MODE_FLAG" ]; then FAN_CONF_UPDATES+=("FAN_MODE=$FAN_MODE_FLAG"); fi
  if [ -n "$FAN_PWM_FLAG" ]; then FAN_CONF_UPDATES+=("FAN_PWM=$FAN_PWM_FLAG"); fi
  if ! python3 - /etc/v100/undervolt.conf "${FAN_CONF_UPDATES[@]}" <<'PY'
import os
import sys

path = sys.argv[1]
updates = dict(a.split("=", 1) for a in sys.argv[2:])
with open(path, "r", encoding="utf-8", errors="replace") as fh:
    lines = fh.read().splitlines()
for key, val in updates.items():
    prefix = key + "="
    found = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(prefix):
            lines[i] = prefix + val
            found = True
    if not found:
        lines.append(prefix + val)
tmp = path + ".tmp.fan"
with open(tmp, "w", encoding="utf-8") as fh:
    fh.write("\n".join(lines) + "\n")
os.chmod(tmp, 0o644)
os.replace(tmp, path)
PY
  then
    die "failed to write selected fan mode/PWM to /etc/v100/undervolt.conf"
  fi
  echo "-- fan configuration written: ${FAN_CONF_UPDATES[*]} (emergency/critical always 255)"
fi

systemctl daemon-reload
# Try-before-boot: never leave persistent boot symlinks behind unless --persist
# succeeds after verify+stress. Disable any from an earlier install first.
systemctl disable "${BOOT_UNITS[@]}" >/dev/null 2>&1 || true

if [ "$FAN_DISCOVER" = 1 ]; then
  echo "-- fan discovery (safe PWM/RPM probe; persists FAN_PATH/FAN_PWM_CHANNELS)"
  if ! /usr/local/libexec/v100-fan-max.sh --discover; then
    echo "WARNING: fan discovery failed; continuing with FAN_PATH=auto (guard will skip fan control if no Fintek F71889A/f71882fg controller is found)." >&2
  fi
fi

start_guard_transient() {
  # Guard/deadman are safe on stock too; they run NOW but are not enabled at boot.
  if ! systemctl start v100-dual-protection.service v100-dual-health.service v100-deadman.timer >/dev/null 2>&1; then
    echo "WARNING: guard/deadman transient start failed; check: systemctl status v100-dual-protection v100-dual-health --no-pager" >&2
    return 1
  fi
  return 0
}

UNDERVOLT_ALLOWED=0
if [ "$STRESS_OK" = 1 ] || [ "$FORCE" = 1 ]; then
  UNDERVOLT_ALLOWED=1
fi

if [ "$APPLY_NOW" != 1 ]; then
  echo "-- --no-apply: files + config installed; starting guard/deadman transiently on stock (boot persistence stays OFF)"
  start_guard_transient || true
  if [ "$STRESS_OK" != 1 ]; then
    echo "WARNING: nvcc is missing, so verification/stress cannot run yet." >&2
  fi
  cat <<'EOF'

Installed (TRY/current-boot only; nothing was applied and no boot unit was enabled).
To test the RAM undervolt now (this boot only):
  sudo bee-undervolt apply
  sudo bee-undervolt verify
  sudo bee-undervolt stress --hard --seconds 600
If verify + stress pass and you accept the risk:
  sudo bee-undervolt persist
Reboot restores stock firmware.
EOF
  exit 0
fi

if [ "$UNDERVOLT_ALLOWED" != 1 ]; then
  echo "-- nvcc missing: guard/deadman installed and started transiently on stock; undervolt NOT applied and NOT persisted." >&2
  start_guard_transient || true
  echo "Install the CUDA toolkit (nvcc) and re-run install.sh, or re-run with --force to skip hash verification/stress (not recommended)." >&2
  exit 1
fi

# 4) Record stock reference hashes BEFORE injecting (if verification available).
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

# 5) Apply RAM-only undervolt NOW for the current boot (starts guard/deadman transiently),
#    or run smart per-GPU calibration before final verify+stress.
if [ "$CALIBRATE" = 1 ]; then
  echo "-- smart calibration: per-GPU offset search from uniform +100 floor (current boot only; boot persistence stays OFF unless --persist)"
  CAL_ARGS=(/usr/local/sbin/bee-undervolt calibrate)
  if [ -n "$SOAK_SECONDS" ]; then CAL_ARGS+=(--soak-seconds "$SOAK_SECONDS"); fi
  if [ -n "$MAX_OFFSET" ]; then CAL_ARGS+=(--max-offset "$MAX_OFFSET"); fi
  if ! "${CAL_ARGS[@]}"; then
    rollback_services "smart calibration failed (see messages above; no boot unit was enabled)"
  fi
  echo "-- calibration finished; chosen per-GPU payloads/offsets are persisted in /etc/v100/undervolt.conf"
  /usr/local/sbin/bee-undervolt status || true
else
  echo "-- applying RAM vBIOS undervolt now (uniform/requested offsets GPU0=+${GPU0_OFFSET}, GPU1+=+${GPU1_OFFSET}; current boot only; boot persistence stays OFF unless --persist)"
  if [ "$FORCE" = 1 ]; then
    if ! /usr/local/sbin/bee-undervolt apply --force; then
      rollback_services "payload injection/apply failed (see /var/log/v100-vfe-undervolt.log)"
    fi
  else
    if ! /usr/local/sbin/bee-undervolt apply; then
      rollback_services "payload injection/apply failed (see /var/log/v100-vfe-undervolt.log)"
    fi
  fi
fi

# 6) Verify after apply + run harder stress.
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
    echo "-- skipping hard stress (--stress-seconds 0); run 'sudo bee-undervolt stress --hard --seconds 600' before persisting"
  fi
else
  echo "WARNING: verification/stress skipped (nvcc missing, --force given); install CUDA toolkit and run verify/stress before trusting or persisting this setting." >&2
fi

# 7) Only after success: persist boot units if explicitly requested.
if [ "$PERSIST" = 1 ]; then
  echo "-- persisting boot services (enable at boot): ${BOOT_UNITS[*]}"
  if ! /usr/local/sbin/bee-undervolt persist; then
    rollback_services "failed to persist boot units (see persist errors above)"
  fi
fi

echo
if [ "$PERSIST" = 1 ]; then
  echo "== Installed + verified + PERSISTED (boot units enabled) =="
else
  echo "== TRY SUCCESSFUL - CURRENT BOOT ONLY (boot persistence DISABLED) =="
  echo "The undervolt is active now and guard/deadman are running transiently."
  echo "Reboot restores stock firmware; no undervolt boot unit is enabled."
  echo "If verify + stress passed and you accept the risk, persist with:"
  echo "  sudo bee-undervolt persist"
fi
if [ "$CALIBRATE" = 1 ]; then
  echo "Smart calibration result: per-GPU payloads/offsets were chosen and saved in /etc/v100/undervolt.conf (offsets may differ per GPU)."
fi
/usr/local/sbin/bee-undervolt status
cat <<'EOF'

Useful commands:
  sudo bee-undervolt status
  sudo bee-undervolt verify
  sudo bee-undervolt stress --hard --seconds 600
  sudo bee-undervolt persist          # enable boot persistence after a good try
  sudo bee-undervolt emergency-clear
  sudo bee-undervolt uninstall --yes
Reboot restores stock firmware unless boot persistence is enabled.
EOF
exit 0
