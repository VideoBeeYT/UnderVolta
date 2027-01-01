#!/usr/bin/env python3
"""Independent deadman for the V100 guard.

If the guard's armed heartbeat is stale for >70 s, call the guard's emergency
path.  It will NOT fire when the guard service is deliberately stopped: the
service state is checked first, so manual maintenance/benchmarking (or an
operator stopping v100-dual-health) never latches 100 W caps by accident.
A crashed/failed guard unit (ActiveState=failed) DOES trigger the deadman.

The systemd timer is the normal trigger; this script is also safe to run from
a cron job or manually.  Use --dry-run to print what it would do.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

STATE_DIR = Path(os.environ.get("V100_GUARD_STATE_DIR", "/run/v100-guard"))
HB = Path(os.environ.get("V100_DEADMAN_HB") or str(STATE_DIR / "heartbeat.json"))
GUARD = os.environ.get("V100_GUARD", "/usr/local/libexec/v100-guard.py")
HEALTH_UNIT = os.environ.get("V100_HEALTH_UNIT", "v100-dual-health.service")
SYSTEMCTL = os.environ.get("V100_SYSTEMCTL") or shutil.which("systemctl") or "/usr/bin/systemctl"
DRY = "--dry-run" in sys.argv[1:]


def _env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


try:
    MAX_AGE = _env_float("V100_DEADMAN_MAX_AGE", 70)
except Exception:
    MAX_AGE = 70.0
TRIGGER_TIMEOUT = _env_float("V100_DEADMAN_TRIGGER_TIMEOUT", 35)


def guard_service_active():
    """True when the guard is supposed to be running (active/activating/failed).

    Returns False only for a deliberately stopped unit (inactive/deactivating).
    If systemctl cannot be queried at all, trust the heartbeat (return True).
    """
    try:
        r = subprocess.run(
            [SYSTEMCTL, "show", "-p", "ActiveState", "--value", HEALTH_UNIT],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace",
            timeout=4.0)
        if r.returncode == 0:
            state = (r.stdout or "").strip().lower()
            if not state:
                return True
            return state not in ("inactive", "deactivating")
        r2 = subprocess.run(
            [SYSTEMCTL, "is-active", "--quiet", HEALTH_UNIT],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4.0)
        return r2.returncode == 0
    except Exception:
        return True


def main():
    now = time.time()
    lock = STATE_DIR / "emergency.lock"
    if lock.exists():
        if DRY:
            print("SKIP: emergency lock already present (%s)" % lock)
        return 0
    if not HB.exists():
        # No guard heartbeat yet/at all: never brick the boot; just wait.
        if DRY:
            print("SKIP: no heartbeat file yet (%s)" % HB)
        return 0
    try:
        data = json.loads(HB.read_text())
    except Exception as err:
        if DRY:
            print("SKIP: unreadable heartbeat: %s" % err)
        return 0
    if data.get("armed") is False:
        # Guard is in explicit standby (e.g. no GPUs detected); not armed.
        if DRY:
            print("SKIP: guard standby/unarmed (%s)" % data.get("reason", ""))
        return 0
    try:
        age = now - float(data.get("ts", 0))
    except Exception:
        if DRY:
            print("SKIP: heartbeat has invalid ts")
        return 0
    if age <= MAX_AGE:
        if DRY:
            print("SKIP: heartbeat fresh (%.1fs <= %.0fs)" % (age, MAX_AGE))
        return 0
    if not guard_service_active():
        # Guard was stopped on purpose (maintenance / benchmark / upgrade).
        if DRY:
            print("SKIP: heartbeat stale (%.1fs) but %s is deliberately stopped" % (age, HEALTH_UNIT))
        return 0
    reason = "deadman: armed heartbeat stale %.1fs (limit %.0fs)" % (age, MAX_AGE)
    if DRY:
        print("WOULD_EMERGENCY:", reason)
        return 0
    print("deadman: triggering guard emergency: %s" % reason, flush=True)
    if not os.path.isfile(GUARD) or not os.access(GUARD, os.X_OK):
        print("deadman: ERROR guard program missing or not executable: %s" % GUARD,
              file=sys.stderr)
        return 1
    try:
        subprocess.run([GUARD, "--emergency", reason], timeout=TRIGGER_TIMEOUT)
    except Exception as err:
        print("deadman: ERROR guard emergency call failed: %s" % err, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
