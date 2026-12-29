#!/usr/bin/env python3
"""Fail-safe Tesla V100 / V100S guard (1-4 GPUs, model-specific power/clock policy).

- Supports NVIDIA Tesla V100 (all form factors) and Tesla V100S (PCIe 32GB),
  both GV100 sm_70. Rejects other GPUs. Detects each card's model independently
  so mixed V100 + V100S systems get per-card power cap and SM clock lock:
  V100 defaults to 200 W cap + 1380,1380 SM lock; V100S defaults to 250 W
  (stock TDP) + NO SM clock lock (stock boost ~1597 MHz). HBM/memory clocks are
  NEVER changed by the guard (V100 877 MHz, V100S 1107 MHz stay stock).
- ECC + persistence enforced, motherboard fan controller (Fintek f71882fg)
  held at the configured duty if present; thermal/e emergency behavior shared.
- Monitors EACH detected GPU independently every 2 s: temperature, power,
  clocks, ECC volatile+aggregate counters, retired pages, and kernel Xid
  events. GPUs, fans and limits are auto-detected/loaded from undervolt.conf.
- Any NEW ECC error (corrected or uncorrected), any new retired page/blacklist,
  ECC mode fault, any NVRM Xid, telemetry failure, or GPU temperature >= 79 C
  triggers an immediate emergency response: a 100 ms fast ECC watcher latches
  and kills all GPU compute workloads immediately, lowers the power cap, writes
  a full snapshot, and leaves the host up (no automatic poweroff).
- Works with or without the boot-injected per-GPU VFE undervolt (RAM only,
  stock clocks); does not depend on a specific offset, UUID or fan path.
"""
import csv
import ctypes
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

GPUS = {}
GPU_MODELS = {}
GPU_INDICES = {}
CONF_PATH = Path(os.environ.get("BEE_UNDERVOLT_CONF", "/etc/v100/undervolt.conf"))


def _conf_value(raw):
    """Parse one config value: strip quotes and shell-style inline comments."""
    v = raw.strip()
    if v[:1] in ("'", '"'):
        q = v[0]
        end = v.find(q, 1)
        if end != -1:
            return v[1:end]
        return v.strip(q)
    # Unquoted: in shell a comment starts at '#' after whitespace.
    return re.split(r"\s+#", v, maxsplit=1)[0].strip()


def _load_conf(path=None):
    cfg = {}
    try:
        text = Path(path or CONF_PATH).read_text(errors="replace")
    except OSError:
        return cfg
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cfg[k.strip()] = _conf_value(v)
    return cfg


_CFG = _load_conf()


def _cfg_int(key, default):
    try:
        return int(_CFG.get(key, default))
    except Exception:
        return int(default)


def _cfg_bool(key, default=True):
    v = _CFG.get(key)
    if v is None:
        return default
    return v.strip().lower() not in ("0", "false", "no", "off", "")


def _bin(name, fallback=None):
    return shutil.which(name) or fallback or ("/usr/bin/" + name)


SMI = _CFG.get("NVIDIA_SMI") or _bin("nvidia-smi", "/usr/bin/nvidia-smi")
JOURNALCTL = _bin("journalctl")
SYSTEMCTL = _bin("systemctl")
PKILL = _bin("pkill")
PS_BIN = _bin("ps", "/usr/bin/ps")

FAN_SKIP_VALUES = ("none", "skip", "off", "disabled", "no", "false", "0")


def _find_fan_path(cfg=None):
    cfg = _CFG if cfg is None else cfg
    val = str(cfg.get("FAN_PATH", "auto") or "auto").strip()
    if val.lower() in FAN_SKIP_VALUES:
        return Path("/nonexistent-fan")
    if val.lower() != "auto":
        return Path(val)
    # Only auto-detect the Fintek F71889A/F71882 controller (f71882fg).
    # V100 cards have no onboard fans; other motherboards must use FAN_PATH
    # explicitly (or discovery) and otherwise skip fan control cleanly.
    for cand in sorted(Path("/sys/devices/platform").glob("f71882fg.*")):
        if (cand / "pwm1").exists():
            return cand
    try:
        hwmons = sorted(Path("/sys/class/hwmon").glob("hwmon*"))
    except OSError:
        hwmons = []
    for hw in hwmons:
        try:
            name = (hw / "name").read_text(errors="replace").strip().lower()
        except OSError:
            continue
        if name.startswith("f71882fg") and (hw / "pwm1").exists():
            return hw
    return Path("/nonexistent-fan")


FAN = _find_fan_path()
STATE_DIR = Path(os.environ.get("V100_GUARD_STATE_DIR", "/run/v100-guard"))
HEARTBEAT = STATE_DIR / "heartbeat.json"
BASELINE = STATE_DIR / "baseline.json"
READY = STATE_DIR / "ready"
EMERG_LOCK = STATE_DIR / "emergency.lock"
LOG = Path(os.environ.get("V100_GUARD_LOG", "/var/log/v100-guard.log"))
EMERG_DIR = Path(os.environ.get("V100_GUARD_EMERG_DIR", "/var/log"))
EMERG_LATEST = EMERG_DIR / "v100-emergency-latest.log"

POWER_MAX = _cfg_int("POWER_CAP_W", 200)
ECC_ENFORCE = _cfg_bool("ECC_ENFORCE", True)
LOCK_SM_CLOCK = _CFG.get("SM_CLOCK_LOCK", "1380,1380")
POWER_WARM = _cfg_int("POWER_WARM_W", 130)
POWER_HOT = _cfg_int("POWER_HOT_W", 115)
POWER_CRIT = _cfg_int("POWER_CRIT_W", 95)
POWER_SAFE = _cfg_int("POWER_SAFE_W", 100)
TEMP_WARM = _cfg_int("TEMP_WARM_C", 65)
TEMP_HOT = _cfg_int("TEMP_HOT_C", 70)
TEMP_CRIT = _cfg_int("TEMP_CRIT_C", 75)
TEMP_SHUTDOWN = _cfg_int("TEMP_SHUTDOWN_C", 79)
MEM_TEMP_SHUTDOWN = _cfg_int("MEM_TEMP_SHUTDOWN_C", 80)
TEMP_RECOVER = _cfg_int("TEMP_RECOVER_C", 60)
RECOVER_SECS = _cfg_int("RECOVER_SECS", 120)
POLL = _cfg_int("POLL_SECONDS", 2)
MAX_FAILS = 8
XID_RE = re.compile(r"NVRM: Xid.*")
ECC_FAST_MS = _cfg_int("ECC_FAST_MS", 100)
GPU_NAME_MATCH = _CFG.get("GPU_NAME_MATCH", "V100")
STOP_UNITS = tuple(u.strip() for u in _CFG.get("STOP_UNITS", "").split(",") if u.strip())
SUPPORTED_GPU_TEXT = "NVIDIA Tesla V100 / Tesla V100S (sm_70)"
# Per-model safe defaults. V100S is a 250 W TDP card with ~1597 MHz stock boost;
# forcing 1380 MHz or a 200 W cap would throttle it. V100 keeps global config.
MODEL_DEFAULTS = {
    "V100S": {"POWER_CAP_W": 250, "SM_CLOCK_LOCK": "skip"},
}
CLOCK_LOCK_SKIP_VALUES = ("", "skip", "none", "off", "disabled", "no", "false", "0", "auto", "stock")


