#!/bin/bash
# UnderVolta fan helper.
#
# Default (apply): re-assert the configured fan duty on the configured PWM
# channels. Reads FAN_PATH / FAN_MODE / FAN_PWM / FAN_CHANNELS /
# FAN_PWM_CHANNELS from /etc/v100/undervolt.conf.
#   FAN_MODE=quiet   85% = raw PWM 217 (default)
#   FAN_MODE=max     100% = raw PWM 255
#   FAN_MODE=custom  raw FAN_PWM 0..255 (217=85%, 255=100%)
# Emergency/critical guard paths always force 255 separately.
#   FAN_PATH=auto     only auto-detects a Fintek F71889A/F71882 (f71882fg)
#                     controller; other boards cleanly skip (V100 cards have
#                     no onboard fans).
#   FAN_PATH=<dir>    manual hwmon/platform directory (e.g. /sys/class/hwmon/hwmon2)
#   FAN_PATH=skip     disable fan control (also none/off/disabled/no/false/0).
#   FAN_PWM_CHANNELS  optional comma list (e.g. "1,3"); else 1..FAN_CHANNELS.
#
# Discovery: v100-fan-max.sh --discover [--dry-run] [--no-thermal]
#   Scans hwmon/platform PWM channels and fan RPM sensors, safely pulses each
#   PWM channel one at a time (bounded duty, restored afterwards, never 0),
#   maps PWM -> RPM sensor (handles Fintek channel-index offsets), optionally
#   runs a short bounded GPU warmup to correlate GPU temperature response, then
#   persists FAN_PATH/FAN_PWM_CHANNELS in undervolt.conf and verifies the duty.
#   Boards with no controllable PWM fans cleanly persist FAN_PATH=skip.
set -u

CONF=${BEE_UNDERVOLT_CONF:-/etc/v100/undervolt.conf}
SYS_ROOT=${V100_FAN_SYSFS_ROOT:-/sys}
EMERG_LOCK_FILE=${V100_EMERG_LOCK:-/run/v100-guard/emergency.lock}
MODE=apply
DRY=0
THERMAL=1

usage() {
  cat <<'EOF'
Usage: v100-fan-max.sh [apply]
       v100-fan-max.sh --discover [--dry-run] [--no-thermal]

Without arguments: re-assert configured fan duty (FAN_MODE quiet/max/custom,
FAN_PWM for custom) on configured PWM channels.
--discover: safely probe PWM/RPM channels, identify GPU-linked fans, persist
            FAN_PATH and FAN_PWM_CHANNELS in /etc/v100/undervolt.conf, and
            verify the configured duty. --dry-run only prints the report.
            --no-thermal skips the GPU warmup correlation probe.
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --discover) MODE=discover; shift ;;
    --apply) MODE=apply; shift ;;
    --dry-run) DRY=1; shift ;;
    --no-thermal) THERMAL=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "v100-fan-max.sh: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

FAN_PATH=auto
FAN_MODE=quiet
FAN_PWM=217
FAN_CHANNELS=3
FAN_PWM_CHANNELS=""
TEMP_HOT_C=70
if [ -r "$CONF" ]; then
  # shellcheck disable=SC1090
  . "$CONF"
fi

# Resolve normal-operation duty from FAN_MODE / FAN_PWM:
# quiet=217 (85%, default), max=255 (100%), custom=raw FAN_PWM 0..255.
# Guard emergency/critical paths always force 255 separately.
MODE_LC=${FAN_MODE:-quiet}
MODE_LC=${MODE_LC,,}
case "$MODE_LC" in
  quiet) DUTY=217 ;;
  max) DUTY=255 ;;
  custom)
    DUTY=${FAN_PWM:-217}
    case "$DUTY" in
      ''|*[!0-9]*) DUTY=217 ;;
      *)
        if [ "$DUTY" -gt 255 ]; then DUTY=255; fi
        ;;
    esac
    ;;
  *)
    if [ -n "$MODE_LC" ]; then
      echo "v100-fan-max.sh: warning: unknown FAN_MODE '$FAN_MODE'; using quiet (217/255)" >&2
    fi
    MODE_LC=quiet
    DUTY=217
    ;;
esac
if [ "$MODE_LC" = "custom" ] && [ "$DUTY" = "0" ]; then
  echo "v100-fan-max.sh: warning: FAN_MODE=custom FAN_PWM=0 leaves chassis fans off in normal operation (guard emergency/critical still forces 255)" >&2
