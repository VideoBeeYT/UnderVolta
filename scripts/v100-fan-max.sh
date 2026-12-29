#!/bin/bash
# Re-assert the configured fan duty on all auto-detected Fintek fan channels.
# Safe to run when no Fintek controller is present (no-op).
set -u
CONF=/etc/v100/undervolt.conf
DUTY=217
if [ -r "$CONF" ]; then
  v=$(sed -n 's/^FAN_PWM=\([0-9]\{1,3\}\).*/\1/p' "$CONF" | tail -1)
  [ -n "${v:-}" ] && DUTY=$v
  fp=$(sed -n 's/^FAN_PATH=//p' "$CONF" | tail -1)
else
  fp=auto
fi
if [ -z "${fp:-}" ] || [ "$fp" = "auto" ]; then
  H=""
  for cand in /sys/devices/platform/f71882fg.*; do
    if [ -w "$cand/pwm1" ]; then H=$cand; break; fi
  done
else
  H=$fp
fi
[ -n "${H:-}" ] && [ -d "$H" ] || exit 0
for i in 1 2 3; do
  [ -e "$H/pwm${i}_enable" ] && echo 1 > "$H/pwm${i}_enable" 2>/dev/null || true
  [ -e "$H/pwm${i}" ] && echo "$DUTY" > "$H/pwm${i}" 2>/dev/null || true
done
exit 0