def _gpu_model(name):
    """Classify a GPU name as 'V100S', 'V100', or None (unsupported).

    Checks V100S first with token boundaries so 'V100' can never mask V100S,
    and 'GV100'/'V1000' are not mistaken for a Tesla V100.
    """
    n = str(name or "").upper()
    if re.search(r"(?<![0-9A-Z])V100S(?![0-9A-Z])", n):
        return "V100S"
    if re.search(r"(?<![0-9A-Z])V100(?![0-9A-Z])", n):
        return "V100"
    return None


def _gpu_setting(uuid, key, default):
    """Per-card setting precedence: GPU<n>_KEY -> MODEL_KEY -> model default -> KEY -> default."""
    model = GPU_MODELS.get(uuid)
    idx = GPU_INDICES.get(uuid)
    keys = []
    if idx is not None:
        keys.append("GPU%s_%s" % (idx, key))
    if model:
        keys.append("%s_%s" % (model, key))
    for k in keys:
        v = _CFG.get(k)
        if v is not None and str(v).strip() != "":
            return str(v).strip()
    if model and model in MODEL_DEFAULTS and key in MODEL_DEFAULTS[model]:
        return str(MODEL_DEFAULTS[model][key])
    v = _CFG.get(key)
    if v is not None and str(v).strip() != "":
        return str(v).strip()
    return str(default)


def _parse_int_value(value, default):
    try:
        return int(float(value))
    except Exception:
        return int(default)


def gpu_power_cap(uuid):
    return _parse_int_value(_gpu_setting(uuid, "POWER_CAP_W", POWER_MAX), POWER_MAX)


def gpu_clock_lock(uuid):
    v = _gpu_setting(uuid, "SM_CLOCK_LOCK", LOCK_SM_CLOCK).strip()
    if v.lower() in CLOCK_LOCK_SKIP_VALUES:
        return None
    return v
ECC_WATCH_FIELDS = (
    "uuid,ecc.errors.corrected.volatile.total,ecc.errors.uncorrected.volatile.total,"
    "ecc.errors.corrected.aggregate.total,ecc.errors.uncorrected.aggregate.total,"
    "ecc.errors.corrected.aggregate.device_memory,ecc.errors.uncorrected.aggregate.device_memory,"
    "ecc.errors.corrected.aggregate.register_file,ecc.errors.uncorrected.aggregate.register_file,"
    "ecc.errors.corrected.aggregate.l1_cache,ecc.errors.uncorrected.aggregate.l1_cache,"
    "ecc.errors.corrected.aggregate.l2_cache,ecc.errors.uncorrected.aggregate.l2_cache,"
    "retired_pages.single_bit_ecc.count,retired_pages.double_bit.count,retired_pages.pending,"
    "ecc.mode.current,ecc.mode.pending"
)
stop_event = threading.Event()


def uptime_s():
    try:
        return float(Path("/proc/uptime").read_text().split()[0])
    except Exception:
        return 0.0


def log(msg):
    line = "%s %s" % (time.strftime("%Y-%m-%dT%H:%M:%S"), msg)
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        with open(LOG, "a") as fh:
            fh.write(line + "\n")
            fh.flush()
    except OSError:
        pass


def notify(payload):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect("/run/systemd/notify")
            sock.sendall(payload.encode())
    except OSError:
        pass


def run(args, timeout=3.0):
    try:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, errors="replace")
    except Exception as err:
        return SimpleNamespace(returncode=127, stdout="", stderr=str(err))
    try:
        out, err = proc.communicate(timeout=timeout)
        return SimpleNamespace(returncode=proc.returncode, stdout=out or "", stderr=err or "")
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            out, err = proc.communicate(timeout=1.0)
        except Exception:
            out, err = "", "timed out after %.1fs" % timeout
        return SimpleNamespace(returncode=124, stdout=out or "",
                               stderr=((err or "") + " [timeout %.1fs]" % timeout).strip())


def _fan_channel_list(cfg=None):
    """PWM channels to control: explicit FAN_PWM_CHANNELS list or 1..FAN_CHANNELS."""
    cfg = _CFG if cfg is None else cfg
    raw = str(cfg.get("FAN_PWM_CHANNELS", "") or "").strip()
    if raw:
        out = []
        for part in raw.replace(";", ",").split(","):
            try:
                n = int(part.strip())
            except Exception:
                continue
            if 1 <= n <= 16 and n not in out:
                out.append(n)
        if out:
            return out
    channels = max(1, min(16, _cfg_int("FAN_CHANNELS", 3)))
    return list(range(1, channels + 1))


def _fan_status():
    if FAN.exists():
        return "path=%s" % FAN
    val = str(_CFG.get("FAN_PATH", "auto") or "auto").strip()
    if val.lower() in FAN_SKIP_VALUES:
        return "skipped (FAN_PATH=%s)" % val
    if val.lower() == "auto":
        return "skipped (no Fintek F71889A f71882fg controller found; V100 has no onboard fans)"
    return "skipped (FAN_PATH=%s not found)" % val


def fan_set(duty, tag):
    if not FAN.exists():
        return
    try:
        duty = max(0, min(255, int(duty)))
    except Exception:
        duty = 217
    changed = False
    for i in _fan_channel_list():
        pwm = FAN / ("pwm%d" % i)
        en = FAN / ("pwm%d_enable" % i)
        try:
            if en.exists() and en.read_text().strip() != "1":
                en.write_text("1")
                changed = True
            if pwm.exists() and pwm.read_text().strip() != str(duty):
                pwm.write_text(str(duty))
                changed = True
        except OSError as err:
            log("fan ch%d write failed: %s" % (i, err))
    if changed:
        log("fan: re-asserted %s duty on all channels" % tag)


QUIET_FAN_PWM = 217  # 85% of 255, default quiet mode
MAX_FAN_DUTY = 255   # 100%: max mode and always emergency/critical failsafe
FAN_MODE_VALID = ("quiet", "max", "custom")
_FAN_MODE_RAW = str(_CFG.get("FAN_MODE", "quiet") or "quiet").strip().lower()
FAN_MODE_FALLBACK = _FAN_MODE_RAW not in FAN_MODE_VALID
FAN_MODE = _FAN_MODE_RAW if not FAN_MODE_FALLBACK else "quiet"
FAN_PWM_CONFIG = str(_CFG.get("FAN_PWM", QUIET_FAN_PWM)).strip()
MEM_TEMP_FAN_FULL = max(0, MEM_TEMP_SHUTDOWN - 5)


def _resolve_fan_duty(mode, raw_pwm):
    """Resolve normal-operation fan duty from FAN_MODE / FAN_PWM.

    quiet = 217 (85%, default), max = 255 (100%), custom = FAN_PWM 0..255
    (out-of-range >255 clamps to 255; invalid/negative falls back to 217).
    Emergency/critical paths bypass this and always call fan_full() -> 255.
    """
    m = str(mode or "quiet").strip().lower()
    if m == "max":
        return MAX_FAN_DUTY
    if m == "custom":
        try:
            v = int(float(str(raw_pwm).strip()))
        except Exception:
            return QUIET_FAN_PWM
        if v < 0:
            return QUIET_FAN_PWM
        return min(MAX_FAN_DUTY, v)
    return QUIET_FAN_PWM


FAN_DUTY = _resolve_fan_duty(FAN_MODE, FAN_PWM_CONFIG)