fi
CH=${FAN_CHANNELS:-3}
case "$CH" in ''|*[!0-9]*) CH=3 ;; esac
if [ "$CH" -lt 1 ] || [ "$CH" -gt 16 ]; then CH=3; fi
FP=${FAN_PATH:-auto}
FP_LC=${FP,,}

PY_BIN=${V100_PYTHON:-}
if [ -z "$PY_BIN" ]; then
  for cand in python3 python; do
    p=$(command -v "$cand" 2>/dev/null || true)
    if [ -n "$p" ] && "$p" -c 'import sys; raise SystemExit(0 if sys.version_info[0] == 3 else 1)' >/dev/null 2>&1; then
      PY_BIN=$p
      break
    fi
  done
fi

persist_conf_updates() {
  if [ -z "$PY_BIN" ]; then
    echo "ERROR: python3 is required to update $CONF" >&2
    return 1
  fi
  "$PY_BIN" - "$CONF" "$@" <<'PY'
import os, shutil, sys, time
path = sys.argv[1]
updates = dict(a.split("=", 1) for a in sys.argv[2:])
lines = open(path).read().splitlines() if os.path.exists(path) else []
for k, v in updates.items():
    pat = k + "="
    found = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(pat):
            lines[i] = pat + v
            found = True
    if not found:
        lines.append(pat + v)
if os.path.exists(path):
    try:
        shutil.copy2(path, path + ".bak-fan-" + time.strftime("%Y%m%d-%H%M%S"))
    except OSError:
        pass
tmp = path + ".tmp." + str(os.getpid())
with open(tmp, "w") as fh:
    fh.write("\n".join(lines) + "\n")
os.replace(tmp, path)
PY
}

configured_channels() {
  local raw="${FAN_PWM_CHANNELS:-}" part out=""
  if [ -n "$raw" ]; then
    raw=${raw//;/ }
    for part in $raw; do
      part=${part//,/}
      case "$part" in ''|*[!0-9]*) continue ;; esac
      if [ "$part" -ge 1 ] && [ "$part" -le 16 ]; then
        out="$out $part"
      fi
    done
  fi
  if [ -z "$out" ]; then
    local i=1
    while [ "$i" -le "$CH" ]; do out="$out $i"; i=$((i + 1)); done
  fi
  # dedupe while preserving order
  local seen=" " res="" n
  for n in $out; do
    case "$seen" in *" $n "*) continue ;; esac
    seen="$seen$n "
    res="$res $n"
  done
  echo "${res# }"
}

write_val() {
  local path=$1 val=$2
  [ -e "$path" ] || return 0
  printf '%s\n' "$val" > "$path" 2>/dev/null
}

read_val() {
  local path=$1
  [ -r "$path" ] || { echo ""; return 0; }
  tr -d '[:space:]' < "$path" 2>/dev/null || true
}

apply_to_path() {
  local path=$1 duty=$2 channels=$3 n en pwm
  [ -n "$path" ] && [ -d "$path" ] || return 0
  for n in $channels; do
    en="$path/pwm${n}_enable"
    pwm="$path/pwm${n}"
    if [ -e "$en" ]; then write_val "$en" 1 || true; fi
    if [ -e "$pwm" ]; then write_val "$pwm" "$duty" || true; fi
  done
}

if [ "$MODE" = "apply" ]; then
  case "$FP_LC" in
    none|skip|off|disabled|no|false|0) exit 0 ;;
  esac
  H=""
  if [ "$FP_LC" = "auto" ]; then
    for cand in "$SYS_ROOT"/devices/platform/f71882fg.*; do
      if [ -w "$cand/pwm1" ]; then H=$cand; break; fi
    done
    if [ -z "$H" ]; then
      for h in "$SYS_ROOT"/class/hwmon/hwmon*; do
        [ -e "$h/name" ] || continue
        nm=$(read_val "$h/name" | tr 'A-Z' 'a-z')
        if [ "${nm#f71882fg}" != "$nm" ] && [ -w "$h/pwm1" ]; then H=$h; break; fi
      done
    fi
  else
    H=$FP
  fi
  if [ -z "$H" ] || [ ! -d "$H" ]; then
    exit 0
  fi
  apply_to_path "$H" "$DUTY" "$(configured_channels)"
  exit 0
