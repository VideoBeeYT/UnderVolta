#!/usr/bin/env python3
"""Independent deadman for the V100 guard.

If the guard's armed heartbeat is stale for >60 s, call the guard's emergency
path.  It will NOT fire when the guard service is deliberately stopped: the
service state is checked first, so manual maintenance/benchmarking (or an
operator stopping v100-dual-health) never latches 100 W caps by accident.

The systemd timer is the normal trigger; this script is also safe to run from
a cron job or manually.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HB = Path(os.environ.get("V100_DEADMAN_HB", "/run/v100-guard/heartbeat.json"))
GUARD = os.environ.get("V100_GUARD", "/usr/local/libexec/v100-guard.py")
HEALTH_UNIT = os.environ.get("V100_HEALTH_UNIT", "v100-dual-health.service")
MAX_AGE = float(os.environ.get("V100_DEADMAN_MAX_AGE", "60"))
DRY = "--dry-run" in sys.argv


def guard_service_active():
    try:
        r = subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", HEALTH_UNIT],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4.0)
        return r.returncode == 0
    except Exception:
        # If systemctl is unavailable, fall back to trusting the heartbeat.
        return True


def main():
    now = time.time()
    lock = Path("/run/v100-guard/emergency.lock")
    if lock.exists():
        return 0
    if not HB.exists():
        # No guard heartbeat yet/at all: never brick the boot; just wait.
        return 0
    try:
        data = json.loads(HB.read_text())
    except Exception:
        return 0
    if data.get("armed") is False:
        # Guard is in explicit standby (e.g. no GPUs detected); not armed.
        return 0
    try:
        age = now - float(data.get("ts", 0))
    except Exception:
        return 0
    if age <= MAX_AGE:
        return 0
    if not guard_service_active():
        # Guard was stopped on purpose (maintenance / benchmark / upgrade).
        return 0
    reason = "deadman: armed heartbeat stale %.1fs (limit %.0fs)" % (age, MAX_AGE)
    if DRY:
        print("WOULD_EMERGENCY:", reason)
        return 0
    try:
        subprocess.run([GUARD, "--emergency", reason], timeout=20)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