def _fan_mode_summary():
    txt = "mode=%s normal=%d/255 FAN_PWM=%s emergency=255/255" % (
        FAN_MODE, FAN_DUTY, FAN_PWM_CONFIG)
    if FAN_MODE_FALLBACK:
        txt += " [invalid FAN_MODE=%r -> quiet]" % _FAN_MODE_RAW
    return txt


def fan_full():
    # Emergency / critical thermal / telemetry fail-safe: ALWAYS full speed,
    # regardless of FAN_MODE or quiet/custom settings.
    fan_set(MAX_FAN_DUTY, "FULL %d/255 (emergency/critical)" % MAX_FAN_DUTY)


_FAN_ZERO_WARNED = False


def fan_normal():
    global _FAN_ZERO_WARNED
    fan_set(FAN_DUTY, "%s %d/255" % (FAN_MODE, FAN_DUTY))
    if FAN_MODE == "custom" and FAN_DUTY == 0 and not _FAN_ZERO_WARNED:
        _FAN_ZERO_WARNED = True
        log("WARNING: FAN_MODE=custom FAN_PWM=0 leaves chassis fans off during normal operation; emergency/critical paths still force 255/255")


def fan_should_force_full(gpus):
    """True if any GPU reached critical core temp (>=TEMP_CRIT) or memory temp >= MEM_TEMP_SHUTDOWN-5."""
    for g in (gpus or {}).values():
        if not isinstance(g, dict):
            continue
        try:
            if g.get("temp") is not None and int(float(g["temp"])) >= TEMP_CRIT:
                return True
        except Exception:
            pass
        try:
            if g.get("mem_temp") is not None and int(float(g["mem_temp"])) >= MEM_TEMP_FAN_FULL:
                return True
        except Exception:
            pass
    return False


def fan_report():
    if not FAN.exists():
        return _fan_status()
    out = []
    for i in _fan_channel_list():
        try:
            out.append("fan%d=%s rpm (pwm=%s en=%s)" % (
                i, (FAN / ("fan%d_input" % i)).read_text().strip(),
                (FAN / ("pwm%d" % i)).read_text().strip(),
                (FAN / ("pwm%d_enable" % i)).read_text().strip()))
        except OSError:
            try:
                out.append("pwm%d=%s en=%s (no tach)" % (
                    i, (FAN / ("pwm%d" % i)).read_text().strip(),
                    (FAN / ("pwm%d_enable" % i)).read_text().strip()))
            except OSError:
                out.append("pwm%d=n/a" % i)
    return ", ".join(out)


def sample(uuid):
    fields = [
        "temperature.gpu", "temperature.memory", "power.draw", "power.limit",
        "clocks.current.sm", "clocks.current.memory", "utilization.gpu", "memory.used",
        "ecc.mode.current", "ecc.mode.pending",
        "ecc.errors.corrected.volatile.total", "ecc.errors.uncorrected.volatile.total",
        "ecc.errors.corrected.aggregate.total", "ecc.errors.uncorrected.aggregate.total",
        "ecc.errors.corrected.aggregate.device_memory", "ecc.errors.uncorrected.aggregate.device_memory",
        "ecc.errors.corrected.aggregate.register_file", "ecc.errors.uncorrected.aggregate.register_file",
        "ecc.errors.corrected.aggregate.l1_cache", "ecc.errors.uncorrected.aggregate.l1_cache",
        "ecc.errors.corrected.aggregate.l2_cache", "ecc.errors.uncorrected.aggregate.l2_cache",
        "retired_pages.single_bit_ecc.count", "retired_pages.double_bit.count", "retired_pages.pending",
    ]
    proc = run([SMI, "-i", uuid, "--query-gpu=" + ",".join(fields), "--format=csv,noheader,nounits"], timeout=5.0)
    if proc.returncode != 0:
        raise RuntimeError("nvidia-smi query failed (%s): %s" % (proc.returncode, (proc.stderr or proc.stdout).strip()[:200]))
    rows = list(csv.reader(proc.stdout.strip().splitlines(), skipinitialspace=True))
    if not rows or len(rows[0]) != len(fields):
        raise RuntimeError("nvidia-smi returned %d columns, expected %d" % (len(rows[0]) if rows else 0, len(fields)))
    return dict(zip(fields, [v.strip() for v in rows[0]]))


def configured_power(uuid):
    proc = run([SMI, "-i", uuid, "--query-gpu=power.limit", "--format=csv,noheader,nounits"], timeout=3.0)
    try:
        return int(float(proc.stdout.strip()))
    except Exception:
        return None


def _norm_bdf(bdf):
    """Normalize a PCI BDF to Linux /proc form (4-hex-digit domain)."""
    b = (bdf or "").strip().lower()
    m = re.match(r"^(?:([0-9a-f]+):)?([0-9a-f]+):([0-9a-f]+)\.([0-9a-f]+)$", b)
    if not m:
        return b
    dom = (int(m.group(1), 16) & 0xffff) if m.group(1) else 0
    return "%04x:%02x:%02x.%x" % (dom, int(m.group(2), 16), int(m.group(3), 16), int(m.group(4), 16))


def detect_gpus():
    proc = run([SMI, "--query-gpu=index,name,uuid,pci.bus_id", "--format=csv,noheader"], timeout=5.0)
    if proc.returncode != 0:
        raise RuntimeError("nvidia-smi GPU query failed: %s" % (proc.stderr or proc.stdout).strip())
    found, seen, models, indices = {}, {}, {}, {}
    for line in proc.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        idx, name, uuid, bdf = parts[:4]
        bdf = _norm_bdf(bdf)
        model = _gpu_model(name)
        if not model:
            continue
        match = str(GPU_NAME_MATCH or "")
        if match:
            ml = match.lower()
            if ml == "v100":
                pass  # default: accept both Tesla V100 and Tesla V100S
            elif ml == "v100s":
                if model != "V100S":
                    continue
            elif ml not in name.lower():
                continue
        if not uuid:
            continue
        found[uuid] = "GPU%s %s (%s)" % (idx, name, bdf)
        seen[uuid] = name
        models[uuid] = model
        try:
            indices[uuid] = int(idx)
        except Exception:
            indices[uuid] = None
    if not found:
        raise RuntimeError("no supported GPU found: need %s; GPU_NAME_MATCH=%r"
                           % (SUPPORTED_GPU_TEXT, GPU_NAME_MATCH))
    want = _cfg_int("GPU_COUNT", 0)
    if want and len(found) != want:
        raise RuntimeError("expected %d GPU(s), found %d matching %s"
                           % (want, len(found), SUPPORTED_GPU_TEXT))
    GPUS.clear()
    GPUS.update(found)
    GPU_MODELS.clear()
    GPU_MODELS.update(models)
    GPU_INDICES.clear()
    GPU_INDICES.update(indices)
    return seen


def verify_gpu_set():
    return detect_gpus()


def xid_lines(after_ts=0.0):
    # Only Xid entries logged after the current baseline was configured count as new faults.
    proc = run([JOURNALCTL, "-k", "-b", "--no-pager", "-q", "-o", "short-unix"], timeout=4.0)
    out = []
    for ln in proc.stdout.splitlines():
        if not XID_RE.search(ln):
            continue
        parts = ln.split(None, 1)
        try:
            ts = float(parts[0])
        except (ValueError, IndexError):
            ts = 0.0
        if ts >= after_ts - 1.0:
            out.append(parts[1].strip() if len(parts) > 1 else ln.strip())
    return out


