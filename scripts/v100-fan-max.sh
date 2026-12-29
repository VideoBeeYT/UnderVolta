#!/bin/bash
# Re-assert the configured fan duty on all Fintek f71882fg fan channels.
# Reads FAN_PATH / FAN_PWM / FAN_CHANNELS from /etc/v100/undervolt.conf.
# FAN_PATH=auto finds the controller; FAN_PATH=none/skip/off disables fan control.
# Safe to run when no Fintek controller is present (no-op).
set -u

CONF=${BEE_UNDERVOLT_CONF:-/etc/v100/undervolt.conf}
FAN_PATH=auto
FAN_PWM=217
FAN_CHANNELS=3
if [ -r "$CONF" ]; then
  # shellcheck disable=SC1090
  . "$CONF"
fi

DUTY=${FAN_PWM:-217}
case "$DUTY" in ''|*[!0-9]*) DUTY=217 ;; esac
if [ "$DUTY" -gt 255 ]; then DUTY=255; fi
CH=${FAN_CHANNELS:-3}
case "$CH" in ''|*[!0-9]*) CH=3 ;; esac
if [ "$CH" -lt 1 ] || [ "$CH" -gt 16 ]; then CH=3; fi
FP=${FAN_PATH:-auto}
FP=${FP,,}

case "$FP" in
  none|skip|off|disabled|no|false|0) exit 0 ;;
esac

H=""
if [ "$FP" = "auto" ]; then
  for cand in /sys/devices/platform/f71882fg.*; do
    if [ -w "$cand/pwm1" ]; then H=$cand; break; fi
  done
else
  H=$FP
fi
if [ -z "$H" ] || [ ! -d "$H" ]; then
  exit 0
fi

i=1
while [ "$i" -le "$CH" ]; do
  if [ -e "$H/pwm${i}_enable" ]; then
    echo 1 > "$H/pwm${i}_enable" 2>/dev/null || true
  fi
  if [ -e "$H/pwm${i}" ]; then
    echo "$DUTY" > "$H/pwm${i}" 2>/dev/null || true
  fi
  i=$((i + 1))
done
exit 0