fi

# ----------------------------- discovery mode -----------------------------

if [ "$SYS_ROOT" = "/sys" ] && [ "$(id -u)" != 0 ]; then
  echo "ERROR: fan discovery writes sysfs PWM controls; run as root (sudo)." >&2
  exit 1
fi

if [ -e "$EMERG_LOCK_FILE" ] && [ "$SYS_ROOT" = "/sys" ]; then
  echo "ERROR: guard emergency lock is present ($EMERG_LOCK_FILE); diagnose/clear it before fan discovery." >&2
  exit 1
fi

SMI=${V100_FAN_SMI:-$(command -v nvidia-smi 2>/dev/null || true)}
STRESS_BIN=${V100_STRESS_BIN:-/usr/local/libexec/bee-undervolt/bee_gpu_stress}
TEST_SECS=${V100_FAN_DISCOVER_TEST_SECS:-2}
MIN_DELTA=${V100_FAN_DISCOVER_MIN_DELTA:-25}
MAX_START_TEMP=${V100_FAN_DISCOVER_MAX_TEMP_C:-65}
MAX_START_MEM=${V100_FAN_DISCOVER_MAX_MEM_C:-70}
THERMAL_START_TEMP=${V100_FAN_DISCOVER_THERMAL_START_C:-55}
THERMAL_START_MEM=${V100_FAN_DISCOVER_THERMAL_START_MEM_C:-65}
THERMAL_ABORT_TEMP=${V100_FAN_DISCOVER_ABORT_TEMP_C:-68}
THERMAL_WARMUP=${V100_FAN_DISCOVER_WARMUP_SECS:-4}
THERMAL_WINDOW=${V100_FAN_DISCOVER_THERMAL_WINDOW:-4}
THERMAL_LOW_DUTY=${V100_FAN_DISCOVER_LOW_DUTY:-128}
case "$THERMAL_LOW_DUTY" in ''|*[!0-9]*) THERMAL_LOW_DUTY=128 ;; esac
if [ "$THERMAL_LOW_DUTY" -lt 100 ]; then THERMAL_LOW_DUTY=100; fi
if [ "$THERMAL_LOW_DUTY" -gt 255 ]; then THERMAL_LOW_DUTY=255; fi
GPU_EFFECT_C=${V100_FAN_DISCOVER_GPU_EFFECT_C:-1}
case "$GPU_EFFECT_C" in ''|*[!0-9]*) GPU_EFFECT_C=1 ;; esac

resolve_path() {
  realpath "$1" 2>/dev/null || echo "$1"
}

max_gpu_temp() {
  local field=$1
  [ -n "$SMI" ] && [ -x "$SMI" ] || { echo ""; return 0; }
  "$SMI" "--query-gpu=${field}" --format=csv,noheader,nounits 2>/dev/null \
    | tr -d ' ' | awk '/^[0-9]+([.][0-9]+)?$/ { if (!seen || $1+0 > max) { max=$1+0; seen=1 } } END { if (seen) printf "%d\n", max; }'
}

max_gpu_core() { max_gpu_temp "temperature.gpu"; }

start_temp=$(max_gpu_core)
start_mem=$(max_gpu_temp "temperature.memory")
if [ -n "$start_temp" ] && [ "$start_temp" -ge "$MAX_START_TEMP" ]; then
  echo "ERROR: GPU temperature ${start_temp} C >= safe discovery limit ${MAX_START_TEMP} C; wait for idle/cooling and retry." >&2
  exit 1
fi
if [ -n "$start_mem" ] && [ "$start_mem" -ge "$MAX_START_MEM" ]; then
  echo "ERROR: GPU memory temperature ${start_mem} C >= safe discovery limit ${MAX_START_MEM} C; wait and retry." >&2
  exit 1
fi

echo "== UnderVolta fan discovery =="
echo "config: $CONF | sysfs: $SYS_ROOT | mode: ${MODE_LC} duty: ${DUTY}/255 (emergency: 255/255)"

declare -a CHIP_PATHS=() CHIP_NAMES=()
declare -A SEEN_CHIPS=()