def _fsync_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
    except Exception:
        raise
    dfd = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _read(p, limit=2000):
    try:
        return Path(p).read_text(errors="replace")[:limit]
    except Exception as err:
        return "<unreadable: %s>" % err


def capture_snapshot(reason):
    t0 = time.monotonic()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-%03d" % (int(time.time() * 1000) % 1000)
    path = EMERG_DIR / ("v100-emergency-%s.log" % stamp)
    lines = []
    def sec(title, body):
        lines.append("\n===== %s =====\n%s\n" % (title, body if body else "<empty>"))
    sec("EMERGENCY SUMMARY", "\n".join([
        "reason: %s" % reason,
        "utc: %s" % time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "uptime_s: %.1f" % uptime_s(),
        "hostname: %s" % os.uname().nodename,
        "kernel: %s %s %s" % (os.uname().sysname, os.uname().release, os.uname().machine),
        "fans: %s" % fan_report(),
    ]))
    sec("HEARTBEAT / LAST GOOD TELEMETRY", _read(HEARTBEAT, 200000))
    sec("BASELINE", _read(BASELINE, 20000))
    q = run([SMI, "-q"], timeout=3.0)
    sec("NVIDIA-SMI -Q (attempt %d)", "rc=%s\n%s\n%s" % (q.returncode, q.stdout, q.stderr))
    fields = ("index,name,serial,uuid,pci.bus_id,power.draw,power.limit,temperature.gpu,"
              "clocks.current.sm,clocks.current.memory,utilization.gpu,memory.used,memory.total,"
              "pstate,ecc.mode.current,ecc.mode.pending,ecc.errors.corrected.volatile.total,"
              "ecc.errors.uncorrected.volatile.total,ecc.errors.corrected.aggregate.total,"
              "ecc.errors.uncorrected.aggregate.total,retired_pages.single_bit_ecc.count,"
              "retired_pages.double_bit.count,retired_pages.pending")
    p = run([SMI, "--query-gpu=" + fields, "--format=csv,noheader"], timeout=3.0)
    sec("GPU CSV SNAPSHOT", "rc=%s\n%s\n%s" % (p.returncode, p.stdout, p.stderr))
    p = run([SMI, "--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader"], timeout=2.0)
    sec("GPU COMPUTE APPS", "rc=%s\n%s\n%s" % (p.returncode, p.stdout, p.stderr))
    p = run([JOURNALCTL, "-k", "-b", "--no-pager", "-n", "160", "-o", "short-iso"], timeout=2.0)
    sec("KERNEL JOURNAL (last 160 lines)", "rc=%s\n%s\n%s" % (p.returncode, p.stdout, p.stderr))
    fans = []
    for name in sorted([x.name for x in FAN.glob("*")] if FAN.exists() else []):
        if any(name.startswith(k) for k in ("fan", "pwm", "temp")):
            try:
                fans.append("%s=%s" % (name, (FAN / name).read_text(errors="replace").strip()[:80]))
            except OSError:
                pass
    sec("FINTEK FANS / TEMPS", "\n".join(fans))
    cpu = []
    for d in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        try:
            nm = (d / "name").read_text().strip() or d.name
        except OSError:
            nm = d.name
        for f in sorted(d.glob("temp*_input")):
            try:
                cpu.append("%s/%s=%s mC" % (nm, f.name, f.read_text().strip()))
            except OSError:
                pass
    sec("HWMON TEMPS", "\n".join(cpu))
    sec("PROC LOAD / UPTIME / MEMINFO", _read("/proc/loadavg", 500) + _read("/proc/uptime", 100) + "\n" + "\n".join(_read("/proc/meminfo", 5000).splitlines()[:12]))
    p = run([PS_BIN, "-eo", "pid,ppid,pcpu,pmem,etime,args", "--sort=-pcpu"], timeout=1.5)
    sec("PROCESSES (top 45)", "\n".join(p.stdout.splitlines()[:45]))
    try:
        tail = LOG.read_text(errors="replace").splitlines()[-120:]
    except Exception:
        tail = []
    sec("GUARD LOG (last 120 lines)", "\n".join(tail))
    text = "".join(lines)
    _fsync_write(path, text)
    try:
        _fsync_write(EMERG_LATEST, text)
    except Exception:
        pass
    log("snapshot written: %s (%d bytes, %.2fs)" % (path, len(text), time.monotonic() - t0))
    return path


def gpu_compute_pids():
    pids = set()
    try:
        p = run([SMI, "--query-compute-apps=pid", "--format=csv,noheader,nounits"], timeout=2.0)
        for ln in p.stdout.splitlines():
            s = ln.strip().split(",")[0].strip()
            if s.isdigit():
                pids.add(int(s))
    except Exception:
        pass
    return pids


def stop_gpu_workloads():
    """Kill every GPU compute workload/unit immediately (called on first fault)."""
    for unit in STOP_UNITS:
        run([SYSTEMCTL, "stop", unit], timeout=4.0)
    for pat in ("llama-server", "vx serve", "multi_gpu_server.py", "neo_server.py"):
        run([PKILL, "-TERM", "-f", pat], timeout=2.0)
    me = os.getpid()
    for sig in (signal.SIGTERM, signal.SIGKILL):
        pids = [p for p in gpu_compute_pids() if p != me]
        if not pids:
            break
        for pid in pids:
            try:
                os.kill(pid, sig)
            except Exception:
                pass
        if sig == signal.SIGTERM:
            time.sleep(0.4)
    # Defence in depth: also kill any remaining known service patterns.
    for pat in ("llama-server", "vx serve", "multi_gpu_server.py", "neo_server.py"):
        run([PKILL, "-KILL", "-f", pat], timeout=1.5)


def emergency_shutdown(reason):
    """Stop GPUs at the first fault: latch, kill all GPU work, lower power, snapshot; no poweroff."""
    log("EMERGENCY ALERT (STOP GPU WORK, NO AUTO POWEROFF): %s" % reason)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(EMERG_LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        try:
            os.write(fd, (reason + "\n").encode())
        finally:
            os.close(fd)
    except FileExistsError:
        log("fault already latched; inference already stopped and server up")
        return
    except Exception as err:
        log("emergency lock warning: %s" % err)
    # 1) Halt every GPU workload first (minimum time under fault).
    try:
        stop_gpu_workloads()
        log("GPU workloads halted")
    except Exception as err:
        log("stop_gpu_workloads error: %s" % err)
    # 2) Make a spontaneous restart harmless: lowest power cap and configured fans.
    if not GPUS:
        # e.g. invoked through --emergency by the deadman: detect GPUs now.
        try:
            detect_gpus()
        except Exception as err:
            log("emergency: GPU detect failed (power caps not lowered): %s" % err)
    for uuid in GPUS:
        try:
            p = run([SMI, "-i", uuid, "--power-limit=%d" % POWER_SAFE], timeout=2.0)
            if p.returncode != 0:
                log("emergency: power limit %d W failed on %s: %s"
                    % (POWER_SAFE, uuid, (p.stderr or p.stdout).strip()[:120]))
        except Exception as err:
            log("emergency: power limit error on %s: %s" % (uuid, err))
    try:
        fan_full()
    except Exception:
        pass
    # 3) Snapshot and sync for inspection.
    try:
        path = capture_snapshot(reason)
        log("EMERGENCY LOG SAVED: %s" % path)
    except Exception as err:
        log("CRITICAL: snapshot failed: %s" % err)
    try:
        os.sync()
    except Exception:
        pass
    log("GPU work stopped and latched; NOT powering off (inspect %s)" % EMERG_LATEST)


def ecc_watch_loop(baseline):
    """Low-latency ECC/retired-page watcher (~100 ms). Stops GPUs on first new error."""
    args = [SMI, "--query-gpu=" + ECC_WATCH_FIELDS, "--format=csv,noheader,nounits",
            "--loop-ms=%d" % ECC_FAST_MS]
    while not stop_event.is_set() and not EMERG_LOCK.exists():
        proc = None
        try:
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                    errors="replace")
            for line in proc.stdout:
                if stop_event.is_set() or EMERG_LOCK.exists():
                    break
                cols = [c.strip() for c in line.strip().split(",")]
                if len(cols) != 18:
                    continue
                try:
                    uuid = cols[0]
                    if uuid not in GPUS or uuid not in baseline:
                        continue
                    b = baseline[uuid]
                    # Tolerate "N/A" (e.g. ECC disabled) without skipping the line.
                    v = [_num(x) for x in cols[1:15]]
                    (vol_c, vol_u, agg_c_t, agg_u_t, agg_c_dm, agg_u_dm, agg_c_rf, agg_u_rf,
                     agg_c_l1, agg_u_l1, agg_c_l2, agg_u_l2, ret_s, ret_d) = v[:14]
                    pending = cols[15].strip().lower() == "yes"
                    mode = (cols[16].strip(), cols[17].strip())
                    agg_c = max(agg_c_t, agg_c_dm + agg_c_rf + agg_c_l1 + agg_c_l2)
                    agg_u = max(agg_u_t, agg_u_dm + agg_u_rf + agg_u_l1 + agg_u_l2)
                    faults = []
                    if (vol_c > int(b.get("vol_corr", 0)) or agg_c > int(b.get("agg_corr", 0)) or
                            agg_c_dm > int(b.get("agg_corr_dm", 0)) or agg_c_rf > int(b.get("agg_corr_rf", 0)) or
                            agg_c_l1 > int(b.get("agg_corr_l1", 0)) or agg_c_l2 > int(b.get("agg_corr_l2", 0))):
                        faults.append("new corrected ECC vol=%d agg=%d(dm=%d rf=%d l1=%d l2=%d) baseline=%d" %
                                      (vol_c, agg_c, agg_c_dm, agg_c_rf, agg_c_l1, agg_c_l2, int(b.get("agg_corr", 0))))
                    if (vol_u > int(b.get("vol_uncorr", 0)) or agg_u > int(b.get("agg_uncorr", 0)) or
                            agg_u_dm > int(b.get("agg_uncorr_dm", 0)) or agg_u_rf > int(b.get("agg_uncorr_rf", 0)) or
                            agg_u_l1 > int(b.get("agg_uncorr_l1", 0)) or agg_u_l2 > int(b.get("agg_uncorr_l2", 0))):
                        faults.append("new uncorrected ECC vol=%d agg=%d(dm=%d rf=%d l1=%d l2=%d)" %
                                      (vol_u, agg_u, agg_u_dm, agg_u_rf, agg_u_l1, agg_u_l2))
                    if (ret_s > int(b.get("retired_s", 0)) or ret_d > int(b.get("retired_d", 0)) or
                            (pending and not b.get("pending", False))):
                        faults.append("new retired pages single=%d double=%d pending=%s baseline=%s/%s" %
                                      (ret_s, ret_d, pending, b.get("retired_s"), b.get("retired_d")))
                    desired = "Enabled" if ECC_ENFORCE else "Disabled"
                    if mode[0] != desired or (ECC_ENFORCE and mode[1] != "Enabled"):
                        faults.append("ECC mode %s/%s (want %s)" % (mode[0], mode[1], desired))
                    if faults:
                        reason = "%s: %s" % (GPUS[uuid], "; ".join(faults))
                        log("FAST ECC WATCHER TRIGGER: %s" % reason)
                        stop_event.set()
                        emergency_shutdown(reason)
                        return
                except Exception:
                    continue
            if proc.poll() is None:
                proc.terminate()
        except Exception as err:
            log("fast ECC watcher error: %s" % err)
        finally:
            try:
                if proc and proc.poll() is None:
                    proc.kill()
            except Exception:
                pass
        if not stop_event.is_set() and not EMERG_LOCK.exists():
            time.sleep(0.5)


def decide(temp, limit):
    if temp >= TEMP_CRIT:
        return POWER_CRIT, "critical"
    if temp >= TEMP_HOT:
        return POWER_HOT, "hot"
    if temp >= TEMP_WARM:
        return POWER_WARM, "warm"
    return limit, "ok"


def _num(v, default=0):
    try:
        return int(float(v))
    except Exception:
        return default


def ecc_snapshot(s):
    """Read both the aggregate total and per-block counters.
    On this driver ecc.errors.corrected.aggregate.total can read 0 even when
    device_memory has a non-zero lifetime count, so use the larger value.
    With ECC disabled these fields may read N/A; treat that as 0."""
    vol_c = _num(s["ecc.errors.corrected.volatile.total"])
    vol_u = _num(s["ecc.errors.uncorrected.volatile.total"])
    agg_c_total = _num(s["ecc.errors.corrected.aggregate.total"])
    agg_u_total = _num(s["ecc.errors.uncorrected.aggregate.total"])
    agg_c_dm = _num(s["ecc.errors.corrected.aggregate.device_memory"])
    agg_u_dm = _num(s["ecc.errors.uncorrected.aggregate.device_memory"])
    agg_c_rf = _num(s["ecc.errors.corrected.aggregate.register_file"])
    agg_u_rf = _num(s["ecc.errors.uncorrected.aggregate.register_file"])
    agg_c_l1 = _num(s["ecc.errors.corrected.aggregate.l1_cache"])
    agg_u_l1 = _num(s["ecc.errors.uncorrected.aggregate.l1_cache"])
    agg_c_l2 = _num(s["ecc.errors.corrected.aggregate.l2_cache"])
    agg_u_l2 = _num(s["ecc.errors.uncorrected.aggregate.l2_cache"])
    agg_c_sum = agg_c_dm + agg_c_rf + agg_c_l1 + agg_c_l2
    agg_u_sum = agg_u_dm + agg_u_rf + agg_u_l1 + agg_u_l2
    return {
        "vol_corr": vol_c, "vol_uncorr": vol_u,
        "agg_corr": max(agg_c_total, agg_c_sum), "agg_uncorr": max(agg_u_total, agg_u_sum),
        "agg_corr_dm": agg_c_dm, "agg_uncorr_dm": agg_u_dm,
        "agg_corr_rf": agg_c_rf, "agg_uncorr_rf": agg_u_rf,
        "agg_corr_l1": agg_c_l1, "agg_uncorr_l1": agg_u_l1,
        "agg_corr_l2": agg_c_l2, "agg_uncorr_l2": agg_u_l2,
    }