add_chip() {
  local raw=$1 name=$2 rp
  rp=$(resolve_path "$raw")
  [ -d "$rp" ] || return 0
  [ -n "${SEEN_CHIPS[$rp]:-}" ] && return 0
  # only chips with at least one pwm channel
  local has_pwm=0 f
  for f in "$rp"/pwm[0-9]*; do
    [ -e "$f" ] || continue
    case "${f##*/}" in pwm*_*) continue ;; esac
    has_pwm=1; break
  done
  [ "$has_pwm" = 1 ] || return 0
  SEEN_CHIPS[$rp]=1
  CHIP_PATHS+=("$rp")
  CHIP_NAMES+=("$name")
}

for cand in "$SYS_ROOT"/devices/platform/f71882fg.*; do
  [ -d "$cand" ] || continue
  add_chip "$cand" "f71882fg"
done
for h in "$SYS_ROOT"/class/hwmon/hwmon*; do
  [ -d "$h" ] || continue
  nm=$(read_val "$h/name")
  [ -n "$nm" ] || nm="unknown"
  if [ "${nm,,}" = "f71882fg" ]; then
    skip=0
    for cp in ${CHIP_PATHS[@]+"${CHIP_PATHS[@]}"}; do
      case "$cp" in */f71882fg.*) skip=1 ;; esac
    done
    [ "$skip" = 1 ] && continue
  fi
  add_chip "$h" "$nm"
done

if [ "${#CHIP_PATHS[@]}" -eq 0 ]; then
  echo "No controllable PWM fan channels found (Fintek F71889A/f71882fg or other hwmon pwmN)."
  echo "V100 cards have no onboard fans; fan control will be skipped."
  if [ "$DRY" = 1 ]; then
    echo "DRY-RUN: would persist FAN_PATH=skip in $CONF"
  else
    if ! persist_conf_updates "FAN_PATH=skip"; then
      echo "ERROR: failed to update $CONF" >&2
      exit 1
    fi
    echo "Persisted FAN_PATH=skip in $CONF"
  fi
  exit 0
fi

# Collect all controllable channels and save their original state.
declare -a CH_PATH=() CH_NUM=() CH_NAME=()
declare -A ORIG_PWM=() ORIG_EN=() HAVE_EN=()
for ci in "${!CHIP_PATHS[@]}"; do
  cpath=${CHIP_PATHS[$ci]}
  for f in "$cpath"/pwm[0-9]*; do
    [ -e "$f" ] || continue
    base=${f##*/}
    case "$base" in pwm*_*) continue ;; esac
    n=${base#pwm}
    case "$n" in ''|*[!0-9]*) continue ;; esac
    key="$cpath:$n"
    ORIG_PWM[$key]=$(read_val "$cpath/pwm$n")
    if [ -e "$cpath/pwm${n}_enable" ]; then
      HAVE_EN[$key]=1
      ORIG_EN[$key]=$(read_val "$cpath/pwm${n}_enable")
    else
      HAVE_EN[$key]=0
      ORIG_EN[$key]=""
    fi
    CH_PATH+=("$cpath")
    CH_NUM+=("$n")
    CH_NAME+=("${CHIP_NAMES[$ci]}")
  done
done

declare -a STRESS_PIDS=()
CLEANUP_NEEDED=1

restore_key() {
  local key=$1 path=$2 n=$3 op oe he
  op=${ORIG_PWM[$key]:-}
  if [ -n "$op" ] && [ -e "$path/pwm$n" ]; then
    write_val "$path/pwm$n" "$op" || true
  fi
  he=${HAVE_EN[$key]:-0}
  oe=${ORIG_EN[$key]:-}
  if [ "$he" = 1 ] && [ -n "$oe" ] && [ -e "$path/pwm${n}_enable" ]; then
    write_val "$path/pwm${n}_enable" "$oe" || true
  fi
}

restore_all() {
  local k key path n
  for k in "${!CH_PATH[@]}"; do
    path=${CH_PATH[$k]}
    n=${CH_NUM[$k]}
    key="$path:$n"
    restore_key "$key" "$path" "$n"
  done
}

kill_stress() {
  local p
  for p in ${STRESS_PIDS[@]+"${STRESS_PIDS[@]}"}; do
    kill "$p" 2>/dev/null || true
  done
  for p in ${STRESS_PIDS[@]+"${STRESS_PIDS[@]}"}; do
    wait "$p" 2>/dev/null || true
  done
  STRESS_PIDS=()
}