def write_standby(reason):
    baseline = {"standby": True, "reason": reason, "configured_at": time.time()}
    _fsync_write(BASELINE, __import__("json").dumps(baseline, indent=2))
    fan_normal()


def configure():
    # Startup/configure applies the configured normal fan mode (quiet/max/custom),
    # NOT emergency full speed; emergency/critical paths force 255 separately.
    fan_normal()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    # clear stale runtime markers from an earlier boot (tmpfs normally already empty)
    for f in (EMERG_LOCK, READY):
        try:
            f.unlink()
        except OSError:
            pass
    try:
        verify_gpu_set()
    except (SystemExit, Exception) as err:
        msg = err.code if isinstance(err, SystemExit) and isinstance(err.code, str) else str(err)
        log("configure: GPUs not available (%s); guard standby, NO poweroff" % msg)
        write_standby("GPUs not available: %s" % msg)
        return
    baseline = {}
    for uuid, label in GPUS.items():
        model = GPU_MODELS.get(uuid, "V100")
        cap = gpu_power_cap(uuid)
        lock = gpu_clock_lock(uuid)
        try:
            ops = [
                (["-pm", "1"], "persistence on"),
                (["-e", "1" if ECC_ENFORCE else "0"], "ECC on" if ECC_ENFORCE else "ECC off"),
                (["--power-limit=%d" % cap], "%d W cap" % cap),
            ]
            if lock:
                ops.append((["-lgc", lock], "SM clock lock %s" % lock))
            else:
                ops.append((["-rgc"], "SM clock lock skipped (release any prior lock)"))
            for args, desc in ops:
                proc = run([SMI, "-i", uuid] + args, timeout=3.0)
                if proc.returncode != 0:
                    log("%s %s failed: %s (continuing in monitor mode)" % (label, desc, (proc.stderr or proc.stdout).strip()))
            limit = configured_power(uuid)
            if limit != cap:
                log("%s power-limit readback %r != %d (continuing; guard will enforce)" % (label, limit, cap))
            s = sample(uuid)
        except Exception as err:
            log("%s configure/sample failed: %s; guard standby" % (label, err))
            write_standby("%s configure failed: %s" % (label, err))
            return
        e = ecc_snapshot(s)
        desired_mode = "Enabled" if ECC_ENFORCE else "Disabled"
        mode_ok = s["ecc.mode.current"] == desired_mode and (
            s["ecc.mode.pending"] in (desired_mode, "N/A", ""))
        ret_s = _num(s["retired_pages.single_bit_ecc.count"])
        ret_d = _num(s["retired_pages.double_bit.count"])
        pending = s["retired_pages.pending"].strip().lower() == "yes"
        preexisting = []
        if not mode_ok:
            preexisting.append("ECC mode %s/%s" % (s["ecc.mode.current"], s["ecc.mode.pending"]))
        if e["vol_uncorr"] > 0 or e["agg_uncorr"] > 0:
            preexisting.append("uncorrected ECC vol=%d agg=%d" % (e["vol_uncorr"], e["agg_uncorr"]))
        if e["vol_corr"] > 0 or e["agg_corr"] > 0:
            preexisting.append("corrected ECC vol=%d agg=%d(dm=%d rf=%d l1=%d l2=%d)" % (
                e["vol_corr"], e["agg_corr"], e["agg_corr_dm"], e["agg_corr_rf"], e["agg_corr_l1"], e["agg_corr_l2"]))
        if ret_s > 0 or ret_d > 0 or pending:
            preexisting.append("retired pages single=%d double=%d pending=%s" % (ret_s, ret_d, pending))
        if preexisting:
            log("%s WARNING preexisting baseline: %s (booting; guard will act only on NEW counter increases, temp>=%dC, Xid, or telemetry failure)"
                % (label, "; ".join(preexisting), TEMP_SHUTDOWN))
        baseline[uuid] = {
            "agg_corr": e["agg_corr"], "agg_uncorr": e["agg_uncorr"],
            "agg_corr_dm": e["agg_corr_dm"], "agg_uncorr_dm": e["agg_uncorr_dm"],
            "agg_corr_rf": e["agg_corr_rf"], "agg_uncorr_rf": e["agg_uncorr_rf"],
            "agg_corr_l1": e["agg_corr_l1"], "agg_uncorr_l1": e["agg_uncorr_l1"],
            "agg_corr_l2": e["agg_corr_l2"], "agg_uncorr_l2": e["agg_uncorr_l2"],
            "vol_corr": e["vol_corr"], "vol_uncorr": e["vol_uncorr"],
            "retired_s": ret_s, "retired_d": ret_d, "pending": pending,
            "ecc_mode": (s["ecc.mode.current"], s["ecc.mode.pending"]), "label": label,
            "model": model, "power_cap_w": cap, "sm_clock_lock": lock or "skip",
        }
        log("configured %s [%s]: cap=%d W (readback=%r), clock_lock=%s, ECC=%s/%s, persistence=on, aggECC=%d (dm=%d rf=%d l1=%d l2=%d), aggUncorr=%d, volCorr=%d, retired=%d/%d pending=%s, %s"
            % (label, model, cap, limit, lock or "skip",
               s["ecc.mode.current"], s["ecc.mode.pending"],
               e["agg_corr"], e["agg_corr_dm"], e["agg_corr_rf"], e["agg_corr_l1"], e["agg_corr_l2"],
               e["agg_uncorr"], e["vol_corr"], ret_s, ret_d, pending, fan_report()))
    baseline["configured_at"] = time.time()
    _fsync_write(BASELINE, __import__("json").dumps(baseline, indent=2))
    fan_normal()


def reset_baseline():
    """Refresh baseline from current GPU/ECC/Xid state without clearing a latch.

    Refuses while /run/v100-guard/emergency.lock exists: clearing a fault latch
    requires inspecting logs and using `sudo bee-undervolt emergency-clear`.
    Does not restart services automatically; caller restarts health if running.
    """
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if EMERG_LOCK.exists():
        try:
            why = EMERG_LOCK.read_text(errors="replace").strip()
        except Exception:
            why = "fault latched"
        log("reset-baseline REFUSED: emergency lock present: %s" % why)
        print("ERROR: emergency lock present (%s): %s\n"
              "Inspect /var/log/v100-emergency-latest.log and /var/log/v100-guard.log, fix the cause, then run:\n"
              "  sudo bee-undervolt emergency-clear\n"
              "or revert to stock with 'sudo bee-undervolt uninstall --yes' and reboot. "
              "--reset-baseline never clears a fault latch." % (EMERG_LOCK, why), file=sys.stderr)
        return 2
    log("reset-baseline: refreshing baseline from current GPU/ECC/Xid state")
    configure()
    if EMERG_LOCK.exists():
        return 2
    try:
        base = json.loads(BASELINE.read_text())
        if base.get("standby"):
            print("Baseline is in STANDBY: %s" % base.get("reason", "GPUs unavailable"))
            return 1
    except Exception:
        pass
    print("Baseline refreshed from current GPU state. If v100-dual-health.service is running, restart it to load the new baseline:\n"
          "  sudo systemctl restart v100-dual-health.service")
    return 0


def write_heartbeat(payload):
    tmp = STATE_DIR / "heartbeat.json.tmp"
    text = __import__("json").dumps(payload)
    tmp.write_text(text)
    os.replace(tmp, HEARTBEAT)
    if not READY.exists():
        READY.write_text(str(time.time()))