cleanup() {
  kill_stress
  if [ "${CLEANUP_NEEDED:-0}" = 1 ]; then
    restore_all
  fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP

list_fans() {
  local path=$1 f base n
  for f in "$path"/fan[0-9]*_input; do
    [ -e "$f" ] || continue
    base=${f##*/}
    n=${base#fan}
    n=${n%_input}
    case "$n" in ''|*[!0-9]*) continue ;; esac
    echo "$n"
  done | sort -n
}

declare -a T_FAN=() T_DELTA=() T_RESP=() T_TEST=() T_GPU=() T_EFFECT=()
for k in "${!CH_PATH[@]}"; do
  T_FAN[$k]=""
  T_DELTA[$k]=0
  T_RESP[$k]=0
  T_TEST[$k]=""
  T_GPU[$k]=0
  T_EFFECT[$k]=0
done

echo "-- per-channel PWM/RPM probe (test=${TEST_SECS}s, min delta=${MIN_DELTA} rpm)"
for k in "${!CH_PATH[@]}"; do
  path=${CH_PATH[$k]}
  n=${CH_NUM[$k]}
  key="$path:$n"
  orig=${ORIG_PWM[$key]:-}
  if [ -n "$orig" ] && [ "$orig" -ge 240 ] 2>/dev/null; then
    target=128
  else
    target=255
  fi
  T_TEST[$k]=$target
  declare -A before_rpm=()
  for fn in $(list_fans "$path"); do
    before_rpm[$fn]=$(read_val "$path/fan${fn}_input")
  done
  if [ -e "$path/pwm${n}_enable" ]; then
    write_val "$path/pwm${n}_enable" 1 || true
  fi
  write_val "$path/pwm$n" "$target" || true
  sleep "$TEST_SECS"
  best_fan=""
  best_delta=0
  for fn in $(list_fans "$path"); do
    after=$(read_val "$path/fan${fn}_input")
    before=${before_rpm[$fn]:-}
    case "$before:$after" in *[!0-9:]*|:|*:) continue ;; esac
    [ -n "$before" ] && [ -n "$after" ] || continue
    delta=$((after - before))
    if [ "$delta" -lt 0 ]; then delta=$((-delta)); fi
    if [ "$delta" -gt "$best_delta" ]; then
      best_delta=$delta
      best_fan=$fn
    fi
  done
  unset before_rpm
  restore_key "$key" "$path" "$n"
  T_FAN[$k]=$best_fan
  T_DELTA[$k]=$best_delta
  if [ -n "$best_fan" ] && [ "$best_delta" -ge "$MIN_DELTA" ]; then
    T_RESP[$k]=1
  fi
  if [ -n "$best_fan" ]; then
    rpm_txt="fan${best_fan}_input delta=${best_delta}rpm"
  else
    rpm_txt="no fan tach response (delta=0)"
  fi
  echo "  chip=${CH_NAME[$k]} path=$path pwm$n baseline=${orig:-?} test=$target -> $rpm_txt responsive=$([ "${T_RESP[$k]}" = 1 ] && echo yes || echo no)"
done

# Optional bounded GPU warmup + thermal correlation probe.
THERMAL_DONE=0
thermal_abort() {
  local msg=$1
  echo "ERROR: thermal probe aborted: $msg; stopping stress and leaving controlled fans at 255/255." >&2
  kill_stress
  local k
  for k in "${!CH_PATH[@]}"; do
    path=${CH_PATH[$k]}; n=${CH_NUM[$k]}
    if [ -e "$path/pwm${n}_enable" ]; then write_val "$path/pwm${n}_enable" 1 || true; fi
    write_val "$path/pwm$n" 255 || true
  done
  CLEANUP_NEEDED=0
  exit 1
}

prop_temp=$(max_gpu_core)
prop_mem=$(max_gpu_temp "temperature.memory")
busy_apps=""
if [ -n "$SMI" ] && [ -x "$SMI" ]; then
  busy_apps=$("$SMI" --query-compute-apps=pid --format=csv,noheader,nounits 2>/dev/null | tr -d ' ')
fi
thermal_skip=""
if [ "$THERMAL" != 1 ]; then
  thermal_skip="--no-thermal"
elif [ -z "$SMI" ] || [ ! -x "$SMI" ] || [ -z "$prop_temp" ]; then
  thermal_skip="nvidia-smi/GPU temperature unavailable"
elif [ ! -x "$STRESS_BIN" ]; then
  thermal_skip="stress helper missing ($STRESS_BIN)"
elif [ -n "$busy_apps" ]; then
  thermal_skip="GPU compute processes are active"
elif [ "$prop_temp" -gt "$THERMAL_START_TEMP" ] || { [ -n "$prop_mem" ] && [ "$prop_mem" -gt "$THERMAL_START_MEM" ]; }; then
  thermal_skip="GPU not idle/cool enough (core=${prop_temp}C mem=${prop_mem:-?}C)"
fi

if [ -n "$thermal_skip" ]; then
  echo "-- GPU thermal correlation skipped: $thermal_skip"
else
  echo "-- GPU thermal correlation (warmup=${THERMAL_WARMUP}s window=${THERMAL_WINDOW}s, never below duty ${THERMAL_LOW_DUTY})"
  n_ch=${#CH_PATH[@]}
  total=$((THERMAL_WARMUP + n_ch * 2 * THERMAL_WINDOW + 5))
  gpu_ids=$("$SMI" --query-gpu=index --format=csv,noheader,nounits 2>/dev/null | tr -d ' ' | awk '/^[0-9]+$/ {print}')
  if [ -z "$gpu_ids" ]; then
    echo "-- GPU thermal correlation skipped: no GPU indices"
  else
    # Keep all controllable channels at full duty for the warmup/baseline.
    for k in "${!CH_PATH[@]}"; do
      path=${CH_PATH[$k]}; n=${CH_NUM[$k]}
      if [ -e "$path/pwm${n}_enable" ]; then write_val "$path/pwm${n}_enable" 1 || true; fi
      write_val "$path/pwm$n" 255 || true
    done
    for g in $gpu_ids; do
      "$STRESS_BIN" --device "$g" --mode stress --workload mix --seconds "$total" --mem-mb 256 >/dev/null 2>&1 &
      STRESS_PIDS+=("$!")
    done
    sleep 0.3
    alive=0
    for p in ${STRESS_PIDS[@]+"${STRESS_PIDS[@]}"}; do
      if kill -0 "$p" 2>/dev/null; then alive=1; fi
    done
    if [ "$alive" != 1 ]; then
      echo "-- GPU thermal correlation skipped: stress helper could not start"
      kill_stress
      restore_all
    else
      i=0
      while [ "$i" -lt "$THERMAL_WARMUP" ]; do
        sleep 1
        cur=$(max_gpu_core)
        if [ -n "$cur" ] && [ "$cur" -ge "$THERMAL_ABORT_TEMP" ]; then
          thermal_abort "GPU ${cur} C >= ${THERMAL_ABORT_TEMP} C during warmup"
        fi
        i=$((i + 1))
      done
      for k in "${!CH_PATH[@]}"; do
        path=${CH_PATH[$k]}; n=${CH_NUM[$k]}
        t0=$(max_gpu_core); [ -n "$t0" ] || t0=0
        sleep "$THERMAL_WINDOW"
        t1=$(max_gpu_core); [ -n "$t1" ] || t1=0
        if [ "$t1" -ge "$THERMAL_ABORT_TEMP" ]; then
          thermal_abort "GPU ${t1} C >= ${THERMAL_ABORT_TEMP} C during baseline window"
        fi
        high_drift=$((t1 - t0))
        write_val "$path/pwm$n" "$THERMAL_LOW_DUTY" || true
        t2=$(max_gpu_core); [ -n "$t2" ] || t2=0
        sleep "$THERMAL_WINDOW"
        t3=$(max_gpu_core); [ -n "$t3" ] || t3=0
        if [ "$t3" -ge "$THERMAL_ABORT_TEMP" ]; then
          thermal_abort "GPU ${t3} C >= ${THERMAL_ABORT_TEMP} C while channel was reduced"
        fi
        low_drift=$((t3 - t2))
        write_val "$path/pwm$n" 255 || true
        effect=$((low_drift - high_drift))
        T_EFFECT[$k]=$effect
        if [ "$effect" -ge "$GPU_EFFECT_C" ]; then
          T_GPU[$k]=1
        fi
        echo "  chip=${CH_NAME[$k]} pwm$n high_drift=${high_drift}C/${THERMAL_WINDOW}s low_duty=${THERMAL_LOW_DUTY} drift=${low_drift}C effect=${effect}C gpu_linked=$([ "${T_GPU[$k]}" = 1 ] && echo yes || echo no)"
      done
      kill_stress
      THERMAL_DONE=1
      restore_all
    fi
  fi
fi

# Choose mapping: thermal-linked > RPM-responsive > all controllable.
declare -a SEL_IDX=()
selection_reason=""
if [ "$THERMAL_DONE" = 1 ]; then
  for k in "${!CH_PATH[@]}"; do
    if [ "${T_GPU[$k]}" = 1 ]; then SEL_IDX+=("$k"); fi
  done
  [ "${#SEL_IDX[@]}" -gt 0 ] && selection_reason="GPU thermal correlation"
fi
if [ "${#SEL_IDX[@]}" -eq 0 ]; then
  for k in "${!CH_PATH[@]}"; do
    if [ "${T_RESP[$k]}" = 1 ]; then SEL_IDX+=("$k"); fi
  done
  [ "${#SEL_IDX[@]}" -gt 0 ] && selection_reason="RPM response"
fi
if [ "${#SEL_IDX[@]}" -eq 0 ]; then
  for k in "${!CH_PATH[@]}"; do SEL_IDX+=("$k"); done
  selection_reason="controllable PWM fallback (RPM/thermal response unconfirmed)"
fi

# Guard/fan-max FAN_PATH supports one controller directory; keep selected
# channels from the same primary chip (first selected), warn if others dropped.
primary_path=${CH_PATH[${SEL_IDX[0]}]}
primary_name=${CH_NAME[${SEL_IDX[0]}]}
declare -a FINAL_IDX=()
declare -a dropped_num=()
sel_nums=""
for k in "${SEL_IDX[@]}"; do
  if [ "${CH_PATH[$k]}" = "$primary_path" ]; then
    FINAL_IDX+=("$k")
    if [ -z "$sel_nums" ]; then sel_nums="${CH_NUM[$k]}"; else sel_nums="$sel_nums,${CH_NUM[$k]}"; fi
  else
    dropped_num+=("${CH_NUM[$k]}")
  fi
done
if [ "${#dropped_num[@]}" -gt 0 ]; then
  echo "WARNING: selected channels on other controllers were not persisted: ${dropped_num[*]} (single FAN_PATH supported; set manually if needed)"
fi

echo "-- selected mapping: FAN_PATH=$primary_path FAN_PWM_CHANNELS=$sel_nums"
echo "   reason: $selection_reason (controller ${primary_name})"

if [ "$DRY" = 1 ]; then
  echo "DRY-RUN: would persist FAN_PATH and FAN_PWM_CHANNELS in $CONF; original PWM state restored."
  exit 0
fi

if ! persist_conf_updates "FAN_PATH=$primary_path" "FAN_PWM_CHANNELS=$sel_nums"; then
  echo "ERROR: failed to update $CONF" >&2
  exit 1
fi
echo "Persisted FAN_PATH=$primary_path FAN_PWM_CHANNELS=$sel_nums in $CONF"

# Apply and verify configured duty on the persisted channels.
CLEANUP_NEEDED=0
apply_to_path "$primary_path" "$DUTY" "${sel_nums//,/ }"
sleep 0.1 2>/dev/null || true
verify_ok=1
for n in ${sel_nums//,/ }; do
  got=$(read_val "$primary_path/pwm$n")
  echo "  verified pwm$n=$got (want $DUTY)"
  if [ "$got" != "$DUTY" ]; then verify_ok=0; fi
done
if [ "$verify_ok" != 1 ]; then
  echo "WARNING: fan PWM readback did not match configured duty ${DUTY}; check FAN_PATH/permissions" >&2
  exit 1
fi
if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet v100-dual-health.service 2>/dev/null; then
  if systemctl restart v100-dual-health.service >/dev/null 2>&1; then
    sleep 1 2>/dev/null || true
    echo "Restarted v100-dual-health.service so the guard loads the new fan mapping."
  else
    echo "WARNING: could not restart v100-dual-health.service; restart it manually to load the new fan mapping." >&2
  fi
fi
echo "Fan mapping persisted and verified. Guard/fan-max will re-assert duty ${DUTY} on FAN_PATH=$primary_path channels $sel_nums."
exit 0