def standby_loop(reason):
    """Keep the deadman heartbeat fresh while explicitly unarmed (e.g. no GPUs)."""
    log("guard STANDBY (unarmed): %s" % reason)
    ready = False
    fails = 0
    while True:
        try:
            hb = {"ts": time.time(), "uptime": uptime_s(), "armed": False, "standby": True,
                  "reason": reason, "gpus": {}, "fans": fan_report()}
            write_heartbeat(hb)
            if not ready:
                notify("READY=1")
                log("guard READY (standby, unarmed)")
                ready = True
            notify("WATCHDOG=1")
            fails = 0
        except Exception as err:
            fails += 1
            log("standby loop error #%d: %s" % (fails, err))
        time.sleep(5)


def main():
    if sys.argv[1:] and sys.argv[1] == "--configure":
        configure()
        return
    if sys.argv[1:] and sys.argv[1] == "--reset-baseline":
        sys.exit(reset_baseline())
    if sys.argv[1:] and sys.argv[1] == "--dry-run":
        print("UnderVolta guard dry-run (no GPU calls, no files written)")
        print("config: %s" % CONF_PATH)
        print("gpus: supported=%s | name_match=%r expected=%d (0=any)"
              % (SUPPORTED_GPU_TEXT, GPU_NAME_MATCH, _cfg_int("GPU_COUNT", 0)))
        print("power: default cap=%d W safe=%d W tiers warm=%dC/%dW hot=%dC/%dW crit=%dC/%dW recover=%dC/%ds"
              % (POWER_MAX, POWER_SAFE, TEMP_WARM, POWER_WARM, TEMP_HOT, POWER_HOT,
                 TEMP_CRIT, POWER_CRIT, TEMP_RECOVER, RECOVER_SECS))
        v100_cap = _parse_int_value(_CFG.get("V100_POWER_CAP_W", POWER_MAX), POWER_MAX)
        v100_lock = _CFG.get("V100_SM_CLOCK_LOCK", LOCK_SM_CLOCK)
        v100s_cap = _parse_int_value(_CFG.get("V100S_POWER_CAP_W", MODEL_DEFAULTS["V100S"]["POWER_CAP_W"]), 250)
        v100s_lock = _CFG.get("V100S_SM_CLOCK_LOCK", MODEL_DEFAULTS["V100S"]["SM_CLOCK_LOCK"])
        print("model defaults: V100 cap=%dW clock_lock=%r | V100S cap=%dW clock_lock=%r (HBM clocks never changed)"
              % (v100_cap, v100_lock, v100s_cap, v100s_lock))
        print("temp shutdown: gpu>=%d C mem>=%d C | ecc_enforce=%s | global sm_clock_lock=%r"
              % (TEMP_SHUTDOWN, MEM_TEMP_SHUTDOWN, ECC_ENFORCE, LOCK_SM_CLOCK))
        print("fan: %s %s channels=%s | poll=%ds fast_ecc=%dms"
              % (_fan_status(), _fan_mode_summary(),
                 ",".join(str(c) for c in _fan_channel_list()), POLL, ECC_FAST_MS))
        print("smi: %s | state=%s | log=%s" % (SMI, STATE_DIR, LOG))
        print("%6s %8s %10s" % ("temp", "limit", "action"))
        limit = POWER_MAX
        for t in (40, 55, 59, 60, 65, 66, 69, 70, 73, 74):
            new, note = decide(t, limit)
            print("%6d %8d %10s" % (t, new, note))
            limit = new
        print("ECC any error / retired page / ECC mode fault / NVRM Xid / telemetry fail / temp >= %d C -> snapshot + emergency stop (GPU work halted, caps lowered, host stays up)" % TEMP_SHUTDOWN)
        return
    if sys.argv[1:] and sys.argv[1] in ("-h", "--help"):
        print("usage: v100-guard.py [--configure | --reset-baseline | --dry-run | --emergency [reason] | --emergency-test [reason]]")
        return
    if sys.argv[1:] and sys.argv[1].startswith("-") and sys.argv[1] not in ("--emergency", "--emergency-test"):
        print("v100-guard.py: unknown option %s (try --help)" % sys.argv[1], file=sys.stderr)
        sys.exit(2)
    if sys.argv[1:] and sys.argv[1] == "--emergency-test":
        reason = " ".join(sys.argv[2:]) or "manual emergency-test"
        path = capture_snapshot("EMERGENCY DRY-RUN TEST (no poweroff): " + reason)
        print(path)
        return
    if sys.argv[1:] and sys.argv[1] == "--emergency":
        reason = " ".join(sys.argv[2:]) or "external emergency request"
        emergency_shutdown(reason)
        return

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        baseline = json.loads(BASELINE.read_text())
    except Exception as err:
        log("WARNING missing/unreadable baseline: %s; entering standby (no shutdown)" % err)
        standby_loop("missing/unreadable baseline: %s" % err)
        return
    if baseline.get("standby"):
        standby_loop(baseline.get("reason", "no GPUs"))
        return
    if EMERG_LOCK.exists():
        try:
            why = EMERG_LOCK.read_text(errors="replace").strip()
        except Exception:
            why = "fault latched"
        standby_loop("fault already handled; inference stopped: %s" % why)
        return
    try:
        verify_gpu_set()
    except Exception as err:
        log("WARNING GPUs unavailable after configure: %s; entering standby" % err)
        standby_loop("GPUs unavailable after configure: %s" % err)
        return
    st = {}
    for uuid, label in GPUS.items():
        b = baseline.get(uuid)
        if not b:
            log("WARNING baseline missing for %s; entering standby" % label)
            standby_loop("baseline missing for %s" % label)
            return
        cap = gpu_power_cap(uuid)
        limit = configured_power(uuid) or cap
        st[uuid] = {"limit": limit, "cap": cap, "model": GPU_MODELS.get(uuid, "V100"),
                    "cool_since": None, "base": b, "alerted": False}
    cap_txt = ", ".join("%s[%s cap=%dW lock=%s]" % (
        label, GPU_MODELS.get(uuid, "V100"), gpu_power_cap(uuid), gpu_clock_lock(uuid) or "skip")
        for uuid, label in GPUS.items())
    log("guard starting: %s | tiers %d/%d/%d C -> %d/%d/%d W | shutdown>=%d C | fast ECC %dms | %s"
        % (cap_txt, TEMP_WARM, TEMP_HOT, TEMP_CRIT,
           POWER_WARM, POWER_HOT, POWER_CRIT, TEMP_SHUTDOWN, ECC_FAST_MS, fan_report()))
    # Publish a fresh armed heartbeat immediately so a guard restart after a
    # long stop cannot be mistaken for a stale/hung guard before the first poll.
    try:
        _fsync_write(HEARTBEAT, json.dumps({
            "ts": time.time(), "uptime": uptime_s(), "armed": True, "standby": False,
            "gpus": {}, "fans": fan_report()}))
    except Exception as err:
        log("initial heartbeat write warning: %s" % err)
    stop_event.clear()
    wt = threading.Thread(target=ecc_watch_loop, args=(baseline,), daemon=True)
    wt.start()
    fails = 0
    ready = False
    while not stop_event.is_set() and not EMERG_LOCK.exists():
        try:
            xids = xid_lines(float(baseline.get("configured_at", 0.0)))
            if xids:
                emergency_shutdown("NVRM Xid detected: %s" % xids[-1][:300])
                return
            hb = {"ts": time.time(), "uptime": uptime_s(), "armed": True, "standby": False, "gpus": {}, "fans": fan_report()}
            for uuid, label in GPUS.items():
                x = st[uuid]
                s = sample(uuid)
                temp = int(float(s["temperature.gpu"]))
                mem_temp = int(float(s["temperature.memory"]))
                power = int(float(s["power.draw"]))
                limit_actual = int(float(s["power.limit"]))
                e = ecc_snapshot(s)
                vol_c, vol_u = e["vol_corr"], e["vol_uncorr"]
                agg_c_dm, agg_u_dm = e["agg_corr_dm"], e["agg_uncorr_dm"]
                agg_c_rf, agg_u_rf = e["agg_corr_rf"], e["agg_uncorr_rf"]
                agg_c_l1, agg_u_l1 = e["agg_corr_l1"], e["agg_uncorr_l1"]
                agg_c_l2, agg_u_l2 = e["agg_corr_l2"], e["agg_uncorr_l2"]
                agg_c, agg_u = e["agg_corr"], e["agg_uncorr"]
                ret_s = _num(s["retired_pages.single_bit_ecc.count"])
                ret_d = _num(s["retired_pages.double_bit.count"])
                pending = s["retired_pages.pending"].strip().lower() == "yes"
                cur_mode = (s["ecc.mode.current"], s["ecc.mode.pending"])
                b = x["base"]
                hb["gpus"][uuid] = {"label": label, "model": x.get("model"), "cap": x.get("cap"),
                                    "temp": temp, "mem_temp": mem_temp, "power": power, "limit": limit_actual,
                                    "sm_clock": s["clocks.current.sm"], "mem_clock": s["clocks.current.memory"],
                                    "vol_corr": vol_c, "vol_uncorr": vol_u, "agg_corr": agg_c, "agg_uncorr": agg_u,
                                    "retired_s": ret_s, "retired_d": ret_d, "pending": pending,
                                    "ecc_mode": cur_mode}
                # ---- hard fault gates: snapshot + emergency stop (no poweroff) ----
                faults = []
                desired_mode = "Enabled" if ECC_ENFORCE else "Disabled"
                if cur_mode[0] != desired_mode or (ECC_ENFORCE and cur_mode[1] != "Enabled"):
                    faults.append("ECC mode %s/%s (want %s)" % (cur_mode[0], cur_mode[1], desired_mode))
                if (vol_u > int(b.get("vol_uncorr", 0)) or agg_u > int(b.get("agg_uncorr", 0))
                        or agg_u_dm > int(b.get("agg_uncorr_dm", 0)) or agg_u_rf > int(b.get("agg_uncorr_rf", 0))
                        or agg_u_l1 > int(b.get("agg_uncorr_l1", 0)) or agg_u_l2 > int(b.get("agg_uncorr_l2", 0))):
                    faults.append("new uncorrected ECC vol=%d agg=%d dm=%d rf=%d l1=%d l2=%d" % (vol_u, agg_u, agg_u_dm, agg_u_rf, agg_u_l1, agg_u_l2))
                if (vol_c > int(b.get("vol_corr", 0)) or agg_c > int(b.get("agg_corr", 0))
                        or agg_c_dm > int(b.get("agg_corr_dm", 0)) or agg_c_rf > int(b.get("agg_corr_rf", 0))
                        or agg_c_l1 > int(b.get("agg_corr_l1", 0)) or agg_c_l2 > int(b.get("agg_corr_l2", 0))):
                    faults.append("new corrected ECC vol=%d agg=%d(dm=%d rf=%d l1=%d l2=%d) baseline=%d" % (vol_c, agg_c, agg_c_dm, agg_c_rf, agg_c_l1, agg_c_l2, int(b.get("agg_corr", 0))))
                if (ret_s > int(b.get("retired_s", 0)) or ret_d > int(b.get("retired_d", 0))
                        or (pending and not b.get("pending", False))):
                    faults.append("new retired pages single=%d double=%d pending=%s baseline=%s/%s" % (ret_s, ret_d, pending, b.get("retired_s"), b.get("retired_d")))
                if temp >= TEMP_SHUTDOWN:
                    faults.append("GPU temperature %d C >= shutdown line %d C" % (temp, TEMP_SHUTDOWN))
                if mem_temp >= MEM_TEMP_SHUTDOWN:
                    faults.append("GPU memory temperature %d C >= memory shutdown line %d C" % (mem_temp, MEM_TEMP_SHUTDOWN))
                if faults:
                    emergency_shutdown("%s: %s" % (label, "; ".join(faults)))
                    return
                # ---- thermal tiers ----
                new_limit, note = decide(temp, x["limit"])
                if new_limit != x["limit"]:
                    if note == "critical":
                        log("%s CRITICAL temp=%d C -> stop inference, limit %d W; shutdown line %d C"
                            % (label, temp, POWER_CRIT, TEMP_SHUTDOWN))
                        for unit in STOP_UNITS:
                            run([SYSTEMCTL, "stop", unit], timeout=5.0)
                        notify("STATUS=GPU thermal critical on %s" % label)
                    else:
                        log("%s %s temp=%d C -> power limit %d W" % (label, note, temp, new_limit))
                    p = run([SMI, "-i", uuid, "--power-limit=%d" % new_limit], timeout=2.0)
                    if p.returncode == 0:
                        x["limit"] = new_limit
                    else:
                        log("%s power-limit set %d W failed: %s" % (label, new_limit, (p.stderr or p.stdout).strip()))
                else:
                    actual = configured_power(uuid)
                    if actual is not None and actual != x["limit"]:
                        log("%s power limit changed externally to %r; restoring %d W" % (label, actual, new_limit))
                        p = run([SMI, "-i", uuid, "--power-limit=%d" % new_limit], timeout=2.0)
                        if p.returncode == 0:
                            x["limit"] = new_limit
                        else:
                            log("%s restoring power limit failed: %s" % (label, (p.stderr or p.stdout).strip()))
                if temp <= TEMP_RECOVER:
                    x["cool_since"] = x["cool_since"] or time.monotonic()
                    cap = x.get("cap", gpu_power_cap(uuid))
                    if x["limit"] != cap and time.monotonic() - x["cool_since"] > RECOVER_SECS:
                        p = run([SMI, "-i", uuid, "--power-limit=%d" % cap], timeout=2.0)
                        if p.returncode == 0:
                            x["limit"] = cap
                            log("%s cooled to %d C for %ds -> power limit restored to %d W" % (label, temp, RECOVER_SECS, cap))
                else:
                    x["cool_since"] = None
            if fan_should_force_full(hb["gpus"]):
                fan_full()
            else:
                fan_normal()
            fails = 0
            write_heartbeat(hb)
            if not ready:
                notify("READY=1")
                log("guard READY: %s" % fan_report())
                ready = True
            notify("WATCHDOG=1")
        except SystemExit:
            raise
        except Exception as err:
            fails += 1
            log("guard poll error #%d: %s" % (fails, err))
            try:
                fan_full()
            except Exception:
                pass
            if fails >= MAX_FAILS:
                emergency_shutdown("telemetry/monitor failure x%d: %s" % (fails, err))
                return
        time.sleep(POLL)


if __name__ == "__main__":
    main()
